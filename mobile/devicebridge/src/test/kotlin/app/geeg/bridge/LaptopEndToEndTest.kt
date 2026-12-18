package app.geeg.bridge

import java.io.BufferedReader
import java.io.BufferedWriter
import java.io.File
import java.nio.file.Files
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test

/**
 * The bridge against the laptop's real listener, over real TLS on the loopback address
 * (docs/TEST_PLAN.md, section 5, Gate 3, "End to end, automated": the N30 sends a task and the
 * laptop receives it). The laptop is `geeg-listener-probe`, the real core and listener in a
 * throwaway folder, which does on standard input what the owner would do on its screen.
 *
 * It runs only when Gradle is given the probe: `-Pgeeg.probe=<path>`, as scripts/check.ps1
 * does. A plain `gradlew test` skips it.
 */
class LaptopEndToEndTest {
    /** The laptop, as a process. */
    private class Probe(path: String) : AutoCloseable {
        private val folder = Files.createTempDirectory("geeg-bridge-e2e").toFile()
        private val process: Process = ProcessBuilder(path, folder.absolutePath).redirectError(ProcessBuilder.Redirect.INHERIT).start()
        private val output: BufferedReader = process.inputStream.bufferedReader()
        private val input: BufferedWriter = process.outputStream.bufferedWriter()
        val port: Int
        val fingerprint: String

        init {
            val ready = Json.parseToJsonElement(output.readLine() ?: error("the probe said nothing")) as JsonObject
            port = ready["port"]!!.jsonPrimitive.int
            fingerprint = ready["fingerprint"]!!.jsonPrimitive.content
        }

        /** Asks the laptop to do something, as its owner would on its screen. */
        fun ask(line: String): JsonObject {
            input.write(line)
            input.newLine()
            input.flush()
            val answer = Json.parseToJsonElement(output.readLine() ?: error("the probe ended")) as JsonObject
            answer.string("error")?.let { error("the laptop refused \"$line\": $it") }
            return answer
        }

        fun tasks(): List<JsonObject> = (ask("""{"cmd":"tasks"}""")["tasks"] as JsonArray).map { it as JsonObject }

        fun devices(): List<JsonObject> = (ask("""{"cmd":"devices"}""")["devices"] as JsonArray).map { it as JsonObject }

        fun approvals(): List<JsonObject> = (ask("""{"cmd":"approvals"}""")["approvals"] as JsonArray).map { it as JsonObject }

        override fun close() {
            runCatching {
                input.write("""{"cmd":"quit"}""")
                input.newLine()
                input.flush()
            }
            if (!process.waitFor(5, java.util.concurrent.TimeUnit.SECONDS)) process.destroyForcibly()
            folder.deleteRecursively()
        }
    }

    private val facts = DeviceFacts(displayName = "N30 (JVM)", model = "jvm-test", androidVersion = "14", sdkInt = 34, appVersion = "0.1.0")

    /** Waits until something is true, letting the bridge's time pass meanwhile. */
    private fun await(what: String, bridge: Bridge, seconds: Int = 20, condition: () -> Boolean) {
        val until = System.currentTimeMillis() + seconds * 1000L
        while (System.currentTimeMillis() < until) {
            bridge.tick()
            if (condition()) return
            Thread.sleep(50)
        }
        error("timed out after $seconds s waiting for: $what. The bridge shows ${bridge.view()}")
    }

    private fun work(goal: String) = TaskRequest(goal = goal, kind = "work", taskClass = "probe.e2e", action = "probe", requiredCapabilities = listOf("shell"))

