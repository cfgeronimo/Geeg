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
 * Geeg declares, plus the special accesses (all files, modify system settings, notification
 * listener, accessibility, no battery limits). Fixed commands only; nothing from speech reaches su.
 * Remove: delete this file and its call in [GeegApplication].
 */
object RootGrants {
    private const val TAG = "GeegRoot"
    private const val PKG = "app.geeg"

    fun grantMissing(context: Context) {
        val missing = missingRuntime(context)
        val commands = missing.map { "pm grant $PKG $it" } + listOf(
            "appops set --uid $PKG MANAGE_EXTERNAL_STORAGE allow",
            "appops set $PKG WRITE_SETTINGS allow",
            "appops set $PKG SYSTEM_ALERT_WINDOW allow",
            "cmd notification allow_listener $PKG/$PKG.tools.GeegNotificationListener",
            "dumpsys deviceidle whitelist +$PKG",
            "cmd appops set $PKG RUN_IN_BACKGROUND allow",
            "cmd appops set $PKG RUN_ANY_IN_BACKGROUND allow",
        )
        val ok = RootShell.run(commands.joinToString("; ")) && RootShell.allowAccessibility()
        runCatching { Log.i(TAG, "granted ${missing.size} runtime permissions and special access, ok=$ok") }
    }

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
