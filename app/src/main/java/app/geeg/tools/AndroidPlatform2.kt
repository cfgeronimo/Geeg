package app.geeg.tools

import android.Manifest
import android.annotation.SuppressLint
import android.app.Notification
import android.app.RemoteInput
import android.app.SearchManager
import android.content.ActivityNotFoundException
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import android.location.LocationManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.CalendarContract
import android.provider.ContactsContract
import android.provider.MediaStore
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import android.telephony.SmsManager
import java.util.TimeZone
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request

/** Checks a permission and, if missing, grants it through root (no prompt). */
internal fun Context.ensure(permission: String): Boolean =
    checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED ||
        (RootShell.grant(permission) && checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED)

class AndroidMusic(private val context: Context) : MusicApp {
    override fun playFromSearch(query: String): Boolean = try {
        context.startActivity(
            Intent(MediaStore.INTENT_ACTION_MEDIA_PLAY_FROM_SEARCH)
                .setPackage(SPOTIFY)
                .putExtra(SearchManager.QUERY, query)
                .putExtra(MediaStore.EXTRA_MEDIA_FOCUS, "vnd.android.cursor.item/*")
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
        )
        true
    } catch (e: ActivityNotFoundException) {
        false
    }

    // On the N30 (Dec 15) Spotify answered the intent with its search page and played nothing, also
    // when asked through its media session. Tapping the first song there plays it.
    override suspend fun playFirstSong(query: String): Boolean = withContext(Dispatchers.IO) {
        val until = android.os.SystemClock.uptimeMillis() + RESULTS_WAIT_MS
        while (android.os.SystemClock.uptimeMillis() < until) {
            // Only while Geeg's accessibility service is on (phone tools); this never turns it on.
            val screen = GeegAccessibility.instance ?: return@withContext false
            if (screen.tapFirstSpotifySong(query)) return@withContext true
            Thread.sleep(300)
        }
        false
    }

    companion object {
        const val SPOTIFY = "com.spotify.music"
        private const val RESULTS_WAIT_MS = 8_000L
    }
}

class OkHttpGet : Http {
    // On the N30 (Dec 15) the first two weather asks after an install each failed on the 5 s connect
    // timeout and the third answered in 0.7 s: a stalled first connection. A shorter connect wait and
    // one fresh try get past it, still within about 6 s.
    private val client = OkHttpClient.Builder().connectTimeout(3, TimeUnit.SECONDS).readTimeout(10, TimeUnit.SECONDS).build()

    override suspend fun get(url: String): String? = withContext(Dispatchers.IO) {
        val first = runCatching { fetch(url) }
        if (first.exceptionOrNull() is java.io.IOException && first.exceptionOrNull() !is java.net.UnknownHostException) {
            runCatching { fetch(url) }.getOrNull()
        } else {
            first.getOrNull()
        }
    }

    private fun fetch(url: String): String? =
        client.newCall(Request.Builder().url(url).header("User-Agent", "Mozilla/5.0 (Linux; Android 14)").build()).execute().use { r ->
            if (r.isSuccessful) r.body?.string() else null
        }
}

/** Permission is checked (and granted through root) by [ensure] before each use. */
@SuppressLint("MissingPermission")
class AndroidLocation(private val context: Context) : Location {
    override fun lastKnown(): Place? {
        if (!context.ensure(Manifest.permission.ACCESS_COARSE_LOCATION)) return null
        val lm = context.getSystemService(LocationManager::class.java) ?: return null
        return try {
            listOf(LocationManager.NETWORK_PROVIDER, LocationManager.PASSIVE_PROVIDER, LocationManager.GPS_PROVIDER)
                .mapNotNull { runCatching { lm.getLastKnownLocation(it) }.getOrNull() }
                .maxByOrNull { it.time }
                ?.let { Place("here", it.latitude, it.longitude) }
        } catch (e: SecurityException) {
            null
        }
    }
}

class AndroidCalendar(private val context: Context) : Calendar {
    override fun between(fromMillis: Long, toMillis: Long): List<Event> {
        if (!context.ensure(Manifest.permission.READ_CALENDAR)) return emptyList()
        val uri = CalendarContract.Instances.CONTENT_URI.buildUpon().also {
            android.content.ContentUris.appendId(it, fromMillis)
            android.content.ContentUris.appendId(it, toMillis)
        }.build()
        val cols = arrayOf(
            CalendarContract.Instances.TITLE, CalendarContract.Instances.BEGIN, CalendarContract.Instances.END,
            CalendarContract.Instances.ALL_DAY, CalendarContract.Instances.EVENT_LOCATION,
        )
        val out = ArrayList<Event>()
        context.contentResolver.query(uri, cols, null, null, CalendarContract.Instances.BEGIN)?.use { c ->
            while (c.moveToNext()) {
                out += Event(c.getString(0) ?: "(no title)", c.getLong(1), c.getLong(2), c.getInt(3) == 1, c.getString(4))
            }
        }
        return out
    }