    @Test
    fun `the bridge pairs, signs in, sends tasks, answers an approval, catches up and is unpaired`() {
        val path = System.getProperty("geeg.probe")
        assumeTrue("no laptop to talk to: run through scripts/check.ps1", path != null && File(path).exists())
        Probe(path).use { laptop ->
            val identity = MemoryIdentity()
            val store = MemoryStore()
            val bridge = Bridge(identity, facts, store, OkHttpConnector(), status = { PhoneStatus(batteryPct = 64, charging = false, network = "wifi") })

            // Pairing: the owner reads the code off the laptop and types it into the phone.
            val code = laptop.ask("""{"cmd":"pair","tier":"personal"}""").string("code")!!
            assertTrue(bridge.startPairing("127.0.0.1", laptop.port, code.lowercase()))
            await("the six digits", bridge) { bridge.view().pairing is PairingProgress.Compare }
            val onPhone = (bridge.view().pairing as PairingProgress.Compare).checkString
            val onLaptop = laptop.ask("""{"cmd":"pairing"}""").obj("pairing")!!
            assertEquals("both screens show the same six digits", onLaptop.string("check_string"), onPhone)
            assertEquals("N30 (JVM)", onLaptop.string("device_name"))
            laptop.ask("""{"cmd":"confirm"}""")
            bridge.confirmPairing()
            await("the pairing to finish and the session to open", bridge) { bridge.view().connection == Connection.ONLINE }
            assertEquals(PairingProgress.Done, bridge.view().pairing)
            assertEquals("the phone pinned the laptop's certificate", laptop.fingerprint, store.load().laptop!!.fingerprint)
            assertEquals(JsonNull, laptop.ask("""{"cmd":"pairing"}""")["pairing"])

            // The laptop lists the phone, online, with what its heartbeat said.
            await("the laptop to see the heartbeat", bridge) { laptop.devices().single().primitiveText("battery_pct") == "64" }
            val listed = laptop.devices().single()
            assertEquals(identity.deviceId, listed.string("id"))
            assertEquals("personal", listed.string("tier"))
            assertEquals("true", listed.primitiveText("online"))

            // The N30 sends a task and the laptop receives it, runs it, and says how it went.
            val first = bridge.submitTask(work("sent from the bridge fake:run=1s"))!!
            await("the task to succeed", bridge) { bridge.view().tasks.single().state == "succeeded" }
            val done = bridge.view().tasks.single()
            assertNotNull("the result's summary came with the last state", done.summary)
            assertEquals(0, bridge.view().waiting)
            val held = laptop.tasks().single()
            assertEquals(done.taskId, held.string("id"))
            assertEquals("n30", held.string("origin"))
            assertEquals(identity.deviceId, held.string("origin_device_id"))
            assertEquals("succeeded", held.string("state"))
            assertEquals(first, done.idempotencyKey)

            // A task that asks first: the request is shown on the phone, and the phone's answer decides it.
            bridge.submitTask(work("needs a yes fake:approve fake:run=1s"))
            await("the approval request", bridge) { bridge.view().approvals.size == 1 }
            val request = bridge.view().approvals.single()
            assertEquals("shell", request.tool)
            bridge.answerApproval(request.approvalId, approve = true)
            await("the approved task to succeed", bridge) { bridge.view().tasks.last().state == "succeeded" }
            val answered = laptop.approvals().single()
            assertEquals("one record: the laptop holds the phone's answer", "approved", answered.string("state"))
            assertEquals("n30", answered.string("answered_by"))
            assertTrue(bridge.view().approvals.isEmpty())

            // The phone drops off the network. A task written meanwhile arrives once it is back, once.
            bridge.disconnect()
            await("the laptop to see the phone go", bridge) { laptop.devices().single().primitiveText("online") == "false" }
            bridge.submitTask(work("written while away fake:run=1s"))
            assertEquals(1, bridge.view().waiting)
            assertEquals(2, laptop.tasks().size)
            bridge.connect()
            await("the task from the outbox to succeed", bridge) { bridge.view().waiting == 0 && bridge.view().tasks.last().state == "succeeded" }
            assertEquals("a task submitted offline arrives once", 3, laptop.tasks().size)

            // Another machine at the laptop's address: the pin does not fit, and nothing is said to it.
            Probe(path).use { stranger ->
                val pinned = store.load().laptop!!
                val moved = MemoryStore(store.load().copy(laptop = pinned.copy(port = stranger.port)))
                val fooled = Bridge(identity, facts, moved, OkHttpConnector())
                fooled.connect()
                await("the mismatch to show", fooled) { fooled.view().connection == Connection.PIN_MISMATCH }
                assertTrue("the stranger heard nothing", stranger.devices().isEmpty())
                assertFalse(stranger.fingerprint == laptop.fingerprint)
            }

            // The owner unpairs on the laptop: the phone is told, forgets the pin, and is refused from then on.
            laptop.ask("""{"cmd":"unpair","id":"${identity.deviceId}"}""")
            await("the phone to learn it was unpaired", bridge) { bridge.view().connection == Connection.NOT_PAIRED }
            assertNull(store.load().laptop)
            assertEquals("true", laptop.devices().single().primitiveText("unpaired"))
            assertEquals("the tasks stay on the phone, as a record", 3, bridge.view().tasks.size)
        }
    }
}
