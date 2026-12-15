package app.geeg

import android.content.Intent
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/** The phone's assistant button (long-press power) opens a call; a normal launch does not. */
@RunWith(RobolectricTestRunner::class)
class AssistButtonTest {
    @Test fun assistAndVoiceCommandOpenACall() {
        assertTrue(MainActivity.isAssist(Intent(Intent.ACTION_ASSIST)))
        assertTrue(MainActivity.isAssist(Intent(Intent.ACTION_VOICE_COMMAND)))
    }

    @Test fun normalLaunchDoesNot() {
        assertFalse(MainActivity.isAssist(Intent(Intent.ACTION_MAIN)))
        assertFalse(MainActivity.isAssist(null))
    }
}