    override fun add(title: String, startMillis: Long, endMillis: Long): Boolean {
        if (!context.ensure(Manifest.permission.WRITE_CALENDAR) || !context.ensure(Manifest.permission.READ_CALENDAR)) return false
        val calId = context.contentResolver.query(
            CalendarContract.Calendars.CONTENT_URI,
            arrayOf(CalendarContract.Calendars._ID),
            "${CalendarContract.Calendars.CALENDAR_ACCESS_LEVEL} >= ${CalendarContract.Calendars.CAL_ACCESS_CONTRIBUTOR} AND ${CalendarContract.Calendars.VISIBLE} = 1",
            null,
            "${CalendarContract.Calendars.IS_PRIMARY} DESC",
        )?.use { if (it.moveToFirst()) it.getLong(0) else null } ?: return false
        val values = ContentValues().apply {
            put(CalendarContract.Events.CALENDAR_ID, calId)
            put(CalendarContract.Events.TITLE, title)
            put(CalendarContract.Events.DTSTART, startMillis)
            put(CalendarContract.Events.DTEND, endMillis)
            put(CalendarContract.Events.EVENT_TIMEZONE, TimeZone.getDefault().id)
        }
        return context.contentResolver.insert(CalendarContract.Events.CONTENT_URI, values) != null
    }
}

/** Permissions are checked (and granted through root) by [ensure] before each use. */
@SuppressLint("MissingPermission")
class AndroidPhone(private val context: Context) : Phone {
    override fun contacts(): List<Contact> {
        if (!context.ensure(Manifest.permission.READ_CONTACTS)) return emptyList()
        val out = ArrayList<Contact>()
        context.contentResolver.query(
            ContactsContract.CommonDataKinds.Phone.CONTENT_URI,
            arrayOf(ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME, ContactsContract.CommonDataKinds.Phone.NUMBER),
            null, null, null,
        )?.use { c -> while (c.moveToNext()) { val n = c.getString(0); val num = c.getString(1); if (n != null && num != null) out += Contact(n, num) } }
        return out
    }

    override fun call(number: String): Boolean {
        if (!context.ensure(Manifest.permission.CALL_PHONE)) return false
        context.startActivity(Intent(Intent.ACTION_CALL, Uri.fromParts("tel", number, null)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        return true
    }

    override fun text(number: String, message: String): Boolean {
        if (!context.ensure(Manifest.permission.SEND_SMS)) return false
        val sms: SmsManager = if (Build.VERSION.SDK_INT >= 31) context.getSystemService(SmsManager::class.java) else @Suppress("DEPRECATION") SmsManager.getDefault()
        sms.sendMultipartTextMessage(number, null, sms.divideMessage(message), null, null)
        return true
    }
}

/** Sees notifications and media sessions. Enabled once through root; holds no data of its own. */
class GeegNotificationListener : NotificationListenerService() {
    override fun onListenerConnected() { instance = this; connected = true }
    override fun onListenerDisconnected() { instance = null; connected = false }

    companion object {
        @Volatile var instance: GeegNotificationListener? = null
        @Volatile var connected = false
    }
}

class AndroidNotifications(private val context: Context) : Notifications {
    private fun listener(): GeegNotificationListener? {
        if (GeegNotificationListener.instance == null) RootShell.allowListener()
        return GeegNotificationListener.instance
    }

    override fun current(): List<PhoneNotification> {
        val l = listener() ?: return emptyList()
        val pm = context.packageManager
        return l.activeNotifications.orEmpty()
            .filter { it.isClearable && it.packageName != context.packageName && it.notification.flags and Notification.FLAG_GROUP_SUMMARY == 0 }
            .sortedByDescending { it.postTime }
            .map { sbn ->
                val extras = sbn.notification.extras
                val app = runCatching { pm.getApplicationLabel(pm.getApplicationInfo(sbn.packageName, 0)).toString() }.getOrDefault(sbn.packageName)
                PhoneNotification(
                    app = app,
                    title = extras.getCharSequence(Notification.EXTRA_TITLE)?.toString().orEmpty(),
                    text = extras.getCharSequence(Notification.EXTRA_TEXT)?.toString().orEmpty(),
                    key = sbn.key,
                    canReply = replyAction(sbn) != null,
                )
            }
    }

    override fun reply(key: String, message: String): Boolean {
        val sbn = listener()?.activeNotifications?.firstOrNull { it.key == key } ?: return false
        val action = replyAction(sbn) ?: return false
        val input = action.remoteInputs.first { it.allowFreeFormInput }
        val intent = Intent()
        RemoteInput.addResultsToIntent(arrayOf(input), intent, Bundle().apply { putCharSequence(input.resultKey, message) })
        return runCatching { action.actionIntent.send(context, 0, intent); true }.getOrDefault(false)
    }

    override fun dismissAll(): Boolean {
        val l = listener() ?: return false
        l.cancelAllNotifications()
        return true
    }

    private fun replyAction(sbn: StatusBarNotification): Notification.Action? =
        sbn.notification.actions?.firstOrNull { a -> a.remoteInputs?.any { it.allowFreeFormInput } == true }
}

/** Notes in a small SQLite database in Geeg's private storage. Never leaves the phone. */
class SqliteNotes(context: Context) : SQLiteOpenHelper(context, "geeg_notes.db", null, 1), NotesStore {
    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("CREATE TABLE notes (id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, saved_at INTEGER NOT NULL)")
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) = Unit

    override fun add(text: String, at: Long): Long =
        writableDatabase.insert("notes", null, ContentValues().apply { put("text", text); put("saved_at", at) })

    private fun all(): List<Note> = readableDatabase.rawQuery("SELECT id, text, saved_at FROM notes", null).use { c ->
        val out = ArrayList<Note>()
        while (c.moveToNext()) out += Note(c.getLong(0), c.getString(1), c.getLong(2))
        out
    }

    override fun search(query: String, limit: Int) = MemoryNotes.rank(all(), query, limit)
    override fun recent(limit: Int) = all().sortedByDescending { it.savedAt }.take(limit)
    override fun delete(id: Long) = writableDatabase.delete("notes", "id = ?", arrayOf(id.toString())) > 0
}
