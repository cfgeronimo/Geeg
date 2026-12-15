package app.geeg.tools

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class Wave3Test {
    private val opened = ArrayList<String>()
    private val files = object : Files {
        val all = listOf(
            FileHit("Tax return 2025.pdf", "Documents", "/sdcard/Documents/Tax return 2025.pdf", 204_800, 3),
            FileHit("lease.pdf", "Download", "/sdcard/Download/lease.pdf", 102_400, 2),
        )
        override fun find(query: String, limit: Int) = all.filter { f -> AppMatcher.norm(query).split(' ').all { it in AppMatcher.norm(f.name) } }.take(limit)
        override fun open(uri: String): Boolean { opened += uri; return true }
        override fun latestImage(screenshotsOnly: Boolean) = if (screenshotsOnly) "/s.png" else "/p.jpg"
    }
    private val ocr = object : TextReader { override suspend fun read(imageUri: String) = if (imageUri == "/s.png") "Order #123\nTotal \$42.00" else "" }
    private var screenText: String? = "Inbox\nMeeting moved to 3pm"
    private val screen = object : ScreenText { override fun current() = screenText }
    private val mapUris = ArrayList<String>()
    private val maps = object : Maps {
        override fun open(uri: String): Boolean { mapUris += uri; return true }
        override fun address(lat: Double, lon: Double) = "Main St, Austin"
    }
    private val location = object : Location { override fun lastKnown() = Place("here", 30.27, -97.74) }
    private val ran = ArrayList<String>()
    private var termuxInstalled = true
    private val termux = object : Termux {
        override fun installed() = termuxInstalled
        override fun run(name: String): Boolean { ran += name; return true }
    }
    private val translator = Translator { text, lang -> if (lang.equals("spanish", true) && text == "where is the bathroom") "\"¿Dónde está el baño?\"" else null }

    private val runner = ToolRunner(ToolRegistry(Wave3.tools(files, ocr, screen, maps, location, termux, translator)), ToolRules()) { _, _ -> null }
    private fun say(s: String) = runBlocking { runner.handle(s) }
    private fun spoken(s: String) = (say(s) as ToolRunner.Outcome.Ran).result.spoken

    @Test fun filesFindAndOpen() {
        assertEquals("Found Tax return 2025.pdf in Documents.", spoken("find my file called tax return"))
        assertEquals("Opening lease.pdf.", spoken("open the file lease"))
        assertEquals(listOf("/sdcard/Download/lease.pdf"), opened)
        assertEquals("I didn't find a file called recipes.", spoken("find the file recipes"))
    }

    @Test fun photoTextAndScreen() {
        assertEquals("It says: Order #123 Total \$42.00", spoken("read my last screenshot"))
        assertEquals("I don't see any text in it.", spoken("what does the photo say"))
        assertEquals("Inbox Meeting moved to 3pm", spoken("what's on my screen"))
        screenText = null
        assertFalse((say("read the screen") as ToolRunner.Outcome.Ran).result.ok)
    }

    @Test fun mapsDirectionsAndWhereAmI() {
        assertEquals("Directions to the airport.", spoken("take me to the airport"))
        assertEquals("google.navigation:q=the+airport&mode=d", mapUris.last())
        spoken("directions to Zilker Park walking")
        assertEquals("google.navigation:q=Zilker+Park&mode=w", mapUris.last())
        spoken("navigate to downtown by bus")
        assertTrue(mapUris.last().contains("travelmode=transit"))
        assertEquals("You're near Main St, Austin.", spoken("where am i"))
    }

    @Test fun termuxRunsOnlySavedNamedScripts() {
        assertEquals("Running backup-photos in Termux.", spoken("run my backup photos script"))
        assertEquals(listOf("backup-photos"), ran)
        assertNull(TermuxRun.scriptName("rm -rf /; echo"))
        assertNull(TermuxRun.scriptName("../etc/passwd"))
        termuxInstalled = false
        assertEquals("Termux isn't installed. Installing it needs cfg's yes.", spoken("run the cleanup script"))
    }

    @Test fun translateOffline() {
        assertEquals("¿Dónde está el baño?", spoken("how do you say where is the bathroom in spanish"))
    }

    @Test fun wave3DoesNotStealOtherRequests() {
        assertEquals(ToolRunner.Outcome.NotATool, say("where is the eiffel tower"))
    }
}
