package app.geeg.tools

import android.accessibilityservice.AccessibilityService
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.location.Geocoder
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.webkit.MimeTypeMap
import androidx.core.content.FileProvider
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.text.TextRecognition
import com.google.mlkit.vision.text.latin.TextRecognizerOptions
import java.io.File
import java.util.Locale
import kotlin.coroutines.resume
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext

/**
 * Shared storage, read with "all files" access granted once through root (appops). Only the usual
 * user folders are searched; nothing is ever deleted or renamed here.
 */
class AndroidFiles(private val context: Context) : Files {
    private val root get() = Environment.getExternalStorageDirectory()
    private val folders = listOf("Download", "Documents", "Pictures", "DCIM", "Music", "Movies", "Recordings")

    /** Android 11+ needs "all files" access; older versions read shared storage directly. */
    private fun access(): Boolean = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
        Environment.isExternalStorageManager() || (RootShell.allFiles() && Environment.isExternalStorageManager())
    } else {
        true
    }

    override fun find(query: String, limit: Int): List<FileHit> {
        if (!access()) return emptyList()
        val q = AppMatcher.norm(query)
        if (q.isEmpty()) return emptyList()
        return folders.asSequence().map { File(root, it) }.filter { it.isDirectory }
            .flatMap { dir -> dir.walkTopDown().maxDepth(4).filter { it.isFile && !it.name.startsWith(".") }.map { dir.name to it } }
            .filter { (_, f) -> q.split(' ').all { w -> w in AppMatcher.norm(f.nameWithoutExtension) } }
            .take(MAX_SCAN)
            .sortedByDescending { it.second.lastModified() }
            .take(limit)
            .map { (folder, f) -> FileHit(f.name, folder, f.absolutePath, f.length(), f.lastModified()) }
            .toList()
    }

    override fun open(uri: String): Boolean {
        val file = File(uri)
        if (!file.isFile || !file.absolutePath.startsWith(root.absolutePath)) return false
        val content = FileProvider.getUriForFile(context, "${context.packageName}.files", file)
        val type = MimeTypeMap.getSingleton().getMimeTypeFromExtension(file.extension.lowercase(Locale.ROOT)) ?: "*/*"
        return try {
            context.startActivity(
                Intent(Intent.ACTION_VIEW).setDataAndType(content, type)
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK),
            )
            true
        } catch (e: ActivityNotFoundException) {
            false
        }
    }

    override fun latestImage(screenshotsOnly: Boolean): String? {
        if (!access()) return null
        val dirs = if (screenshotsOnly) listOf("Pictures/Screenshots", "DCIM/Screenshots") else listOf("DCIM/Camera", "Pictures/Screenshots", "DCIM/Screenshots", "Pictures")
        return dirs.map { File(root, it) }.filter { it.isDirectory }
            .flatMap { d -> d.listFiles().orEmpty().filter { it.isFile && it.extension.lowercase() in setOf("jpg", "jpeg", "png", "webp", "heic") } }
            .maxByOrNull { it.lastModified() }?.absolutePath
    }

    companion object { const val MAX_SCAN = 200 }
}

/** ML Kit's on-device Latin text recognition. No network. */
class MlKitTextReader(private val context: Context) : TextReader {
    override suspend fun read(imageUri: String): String? = withContext(Dispatchers.IO) {
        val image = runCatching { InputImage.fromFilePath(context, Uri.fromFile(File(imageUri))) }.getOrNull() ?: return@withContext null
        val recognizer = TextRecognition.getClient(TextRecognizerOptions.DEFAULT_OPTIONS)
        try {
            suspendCancellableCoroutine { cont ->
                recognizer.process(image)
                    .addOnSuccessListener { cont.resume(it.text) }
                    .addOnFailureListener { cont.resume(null) }
            }
        } finally {
            recognizer.close()
        }
    }
}

/** Reads the screen's text for "what's on my screen". Turned on through root; it never taps or types. */
class GeegAccessibility : AccessibilityService() {
    override fun onServiceConnected() { instance = this }
    override fun onUnbind(intent: Intent?): Boolean { instance = null; return super.onUnbind(intent) }
    override fun onAccessibilityEvent(event: AccessibilityEvent?) = Unit
    override fun onInterrupt() = Unit

