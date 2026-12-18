package app.geeg.bridge

import java.io.File
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** What an independent review of the bridge found. Each test failed before its fix. */
class ReviewTest {
    private val laptop = FakeLaptop()
    private val identity = MemoryIdentity()
    private val store = MemoryStore()
    private var now = 1_800_000_000_000L
    private val facts = DeviceFacts(displayName = "N30", model = "CPH2513", androidVersion = "14", sdkInt = 34, appVersion = "0.1.0")
    private var onChanged: () -> Unit = {}
    private val bridge = Bridge(identity, facts, store, laptop, clock = { now }, onChanged = { onChanged() })

    private fun pair() {
        laptop.code = "K7M2QX9D"
        assertTrue(bridge.startPairing("192.168.1.5", 47611, "K7M2QX9D"))
        bridge.confirmPairing()
        laptop.confirmPairing()
        assertEquals(Connection.ONLINE, bridge.view().connection)
    }

    @After
    fun `every frame the phone sent was valid`() {
        assertEquals(emptyList<String>(), laptop.invalid)
    }

    // ---- nothing is pinned without the owner ----

    @Test
    fun `a done that comes before the phone confirmed pins nothing`() {
        laptop.code = "K7M2QX9D"
        laptop.cheat = "early"
        bridge.startPairing("192.168.1.5", 47611, "K7M2QX9D")
        assertNull("the owner was never asked: nothing may be pinned", store.load().laptop)
        assertTrue(bridge.view().pairing !is PairingProgress.Done)
        assertEquals(Connection.NOT_PAIRED, bridge.view().connection)
        assertEquals("the phone said nothing more to it", 0, laptop.framesOf("hello").size)
    }

    @Test
    fun `a done that does not answer the phone's own confirm pins nothing`() {
        laptop.code = "K7M2QX9D"
        laptop.cheat = "no-re"
        bridge.startPairing("192.168.1.5", 47611, "K7M2QX9D")
        bridge.confirmPairing()
        laptop.confirmPairing()
        assertEquals(1, laptop.framesOf("pair.confirm").size)
        assertNull(store.load().laptop)
        assertTrue(bridge.view().pairing is PairingProgress.Failed)
    }

    @Test
    fun `a done about another device pins nothing`() {
        laptop.code = "K7M2QX9D"
        laptop.cheat = "other-device"
        bridge.startPairing("192.168.1.5", 47611, "K7M2QX9D")
        bridge.confirmPairing()
        laptop.confirmPairing()
        assertNull(store.load().laptop)
        assertTrue(bridge.view().pairing is PairingProgress.Failed)
    }

    @Test
    fun `a confirmation that names another pairing does not count as the laptop's`() {
        laptop.code = "K7M2QX9D"
        bridge.startPairing("192.168.1.5", 47611, "K7M2QX9D")
        bridge.confirmPairing()
        laptop.push("pair.laptop_confirmed", buildJsonObject { put("pairing_id", "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d") })
        assertFalse((bridge.view().pairing as PairingProgress.Compare).laptopConfirmed)
        assertTrue(laptop.framesOf("pair.confirm").isEmpty())
        laptop.confirmPairing()
        assertEquals(PairingProgress.Done, bridge.view().pairing)
    }

    // ---- tasks ----

    @Test
    fun `a state that arrives before the laptop's acceptance does not make a second task`() {
        pair()
        // The laptop takes the task, and the connection is lost before it answers.
        laptop.answersSubmissions = false
        bridge.submitTask(TaskRequest(goal = "sent just as the network went"))
        laptop.answersSubmissions = true
        // Back online the laptop first sends what waited for the phone: how the task went.
        laptop.beforeAccepting = { taskId ->
            laptop.push(
                "task.state",
                buildJsonObject {
                    put("task_id", taskId)
                    put("state", "succeeded")
                    put("summary", "Done while the phone was away.")
                    put("updated_at", now)
                },
            )
        }
        now += 6_000
        bridge.tick()
        val tasks = bridge.view().tasks
        assertEquals("one task, not two", 1, tasks.size)
        assertEquals("sent just as the network went", tasks[0].goal)
        assertEquals(laptop.tasks.values.single(), tasks[0].taskId)
        assertEquals("succeeded", tasks[0].state)
        assertEquals("Done while the phone was away.", tasks[0].summary)
    }

