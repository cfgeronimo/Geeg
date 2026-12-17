package app.geeg

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Decision D1 (cfg, 2026-12-15): root grants follow the "Phone tools" switch. */
class RootGrantsTest {
    private val missing = listOf("android.permission.READ_CONTACTS")

    @Test
    fun switch_on_turns_on_notification_and_screen_access() {
        val c = RootGrants.commands(missing, phoneTools = true)
        assertTrue(c.any { it.startsWith("cmd notification allow_listener ") })
        assertTrue(c.any { "GeegAccessibility" in it && "accessibility_enabled 1" in it })
        assertFalse(c.any { "disallow_listener" in it })
    }

    @Test
    fun switch_off_turns_them_off_and_never_on() {
        val c = RootGrants.commands(missing, phoneTools = false)
        assertTrue(c.any { it.startsWith("cmd notification disallow_listener ") })
        assertTrue(c.any { "GeegAccessibility" in it && "grep -vx" in it })
        assertFalse(c.any { it.startsWith("cmd notification allow_listener") })
        assertFalse(c.any { "accessibility_enabled 1" in it })
    }

    @Test
    fun runtime_permissions_and_standing_access_are_granted_either_way() {
        for (on in listOf(true, false)) {
            val c = RootGrants.commands(missing, on)
            assertEquals("pm grant app.geeg android.permission.READ_CONTACTS", c.first())
            assertTrue(c.containsAll(RootGrants.ALWAYS))
        }
    }

    @Test
    fun each_command_is_its_own_su_call() {
        // One long "a; b; c" chain timed out the 5 s su wait (audit H2).
        for (command in RootGrants.commands(missing, true) + RootGrants.commands(missing, false)) {
            assertFalse(command, command.startsWith("pm grant") && ";" in command)
        }
    }

    @Test
    fun with_the_switch_off_reading_whats_playing_cannot_turn_access_back_on() {
        // On the N30 the listener stayed in the system list with Phone tools off: "what's playing"
        // and the notification tools called allowListener() whatever the switch said.
        app.geeg.tools.RootShell.toolsOn = false
        assertFalse(app.geeg.tools.RootShell.allowListener())
        assertFalse(app.geeg.tools.RootShell.allowAccessibility())
    }
}