    fun text(): String? {
        val root = rootInActiveWindow ?: return null
        val out = StringBuilder()
        fun walk(n: AccessibilityNodeInfo?, depth: Int) {
            if (n == null || depth > 40 || out.length > 4000) return
            val t = n.text?.toString() ?: n.contentDescription?.toString()
            if (!t.isNullOrBlank() && n.packageName?.toString() != packageName) out.appendLine(t.trim())
            for (i in 0 until n.childCount) walk(n.getChild(i), depth + 1)
        }
        walk(root, 0)
        return out.toString()
    }

    /** Tappable things on the screen (not Geeg's own), each with its words. */
    fun tappable(): List<Pair<String, AccessibilityNodeInfo>> {
        val root = rootInActiveWindow ?: return emptyList()
        val out = ArrayList<Pair<String, AccessibilityNodeInfo>>()
        fun label(n: AccessibilityNodeInfo): String? {
            n.text?.toString()?.trim()?.takeIf { it.isNotEmpty() }?.let { return it }
            n.contentDescription?.toString()?.trim()?.takeIf { it.isNotEmpty() }?.let { return it }
            // A clickable row often holds its words in a child.
            for (i in 0 until n.childCount) {
                val c = n.getChild(i) ?: continue
                (c.text ?: c.contentDescription)?.toString()?.trim()?.takeIf { it.isNotEmpty() }?.let { return it }
            }
            return null
        }
        fun walk(n: AccessibilityNodeInfo?, depth: Int) {
            if (n == null || depth > 40 || out.size > 200) return
            if (n.packageName?.toString() == packageName) return
            if (n.isClickable && n.isVisibleToUser && n.isEnabled) label(n)?.let { out += it.take(80) to n }
            for (i in 0 until n.childCount) walk(n.getChild(i), depth + 1)
        }
        walk(root, 0)
        return out
    }

    /** On Spotify's search results, taps the first song row ([SpotifyResults.firstSong]). */
    fun tapFirstSpotifySong(query: String): Boolean {
        val root = rootInActiveWindow ?: return false
        if (root.packageName?.toString() != AndroidMusic.SPOTIFY) return false
        // Results of this search, not of one still on screen from before.
        if (root.findAccessibilityNodeInfosByText(query).none { it.text?.toString().equals(query, ignoreCase = true) }) return false
        val rows = root.findAccessibilityNodeInfosByViewId("${AndroidMusic.SPOTIFY}:id/row_root").filter { it.isVisibleToUser }
        val subtitles = rows.map { r ->
            r.findAccessibilityNodeInfosByViewId("${AndroidMusic.SPOTIFY}:id/subtitle").firstOrNull()?.text?.toString().orEmpty()
        }
        val pick = SpotifyResults.firstSong(subtitles) ?: return false
        return rows[pick].performAction(AccessibilityNodeInfo.ACTION_CLICK)
    }

    fun tap(label: String): Boolean =
        tappable().firstOrNull { it.first == label }?.second?.performAction(AccessibilityNodeInfo.ACTION_CLICK) == true