    @Test
    fun `a task cannot be sent while no laptop is paired`() {
        assertNull(bridge.submitTask(TaskRequest(goal = "to nobody")))
        assertTrue(bridge.view().tasks.isEmpty())
        assertEquals(0, bridge.view().waiting)
        pair()
        assertNotNull(bridge.submitTask(TaskRequest(goal = "to the laptop")))
        laptop.push("unpair", buildJsonObject {})
        assertNull("unpaired by the laptop", bridge.submitTask(TaskRequest(goal = "too late")))
        assertEquals(1, bridge.view().tasks.size)
    }

    @Test
    fun `a retryable error makes the phone send the message again by itself`() {
        pair()
        laptop.silentOnSubmit = true
        bridge.submitTask(TaskRequest(goal = "the laptop is busy"))
        val sent = laptop.framesOf("task.submit").single()
        laptop.push(
            "error",
            buildJsonObject {
                put("code", "internal")
                put("message", "The laptop could not take this message now.")
                put("retryable", true)
            },
            re = sent.msgId,
        )
        laptop.silentOnSubmit = false
        now += 1_000
        bridge.tick()
        assertEquals("not at once", 1, laptop.framesOf("task.submit").size)
        now += 5_000
        bridge.tick()
        val all = laptop.framesOf("task.submit")
        assertEquals("on the same connection, a while later", 2, all.size)
        assertEquals(all[0].msgId, all[1].msgId)
        assertEquals(0, bridge.view().waiting)
        assertEquals(1, laptop.connections - 1)
    }

    @Test
    fun `finished tasks and answered requests are not kept for ever`() {
        pair()
        val tasks = (0 until 400).map { n ->
            buildJsonObject {
                put("task_id", "00000000-0000-4000-8000-%012d".format(n))
                put("state", if (n >= 395) "running" else "succeeded")
                put("goal", "task $n")
                put("updated_at", now + n)
            }
        }
        laptop.snapshot = buildJsonObject {
            put("tasks", JsonArray(tasks))
            put("approvals", JsonArray(emptyList()))
        }
        laptop.drop()
        now += 6_000
        bridge.tick()
        val kept = bridge.view().tasks
        assertEquals(300, kept.size)
        assertEquals("the ones still open are all kept", 5, kept.count { it.state == "running" })
        assertTrue("and the newest of the finished", kept.any { it.goal == "task 394" })
        assertTrue(kept.none { it.goal == "task 0" })

        for (n in 0 until 80) {
            val id = "11111111-1111-4111-8111-%012d".format(n)
            laptop.push("approval.request", laptop.approvalRequest(id, "00000000-0000-4000-8000-000000000399"))
            laptop.push("approval.resolved", laptop.resolved(id, "denied", "laptop"))
        }
        assertEquals(50, store.load().approvals.size)
    }

    // ---- the connection ----

    @Test
    fun `a laptop that takes the connection and says nothing is given up and tried again`() {
        pair()
        laptop.drop()
        laptop.silentOnHello = true
        now += 6_000
        bridge.tick()
        assertEquals(Connection.CONNECTING, bridge.view().connection)
        now += 14_000
        bridge.tick()
        assertEquals("still within the time allowed", Connection.CONNECTING, bridge.view().connection)
        now += 2_000
        bridge.tick()
        assertEquals(Connection.OFFLINE, bridge.view().connection)
        assertFalse("the dead connection was closed", laptop.connected)

        laptop.silentOnHello = false
        now += 60_000
        bridge.tick()
        assertEquals(Connection.ONLINE, bridge.view().connection)
    }

