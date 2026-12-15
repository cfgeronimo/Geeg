package app.geeg

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** cfg's D1 pick: root grants follow the feature switches; off means off. */
class GrantPlanTest {
    private val missing = listOf("android.permission.RECORD_AUDIO", "android.permission.SEND_SMS", "android.permission.CAMERA")

    @Test
    fun toolsOffGrantsOnlyWhatChatAndCallUseAndTurnsTheListenersOff() {
        val c = GrantPlan.commands(toolsOn = false, missing = missing)
        assertTrue("pm grant app.geeg android.permission.RECORD_AUDIO" in c)
        assertFalse(c.any { "SEND_SMS" in it || "CAMERA" in it })
        assertFalse(c.any { "MANAGE_EXTERNAL_STORAGE" in it || "allow_listener" in it })
        assertTrue(c.any { "disallow_listener" in it })
        assertTrue(c.any { "enabled_accessibility_services" in it && "grep -v" in it })
    }

    @Test
    fun toolsOnGrantsTheToolsPermissionsAndSpecialAccess() {
        val c = GrantPlan.commands(toolsOn = true, missing = missing)
        assertTrue("pm grant app.geeg android.permission.SEND_SMS" in c)
        assertTrue("pm grant app.geeg android.permission.CAMERA" in c)
        assertTrue(c.any { "MANAGE_EXTERNAL_STORAGE allow" in it })
        assertTrue(c.any { it.startsWith("cmd notification allow_listener") })
        assertFalse(c.any { "disallow_listener" in it })
    }

    @Test
    fun eachStepIsItsOwnCommandAndUnknownPermissionsAreNeverGranted() {
        val c = GrantPlan.commands(toolsOn = true, missing = missing + "android.permission.SOMETHING_ELSE")
        assertFalse(c.any { "SOMETHING_ELSE" in it })
        assertFalse(c.any { it.startsWith("pm grant") && ";" in it })
    }
}
