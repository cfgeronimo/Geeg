package app.geeg

import android.content.Context
import android.content.pm.PackageInfo
import android.content.pm.PackageManager
import android.os.Build
import android.util.Log
import app.geeg.tools.RootShell

/**
 * cfg, Dec 15: Geeg should hold every permission it can, granted through root as part of the app
 * and granted again whenever one goes missing. On each start this grants every runtime permission
 * Geeg declares, plus all files, modify system settings, overlay and no battery limits.
 *
 * cfg, Dec 15 (audit decision D1, "grant follows switches"): the notification listener and the
 * accessibility service (screen reading and control) are on only while the "Phone tools" switch is
 * on, and are turned off through root when it is switched off. Every command and its result is
 * logged. Fixed commands only; nothing from speech reaches su.
 * Remove: delete this file and its calls in [GeegApplication] and the Settings factory.
 */
object RootGrants {
    private const val TAG = "GeegRoot"
    /** The Geeg app's package name. Another build of the same code (Geegee, app.geegee) passes its own. */
    private const val PKG = "app.geeg"

    /** Where the code's classes live, the same in every build whatever the package is called. */
    private const val CODE = "app.geeg"

    private fun listener(pkg: String) = "$pkg/$CODE.tools.GeegNotificationListener"
    private fun accessibility(pkg: String) = "$pkg/$CODE.tools.GeegAccessibility"

    /** Grants what Geeg holds always, and turns the switch-bound access on or off to match [phoneTools]. */
    fun apply(context: Context, phoneTools: Boolean) {
        // Every command is for the app that is running: Geegee never grants to, or takes from, the Geeg app beside it.
        val pkg = context.packageName
        app.geeg.tools.RootShell.pkg = pkg
        app.geeg.tools.RootShell.toolsOn = phoneTools
        for (command in commands(missingRuntime(context), phoneTools, pkg)) {
            val ok = RootShell.run(command)
            runCatching { Log.i(TAG, "${if (ok) "ok" else "FAILED"}: $command") }
        }
    }

    /** The su commands for one start or switch change, in order. One command per su call. */
    fun commands(missingRuntime: List<String>, phoneTools: Boolean, pkg: String = PKG): List<String> =
        missingRuntime.map { "pm grant $pkg $it" } + always(pkg) + if (phoneTools) toolsOn(pkg) else toolsOff(pkg)

    /** Kept whatever the switches say (cfg's standing decision; reasons in GEEG_TECHNICAL_DECISIONS.md D1). */
    fun always(pkg: String) = listOf(
        "appops set --uid $pkg MANAGE_EXTERNAL_STORAGE allow",
        "appops set $pkg WRITE_SETTINGS allow",
        "appops set $pkg SYSTEM_ALERT_WINDOW allow",
        "dumpsys deviceidle whitelist +$pkg",
        "cmd appops set $pkg RUN_IN_BACKGROUND allow",
        "cmd appops set $pkg RUN_ANY_IN_BACKGROUND allow",
    )

    /** Notification access and the accessibility service, added to the enabled list (others kept). */
    fun toolsOn(pkg: String) = listOf(
        "cmd notification allow_listener ${listener(pkg)}",
        "s=\$(settings get secure enabled_accessibility_services); c=${accessibility(pkg)}; " +
            "case \"\$s\" in *\$c*) ;; null|'') settings put secure enabled_accessibility_services \$c ;; " +
            "*) settings put secure enabled_accessibility_services \"\$s:\$c\" ;; esac; settings put secure accessibility_enabled 1",
    )

    /** Takes both away again; other apps' accessibility services stay enabled. */
    fun toolsOff(pkg: String) = listOf(
        "cmd notification disallow_listener ${listener(pkg)}",
        "s=\$(settings get secure enabled_accessibility_services); c=${accessibility(pkg)}; " +
            "case \"\$s\" in *\$c*) n=\$(echo \"\$s\" | tr ':' '\\n' | grep -vx \"\$c\" | paste -sd: -); " +
            "if [ -z \"\$n\" ]; then settings delete secure enabled_accessibility_services; " +
            "else settings put secure enabled_accessibility_services \"\$n\"; fi ;; esac",
    )

    val ALWAYS = always(PKG)
    val TOOLS_ON = toolsOn(PKG)
    val TOOLS_OFF = toolsOff(PKG)

    /** Runtime ("dangerous") permissions Geeg declares but doesn't hold yet. */
    fun missingRuntime(context: Context): List<String> {
        val pm = context.packageManager
        val info: PackageInfo = if (Build.VERSION.SDK_INT >= 33) {
            pm.getPackageInfo(context.packageName, PackageManager.PackageInfoFlags.of(PackageManager.GET_PERMISSIONS.toLong()))
        } else {
            @Suppress("DEPRECATION")
            pm.getPackageInfo(context.packageName, PackageManager.GET_PERMISSIONS)
        }
        return info.requestedPermissions.orEmpty().filter { name ->
            val runtime = runCatching {
                val permission = pm.getPermissionInfo(name, 0)
                // PermissionInfo.protection is API 28; before that the base type is in protectionLevel.
                val base = if (Build.VERSION.SDK_INT >= 28) {
                    permission.protection
                } else {
                    @Suppress("DEPRECATION")
                    permission.protectionLevel and android.content.pm.PermissionInfo.PROTECTION_MASK_BASE
                }
                base == android.content.pm.PermissionInfo.PROTECTION_DANGEROUS
            }.getOrDefault(false)
            runtime && context.checkSelfPermission(name) != PackageManager.PERMISSION_GRANTED
        }
    }
}