    @Test
    fun `a session that hears nothing from the laptop for too long is closed`() {
        pair()
        laptop.deaf = true
        // Heartbeats go out every ten seconds, and nothing comes back.
        repeat(24) {
            now += 1_000
            bridge.tick()
        }
        assertEquals("two heartbeats without an answer are not yet the end", Connection.ONLINE, bridge.view().connection)
        repeat(3) {
            now += 1_000
            bridge.tick()
        }
        assertEquals(Connection.OFFLINE, bridge.view().connection)
        laptop.deaf = false
        now += 6_000
        bridge.tick()
        assertEquals(Connection.ONLINE, bridge.view().connection)
    }

    @Test
    fun `the waits between tries grow while the laptop is away, and start again after a session`() {
        pair()
        laptop.drop()
        laptop.reachable = false
        val before = laptop.connections
        // One tick a second for two minutes.
        val tries = ArrayList<Int>()
        repeat(120) { second ->
            now += 1_000
            val had = laptop.connections
            bridge.tick()
            if (laptop.connections > had) tries.add(second + 1)
        }
        assertEquals("after 5, 10, 20, 40 seconds, each counted from the try before", listOf(5, 15, 35, 75), tries)
        assertEquals(4, laptop.connections - before)

        laptop.reachable = true
        now += 80_000
        bridge.tick()
        assertEquals(Connection.ONLINE, bridge.view().connection)
        laptop.drop()
        now += 5_000
        bridge.tick()
        assertEquals("after a session the first wait is short again", Connection.ONLINE, bridge.view().connection)
    }

    @Test
    fun `an address that cannot be one is refused before anything is tried`() {
        laptop.code = "K7M2QX9D"
        for ((host, port) in listOf("" to 47611, "192.168.1.5 x" to 47611, "host/path" to 47611, "192.168.1.5" to 0, "192.168.1.5" to 70_000)) {
            assertFalse("$host:$port", bridge.startPairing(host, port, "K7M2QX9D"))
        }
        assertEquals(0, laptop.connections)
        assertNull(bridge.view().pairing)
        assertTrue("spaces around an address are the owner's thumb", bridge.startPairing(" 192.168.1.5 ", 47611, "K7M2QX9D"))
    }

    @Test
    fun `a connection that cannot even be started leaves the bridge able to go on`() {
        pair()
        laptop.drop()
        val broken = Bridge(identity, facts, store, { _, _, _, _ -> throw IllegalArgumentException("no such address") }, clock = { now })
        assertTrue(broken.startPairing("192.168.1.5", 47611, "K7M2QX9D"))
        assertTrue(broken.view().pairing is PairingProgress.Failed)
        broken.connect()
        assertEquals("it is offline, not stuck", Connection.OFFLINE, broken.view().connection)
    }

    @Test
    fun `the host is told of a change only when the bridge has let go of its state`() {
        pair()
        val blocked = AtomicInteger(0)
        onChanged = {
            // If the bridge still held its lock here, another thread could not read it.
            val reader = thread { bridge.view() }
            reader.join(2_000)
            if (reader.isAlive) blocked.incrementAndGet()
        }
        bridge.submitTask(TaskRequest(goal = "say hello"))
        bridge.disconnect()
        bridge.connect()
        laptop.drop()
        assertEquals("the host was called while the bridge held its state", 0, blocked.get())
    }

    // ---- what the phone's system has ----

    @Test
    fun `the bridge uses nothing an Android 10 phone lacks`() {
        val sources = File(Repo.root, "mobile/devicebridge/src/main").walkTopDown().filter { it.extension == "kt" }.toList()
        assertTrue(sources.size >= 5)
        // These came with Java 11 and reached Android only at API 33.
        val late = listOf("Files.readString", "Files.writeString")
        val used = sources.flatMap { file -> late.filter { it in file.readText() }.map { "${file.name}: $it" } }
        assertEquals(emptyList<String>(), used)
    }
}
