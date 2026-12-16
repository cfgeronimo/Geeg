package app.geeg.diagnostics

import app.geeg.laptop.LinkState
import app.geeg.mind.MemoryCategory
import app.geeg.mind.MemoryItem
import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DiagnosticsTest {

    private val now = 1_800_000_000_000L
    private var on = true
    private var link = LinkState.WIFI
    private var linked: String? = "http://192.168.1.7:8770"
    private var log = listOf(
        "${now - 60_000}\ttimer.set\tok\t420",
        "${now - 30_000}\tweather.now\tfailed\t9100",
        "${now - 10_000}\tcalc.eval\tok\t35",
        "broken line",
    )
    private var backup: Long? = now - 3 * 3_600_000L

    private fun rows() = Diagnostics(
        model = { "gemma-4-e2b-abliterated" },
        speed = { PhoneSpeed.Last("gemma-4-e2b-abliterated", 12.5, 90) },
        handoffOn = { on },
        link = { link },
        linkedTo = { linked },
        memory = {
            listOf(
                MemoryItem(1, MemoryCategory.FACT, "secret fact about cfg", now),
                MemoryItem(2, MemoryCategory.FACT, "another", now),
                MemoryItem(3, MemoryCategory.LESSON, "a lesson", now),
            )
        },
        lastBackup = { backup },
        storageBytes = { 3L shl 30 },
        appRamBytes = { 512L shl 20 },
        freeRamBytes = { 2L shl 30 },
        toolLog = { log },
        now = { now },
        zone = ZoneId.of("UTC"),
    ).rows().toMap()

    @Test
    fun showsModelSpeedLinkMemoryBackupStorageAndRam() {
        val r = rows()
        assertEquals("gemma-4-e2b-abliterated", r["Phone model"])
        assertEquals("12.5 s, 90 tokens (7.2 tokens/s overall)", r["Last phone answer"])
        assertEquals("connected over Wi-Fi (http://192.168.1.7:8770)", r["Laptop hand-off"])
        assertEquals("3 items: fact 2, lesson 1", r["Memory"])
        assertTrue(r.getValue("Last backup").endsWith("(3 h ago)"))
        assertEquals("3.0 GB", r["Geeg's storage"])
        assertEquals("Geeg uses 512 MB; 2.0 GB free on the phone", r["RAM"])
    }

    @Test
    fun summarisesToolRunsNewestFirstAndFlagsSlowOnes() {
        val all = Diagnostics(
            model = { "m" }, handoffOn = { false }, link = { LinkState.OFF }, linkedTo = { null }, memory = { emptyList() },
            lastBackup = { null }, storageBytes = { 0 }, appRamBytes = { 0 }, freeRamBytes = { 0 }, toolLog = { log },
            speed = { null }, now = { now }, zone = ZoneId.of("UTC"),
        ).rows()
        val r = all.toMap()
        assertEquals("1 failed, 1 slower than 8 s, median 0.4 s", r["Last 3 tool runs"])
        assertEquals("off", r["Laptop hand-off"])
        assertEquals("none recorded", r["Last backup"])
        assertEquals("empty", r["Memory"])
        assertEquals("none since Geeg started", r["Last phone answer"])
        val runs = all.takeLast(3)
        assertTrue(runs[0].first.endsWith("calc.eval"))
        assertEquals("failed, 9.1 s", runs[1].second)
    }

    @Test
    fun theLinkLineFollowsTheState() {
        link = LinkState.USB
        assertEquals("connected over USB", rows()["Laptop hand-off"])
        link = LinkState.RECONNECTING
        assertEquals("reconnecting; the phone answers meanwhile", rows()["Laptop hand-off"])
        linked = null
        assertEquals("on, but not linked", rows()["Laptop hand-off"])
    }

    @Test
    fun nothingPrivateIsShown() {
        assertFalse(rows().values.any { it.contains("secret") })
    }
}
