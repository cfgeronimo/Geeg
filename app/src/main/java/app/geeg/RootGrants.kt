package app.geeg

import android.content.Context
import android.content.pm.PackageInfo
import android.content.pm.PackageManager
import android.os.Build
import android.util.Log
import app.geeg.tools.RootShell

/**
 * What root grants, worked out from the feature switches (cfg's pick D1, Dec 15: "grant follows
 * switches"). Pure, so it is tested on the JVM.
 */
object GrantPlan {
    private const val PKG = "app.geeg"
    const val ACCESSIBILITY = "$PKG/$PKG.tools.GeegAccessibility"
    const val LISTENER = "$PKG/$PKG.tools.GeegNotificationListener"

    /** Needed by the chat and the voice call themselves, so always granted. */
    val CORE = setOf("android.permission.RECORD_AUDIO", "android.permission.POST_NOTIFICATIONS")

    /** Granted only while the phone tools switch is on. */
    val TOOLS = setOf(
        "android.permission.ACCESS_COARSE_LOCATION", "android.permission.ACCESS_FINE_LOCATION",
        "android.permission.READ_CALENDAR", "android.permission.WRITE_CALENDAR", "android.permission.READ_CONTACTS",
        "android.permission.CALL_PHONE", "android.permission.SEND_SMS", "android.permission.READ_SMS",
        "android.permission.RECEIVE_SMS", "android.permission.READ_PHONE_STATE", "android.permission.READ_CALL_LOG",
        "android.permission.CAMERA", "android.permission.READ_MEDIA_IMAGES", "android.permission.READ_MEDIA_AUDIO",
        "android.permission.BLUETOOTH_CONNECT", "com.termux.permission.RUN_COMMAND",
    )

    /** One root command per step, so a failure names its step. [missing] = runtime permissions not held. */
    fun commands(toolsOn: Boolean, missing: Collection<String>): List<String> {
        val wanted = CORE + if (toolsOn) TOOLS else emptySet()
        val grants = missing.filter { it in wanted }.sorted().map { "pm grant $PKG $it" }
        val always = listOf("dumpsys deviceidle whitelist +$PKG", "cmd appops set $PKG RUN_ANY_IN_BACKGROUND allow")
        val tools = if (toolsOn) {
            listOf(
                "appops set --uid $PKG MANAGE_EXTERNAL_STORAGE allow",
                "appops set $PKG WRITE_SETTINGS allow",
                "appops set $PKG SYSTEM_ALERT_WINDOW allow",
                "cmd notification allow_listener $LISTENER",
                addAccessibility(),
            )
        } else {
            // Off means off: the listener and the screen reader are turned off again.
            listOf("cmd notification disallow_listener $LISTENER", removeAccessibility())
        }
        return grants + always + tools
    }

    private fun addAccessibility() =
        "s=\$(settings get secure enabled_accessibility_services); case \"\$s\" in *$ACCESSIBILITY*) ;; " +
            "null|'') settings put secure enabled_accessibility_services $ACCESSIBILITY ;; " +
            "*) settings put secure enabled_accessibility_services \"\$s:$ACCESSIBILITY\" ;; esac; " +
            "settings put secure accessibility_enabled 1"

    private fun removeAccessibility() =
        "s=\$(settings get secure enabled_accessibility_services); case \"\$s\" in *$ACCESSIBILITY*) " +
            "n=\$(echo \"\$s\" | tr ':' '\\n' | grep -v '^$ACCESSIBILITY\$' | paste -sd: -); " +
            "if [ -n \"\$n\" ]; then settings put secure enabled_accessibility_services \"\$n\"; " +
            "else settings delete secure enabled_accessibility_services; fi ;; esac"
}

/**
 * Root grants what Geeg's switched-on features use, on every start and whenever a switch changes
 * (cfg, Dec 15). Each step is its own `su` call with a timeout; every result is logged under
 * "GeegRoot". Remove: delete this file and its calls in [GeegApplication] and the Settings switch.
 */
object RootGrants {
    private const val TAG = "GeegRoot"

    fun apply(context: Context, toolsOn: Boolean) {
        val commands = GrantPlan.commands(toolsOn, missingRuntime(context))
        val failed = commands.filterNot { RootShell.run(it, timeoutSeconds = 15) }
        runCatching {
            Log.i(TAG, "tools=$toolsOn: ${commands.size - failed.size}/${commands.size} root steps ok")
            failed.forEach { Log.w(TAG, "failed: $it") }
        }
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
            val runtime = runCatching { isDangerous(pm.getPermissionInfo(name, 0)) }.getOrDefault(false)
            runtime && context.checkSelfPermission(name) != PackageManager.PERMISSION_GRANTED
        }
    }

    private fun isDangerous(info: android.content.pm.PermissionInfo): Boolean =
        if (Build.VERSION.SDK_INT >= 28) {
            info.protection == android.content.pm.PermissionInfo.PROTECTION_DANGEROUS
        } else {
            @Suppress("DEPRECATION")
            (info.protectionLevel and android.content.pm.PermissionInfo.PROTECTION_MASK_BASE) ==
                android.content.pm.PermissionInfo.PROTECTION_DANGEROUS
        }
}