    fun type(text: String, field: String?): Boolean {
        val root = rootInActiveWindow ?: return false
        val boxes = ArrayList<AccessibilityNodeInfo>()
        fun walk(n: AccessibilityNodeInfo?, depth: Int) {
            if (n == null || depth > 40) return
            if (n.isEditable && n.isVisibleToUser) boxes += n
            for (i in 0 until n.childCount) walk(n.getChild(i), depth + 1)
        }
        walk(root, 0)
        val box = field?.let { f ->
            boxes.firstOrNull { b ->
                listOfNotNull(b.hintText, b.contentDescription, b.text, b.viewIdResourceName)
                    .any { it.toString().contains(f, ignoreCase = true) }
            }
        } ?: boxes.firstOrNull { it.isFocused } ?: boxes.firstOrNull() ?: return false
        val args = android.os.Bundle().apply {
            putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text)
        }
        return box.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
    }

    fun scroll(down: Boolean): Boolean {
        val root = rootInActiveWindow ?: return false
        fun find(n: AccessibilityNodeInfo?, depth: Int): AccessibilityNodeInfo? {
            if (n == null || depth > 40) return null
            if (n.isScrollable && n.isVisibleToUser) return n
            for (i in 0 until n.childCount) find(n.getChild(i), depth + 1)?.let { return it }
            return null
        }
        val action = if (down) AccessibilityNodeInfo.ACTION_SCROLL_FORWARD else AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD
        return find(root, 0)?.performAction(action) == true
    }

    /** The nodes of the last [look], by their number, so a tap or typing lands on what was shown. */
    @Volatile private var looked: List<AccessibilityNodeInfo> = emptyList()

    /**
     * The screen as numbered items for the agent (app.geeg.agent.ScreenAgent): everything that can be
     * tapped, typed into or switched, with its words, and the other text on the screen for context.
     */
    fun look(): app.geeg.agent.ScreenLook? {
        val root = rootInActiveWindow ?: return null
        val items = ArrayList<app.geeg.agent.ScreenItem>()
        val nodes = ArrayList<AccessibilityNodeInfo>()
        val seen = HashSet<String>()
        fun words(n: AccessibilityNodeInfo): String? =
            (n.text ?: n.contentDescription ?: n.hintText)?.toString()?.trim()?.replace(Regex("\\s+"), " ")?.takeIf { it.isNotEmpty() }
        fun firstWordsBelow(n: AccessibilityNodeInfo, depth: Int): String? {
            if (depth > 4) return null
            for (i in 0 until n.childCount) {
                val c = n.getChild(i) ?: continue
                words(c)?.let { return it }
                firstWordsBelow(c, depth + 1)?.let { return it }
            }
            return null
        }
        fun walk(n: AccessibilityNodeInfo?, depth: Int, insideTappable: Boolean) {
            if (n == null || depth > 40 || items.size >= MAX_LOOK_ITEMS) return
            var inside = insideTappable
            if (n.isVisibleToUser) {
                val tappable = n.isClickable && n.isEnabled
                val acts = tappable || n.isEditable || n.isCheckable
                val text = words(n) ?: if (acts) firstWordsBelow(n, 0) else null
                // Plain text is kept for context unless it is only the words of a button already listed.
                if (text != null && (acts || !insideTappable) && (acts || seen.add(text))) {
                    if (acts) seen.add(text)
                    items += app.geeg.agent.ScreenItem(
                        index = items.size + 1,
                        text = text.take(80),
                        tappable = tappable,
                        editable = n.isEditable,
                        password = n.isPassword,
                        checked = if (n.isCheckable) n.isChecked else null,
                    )
                    nodes += n
                }
                if (tappable) inside = true
            }
            for (i in 0 until n.childCount) walk(n.getChild(i), depth + 1, inside)
        }
        walk(root, 0, false)
        looked = nodes
        return app.geeg.agent.ScreenLook(root.packageName?.toString().orEmpty(), items)
    }

    fun tapItem(index: Int): Boolean {
        val node = looked.getOrNull(index - 1) ?: return false
        if (node.performAction(AccessibilityNodeInfo.ACTION_CLICK)) return true
        // A row whose own node is not the clickable one: its nearest clickable parent.
        var parent = node.parent
        repeat(4) {
            val p = parent ?: return false
            if (p.isClickable) return p.performAction(AccessibilityNodeInfo.ACTION_CLICK)
            parent = p.parent
        }
        return false
    }

    /** Types into the box with that number and sends it (the keyboard's Go or Search), as a person would. */
    fun typeItem(index: Int, text: String): Boolean {
        val node = looked.getOrNull(index - 1)?.takeIf { it.isEditable && !it.isPassword } ?: return false
        node.performAction(AccessibilityNodeInfo.ACTION_FOCUS)
        val args = android.os.Bundle().apply { putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text) }
        if (!node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)) return false
        if (android.os.Build.VERSION.SDK_INT >= 30) node.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.id)
        return true
    }

    fun openApp(packageName: String): Boolean = runCatching {
        val intent = packageManager.getLaunchIntentForPackage(packageName) ?: return false
        startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        true
    }.getOrDefault(false)

    companion object {
        @Volatile var instance: GeegAccessibility? = null
        private const val MAX_LOOK_ITEMS = 70
    }
}

/** The screen for the agent's tasks inside other apps, through [GeegAccessibility] (never switched on from here). */
class AndroidScreenView(private val context: android.content.Context) : app.geeg.agent.ScreenView {
    private val service get() = GeegAccessibility.instance

    override fun look(): app.geeg.agent.ScreenLook? = service?.look()
    override fun tap(index: Int): Boolean = service?.tapItem(index) == true
    override fun type(index: Int, text: String): Boolean = service?.typeItem(index, text) == true
    override fun scroll(down: Boolean): Boolean = service?.scroll(down) == true
    override fun back(): Boolean = service?.performGlobalAction(AccessibilityService.GLOBAL_ACTION_BACK) == true

    override fun locked(): Boolean = runCatching {
        val asleep = context.getSystemService(android.os.PowerManager::class.java)?.isInteractive == false
        asleep || context.getSystemService(android.app.KeyguardManager::class.java)?.isKeyguardLocked == true
    }.getOrDefault(false)

    override fun open(packageName: String): Boolean =
        service?.openApp(packageName) ?: runCatching {
            val intent = context.packageManager.getLaunchIntentForPackage(packageName) ?: return false
            context.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            true
        }.getOrDefault(false)
}

/** Screen control through [GeegAccessibility], turned on through root the first time. */
class AndroidScreenControl : ScreenControl {
    private fun service(): GeegAccessibility? {
        if (GeegAccessibility.instance == null) RootShell.allowAccessibility()
        return GeegAccessibility.instance
    }

    override fun buttons(): List<String>? = service()?.tappable()?.map { it.first }?.distinct()
    override fun tap(label: String): Boolean = service()?.tap(label) == true
    override fun type(text: String, field: String?): Boolean = service()?.type(text, field) == true
    override fun scroll(down: Boolean): Boolean = service()?.scroll(down) == true
    override fun back(): Boolean = service()?.performGlobalAction(AccessibilityService.GLOBAL_ACTION_BACK) == true
    override fun home(): Boolean = service()?.performGlobalAction(AccessibilityService.GLOBAL_ACTION_HOME) == true
}

class AndroidScreenText : ScreenText {
    override fun current(): String? {
        if (GeegAccessibility.instance == null) RootShell.allowAccessibility()
        return GeegAccessibility.instance?.text()
    }
}

class AndroidMaps(private val context: Context) : Maps {
    override fun open(uri: String): Boolean = try {
        context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(uri)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        true
    } catch (e: ActivityNotFoundException) {
        false
    }

    @Suppress("DEPRECATION")
    override fun address(lat: Double, lon: Double): String? = runCatching {
        if (!Geocoder.isPresent()) return null
        val a = Geocoder(context, Locale.US).getFromLocation(lat, lon, 1)?.firstOrNull() ?: return null
        listOfNotNull(a.thoroughfare, a.locality).joinToString(", ").ifBlank { null }
    }.getOrNull()
}

class AndroidTermux(private val context: Context) : Termux {
    override fun installed(): Boolean = runCatching { context.packageManager.getPackageInfo(PACKAGE, 0); true }.getOrDefault(false)

    override fun run(name: String): Boolean {
        val script = TermuxRun.scriptName(name) ?: return false
        if (!context.ensure(PERMISSION)) return false
        return runCatching {
            context.startService(
                Intent("com.termux.RUN_COMMAND").setClassName(PACKAGE, "com.termux.app.RunCommandService")
                    .putExtra("com.termux.RUN_COMMAND_PATH", "/data/data/com.termux/files/usr/bin/bash")
                    .putExtra("com.termux.RUN_COMMAND_ARGUMENTS", arrayOf("/data/data/com.termux/files/home/geeg/$script.sh"))
                    .putExtra("com.termux.RUN_COMMAND_BACKGROUND", true),
            ) != null
        }.getOrDefault(false)
    }

    companion object {
        const val PACKAGE = "com.termux"
        const val PERMISSION = "com.termux.permission.RUN_COMMAND"
    }
}
