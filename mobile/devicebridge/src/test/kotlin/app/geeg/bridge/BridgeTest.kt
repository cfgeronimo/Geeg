package app.geeg.bridge

import java.nio.file.Files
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

/**
 * The bridge against a laptop that plays the protocol frame by frame (docs/TEST_PLAN.md,
 * section 5, Gate 3: "Pairing", "Auth", "Revocation" and "Offline queue", on the phone's side).
 */
class BridgeTest {
    private val laptop = FakeLaptop()
    private val identity = MemoryIdentity()
    private val store = MemoryStore()
    private var now = 1_800_000_000_000L
    private var changes = 0
    private val facts = DeviceFacts(displayName = "N30", model = "CPH2513", androidVersion = "14", sdkInt = 34, appVersion = "0.1.0")

    private fun bridge(store: BridgeStore = this.store) =
        Bridge(identity, facts, store, laptop, clock = { now }, status = { PhoneStatus(batteryPct = 71, charging = true, network = "wifi") }, onChanged = { changes++ })

    private val bridge = bridge()

    /** Pairs from start to finish, as the owner would. */
    private fun pair(target: Bridge = bridge) {
        laptop.code = "K7M2QX9D"
        assertTrue(target.startPairing("192.168.1.5", 47611, "k7m2 qx9d"))
        target.confirmPairing()
        laptop.confirmPairing()
    }

    @After
    fun `every frame the phone sent was valid`() {
        assertEquals(emptyList<String>(), laptop.invalid)
    }

    // ---- pairing ----

    @Test
    fun `the phone shows the laptop's six digits and is paired once both sides confirmed`() {
        laptop.code = "K7M2QX9D"
        assertEquals(Connection.NOT_PAIRED, bridge.view().connection)
        assertTrue(bridge.startPairing("192.168.1.5", 47611, "k7m2 qx9d"))

        val compare = bridge.view().pairing as PairingProgress.Compare
        assertEquals("both screens show the same six digits", laptop.checkString(), compare.checkString)
        assertEquals(6, compare.checkString.length)
        assertFalse(compare.laptopConfirmed || compare.phoneConfirmed)
        assertTrue("the code is never sent", laptop.received.none { "K7M2QX9D" in it.toText() })

        laptop.confirmPairing()
        assertTrue((bridge.view().pairing as PairingProgress.Compare).laptopConfirmed)
        assertTrue("nothing is confirmed for the owner", laptop.framesOf("pair.confirm").isEmpty())
        bridge.confirmPairing()

        assertEquals(PairingProgress.Done, bridge.view().pairing)
        assertEquals(identity.publicKeyDer.toList(), laptop.paired[identity.deviceId]?.toList())
        val stored = store.load().laptop!!
        assertEquals("192.168.1.5", stored.host)
        assertEquals(47611, stored.port)
        assertEquals("the phone pins the certificate it paired with", laptop.fingerprint.toHex(), stored.fingerprint)
        assertEquals("personal", stored.tier)
        assertTrue(changes > 0)
    }

    @Test
    fun `the keyed hash waits for the owner on the phone as well`() {
        laptop.code = "K7M2QX9D"
        bridge.startPairing("192.168.1.5", 47611, "K7M2QX9D")
        bridge.confirmPairing()
        assertTrue("the laptop has not confirmed yet", laptop.framesOf("pair.confirm").isEmpty())
        assertTrue((bridge.view().pairing as PairingProgress.Compare).phoneConfirmed)
        laptop.confirmPairing()
        assertEquals(1, laptop.framesOf("pair.confirm").size)
        assertEquals(PairingProgress.Done, bridge.view().pairing)
    }

    @Test
    fun `what is typed must be a code before anything is sent`() {
        laptop.code = "K7M2QX9D"
        assertFalse(bridge.startPairing("192.168.1.5", 47611, "K7M2QX9"))
        assertFalse(bridge.startPairing("192.168.1.5", 47611, "K7M2QX9O"))
        assertEquals(0, laptop.connections)
        assertNull(bridge.view().pairing)
    }

    @Test
    fun `a wrong code ends the pairing, and nothing is pinned`() {
        laptop.code = "K7M2QX9D"
        bridge.startPairing("192.168.1.5", 47611, "K7M2QX9E")
        val compare = bridge.view().pairing as PairingProgress.Compare
        assertFalse("the digits differ, so the owner would not confirm", compare.checkString == laptop.checkString())
        // The owner confirms all the same. The keyed hash gives the wrong code away.
        bridge.confirmPairing()
        laptop.confirmPairing()
        assertTrue(bridge.view().pairing is PairingProgress.Failed)
        assertNull(store.load().laptop)
        assertEquals(Connection.NOT_PAIRED, bridge.view().connection)
        assertTrue(laptop.paired.isEmpty())
    }

    @Test
    fun `saying no on the phone tells the laptop and ends the pairing`() {
        laptop.code = "K7M2QX9D"
        bridge.startPairing("192.168.1.5", 47611, "K7M2QX9D")
        bridge.cancelPairing()
        val said = laptop.framesOf("error").single()
        assertEquals("canceled", said.text("code"))
        assertFalse(laptop.connected)
        assertNull(bridge.view().pairing)
        assertNull(store.load().laptop)
    }

    @Test
    fun `a pairing that the laptop cancels or cannot take fails`() {
        // No pairing is open on the laptop.
        bridge.startPairing("192.168.1.5", 47611, "K7M2QX9D")
        assertTrue(bridge.view().pairing is PairingProgress.Failed)

        laptop.code = "K7M2QX9D"
        bridge.startPairing("192.168.1.5", 47611, "K7M2QX9D")
        laptop.push(
            "error",
            buildJsonObject {
                put("code", "canceled")
                put("message", "The pairing was canceled on the laptop.")
                put("retryable", false)
            },
        )
        assertEquals(PairingProgress.Failed("The pairing was canceled on the laptop."), bridge.view().pairing)

        laptop.code = "K7M2QX9D"
        bridge.startPairing("192.168.1.5", 47611, "K7M2QX9D")
        laptop.drop()
        assertTrue("a pairing ends with its connection", bridge.view().pairing is PairingProgress.Failed)
    }

    // ---- signing in ----

    @Test
    fun `after pairing the phone signs in with a proof the laptop accepts`() {
        pair()
        assertTrue("the session follows the pairing by itself", laptop.signedIn)
        assertEquals(Connection.ONLINE, bridge.view().connection)
        val hello = laptop.framesOf("hello").single()
        assertEquals(identity.deviceId, hello.text("device_id"))
        assertEquals("bridge", hello.text("program"))
        val proof = laptop.framesOf("proof").single()
        assertEquals("bridge", proof.body.obj("manifest")!!.string("program"))
        assertEquals("a session starts with what waits, a snapshot and a heartbeat", 1, laptop.framesOf("sync.request").size)
        assertEquals(1, laptop.framesOf("heartbeat").size)
        assertEquals(71, laptop.framesOf("heartbeat").single().int("battery_pct"))
    }

    @Test
    fun `a certificate that does not match the pin ends the connection and is shown`() {
        pair()
        bridge.disconnect()
        val sentBefore = laptop.received.size
        // Another machine answers at the laptop's address.
        laptop.fingerprint = ByteArray(32) { 3 }
        bridge.connect()
        assertEquals(Connection.PIN_MISMATCH, bridge.view().connection)
        assertEquals("nothing was said to it", sentBefore, laptop.received.size)
        // It is not tried again behind the owner's back.
        val tries = laptop.connections
        now += 60_000
        bridge.tick()
        assertEquals(tries, laptop.connections)
        assertNotNull("the pin is kept: the laptop may be back", store.load().laptop)
    }

    @Test
    fun `a laptop that no longer knows the phone unpairs it`() {
        pair()
        bridge.disconnect()
        laptop.paired.clear()
        bridge.connect()
        assertEquals(Connection.NOT_PAIRED, bridge.view().connection)
        assertNull("the pin is deleted", store.load().laptop)
    }

    @Test
    fun `heartbeats go out on the interval the laptop set, and an offline phone tries again`() {
        laptop.heartbeatMs = 4_000
        pair()
        assertEquals(1, laptop.framesOf("heartbeat").size)
        now += 3_000
        bridge.tick()
        assertEquals(1, laptop.framesOf("heartbeat").size)
        now += 1_000
        bridge.tick()
        assertEquals(2, laptop.framesOf("heartbeat").size)

        laptop.drop()
        assertEquals(Connection.OFFLINE, bridge.view().connection)
        now += 1_000
        bridge.tick()
        assertEquals("not at once", Connection.OFFLINE, bridge.view().connection)
        now += 5_000
        bridge.tick()
        assertEquals(Connection.ONLINE, bridge.view().connection)
    }

    @Test
    fun `a session the owner closed is not opened again behind the owner's back`() {
        pair()
        bridge.disconnect()
        assertEquals(Connection.OFFLINE, bridge.view().connection)
        val tries = laptop.connections
        now += 60_000
        bridge.tick()
        assertEquals("stay connected is off", tries, laptop.connections)
        bridge.submitTask(TaskRequest(goal = "waits for the owner to connect"))
        assertEquals(1, bridge.view().waiting)
        bridge.connect()
        assertEquals(Connection.ONLINE, bridge.view().connection)
        assertEquals(0, bridge.view().waiting)
    }

    // ---- tasks and the outbox ----

    @Test
    fun `a task is sent, accepted, and its states arrive with the result`() {
        pair()
        val key = bridge.submitTask(TaskRequest(goal = "Summarise the open pull requests."))!!
        val sent = laptop.framesOf("task.submit").single()
        assertEquals(key, sent.text("idempotency_key"))
        assertEquals("agent", sent.text("kind"))
        assertEquals("personal", sent.text("sensitivity"))
        val taskId = laptop.tasks[key]!!
        assertEquals(taskId, bridge.view().tasks.single().taskId)
        assertEquals("the laptop acknowledged it", 0, bridge.view().waiting)

        val running = laptop.push(
            "task.state",
            buildJsonObject {
                put("task_id", taskId)
                put("state", "running")
                put("attempt", 1)
                put("updated_at", now)
            },
        )
        assertEquals("running", bridge.view().tasks.single().state)
        assertEquals("each state is acknowledged", running.msgId, laptop.framesOf("ack").last().re)
        laptop.push(
            "task.state",
            buildJsonObject {
                put("task_id", taskId)
                put("state", "succeeded")
                put("summary", "Three are open.")
                put("updated_at", now + 1)
            },
        )
        val done = bridge.view().tasks.single()
        assertEquals("succeeded", done.state)
        assertEquals("Three are open.", done.summary)
        assertEquals("Summarise the open pull requests.", done.goal)
    }

    @Test
    fun `a work task carries its action and what it needs`() {
        pair()
        bridge.submitTask(TaskRequest(goal = "Report the kernel version.", kind = "work", taskClass = "probe.uname", sensitivity = "work", action = "shell", requiredCapabilities = listOf("shell"), idempotent = false))
        val sent = laptop.framesOf("task.submit").single()
        assertEquals("shell", sent.body.obj("inputs")!!.string("action"))
        assertEquals("shell", (sent.body.array("required_capabilities")!![0] as kotlinx.serialization.json.JsonObject).string("name"))
        assertEquals("false", sent.body.primitiveText("idempotent"))
    }

    @Test
    fun `a task submitted offline arrives once after reconnecting`() {
        pair()
        laptop.drop()
        laptop.reachable = false
        val key = bridge.submitTask(TaskRequest(goal = "written on the train"))!!
        assertEquals(1, bridge.view().waiting)
        assertEquals(0, laptop.framesOf("task.submit").size)
        now += 6_000
        bridge.tick()
        assertEquals(Connection.OFFLINE, bridge.view().connection)
        assertEquals(1, store.load().outbox.size)

        // After a try that failed, the next one waits longer.
        laptop.reachable = true
        now += 6_000
        bridge.tick()
        assertEquals("not yet", Connection.OFFLINE, bridge.view().connection)
        now += 4_000
        bridge.tick()
        assertEquals(Connection.ONLINE, bridge.view().connection)
        val sent = laptop.framesOf("task.submit")
        assertEquals("once", 1, sent.size)
        assertEquals(key, sent.single().text("idempotency_key"))
        assertEquals("it says how long it waited", 16_000L, sent.single().ageMs)
        assertEquals(0, bridge.view().waiting)
        assertEquals(1, laptop.tasks.size)
        assertNotNull(bridge.view().tasks.single().taskId)
    }

    @Test
    fun `a submission the laptop did not acknowledge is sent again under the same id, and stays one task`() {
        pair()
        laptop.answersSubmissions = false
        bridge.submitTask(TaskRequest(goal = "sent just as the network went"))
        assertEquals(Connection.OFFLINE, bridge.view().connection)
        assertEquals("it still waits", 1, bridge.view().waiting)
        assertNull(bridge.view().tasks.single().taskId)

        laptop.answersSubmissions = true
        now += 6_000
        bridge.tick()
        val sent = laptop.framesOf("task.submit")
        assertEquals(2, sent.size)
        assertEquals("a repeat carries the same id", sent[0].msgId, sent[1].msgId)
        assertEquals("a repeated delivery gives one task", 1, laptop.tasks.size)
        assertEquals(0, bridge.view().waiting)
        assertEquals(laptop.tasks.values.single(), bridge.view().tasks.single().taskId)
    }

    @Test
    fun `an error that is the laptop's last word takes the message out of the outbox`() {
        pair()
        laptop.silentOnSubmit = true
        bridge.submitTask(TaskRequest(goal = "after a task nobody knows"))
        val sent = laptop.framesOf("task.submit").single()
        assertEquals(1, bridge.view().waiting)
        laptop.push(
            "error",
            buildJsonObject {
                put("code", "bad_message")
                put("message", "The task depends on a task that does not exist.")
                put("retryable", false)
            },
            re = sent.msgId,
        )
        assertEquals(0, bridge.view().waiting)
        val task = bridge.view().tasks.single()
        assertEquals("failed", task.state)
        assertEquals("bad_message", task.errorCode)
        assertEquals("The task depends on a task that does not exist.", task.errorMessage)

        laptop.drop()
        now += 6_000
        bridge.tick()
        assertEquals(Connection.ONLINE, bridge.view().connection)
        assertEquals("it is not sent again", 1, laptop.framesOf("task.submit").size)
    }

    @Test
    fun `a retryable error keeps the message for the next try`() {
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
        assertEquals("it still waits", 1, bridge.view().waiting)
        assertNull(bridge.view().tasks.single().state)

        laptop.silentOnSubmit = false
        laptop.drop()
        now += 6_000
        bridge.tick()
        val all = laptop.framesOf("task.submit")
        assertEquals(2, all.size)
        assertEquals(all[0].msgId, all[1].msgId)
        assertEquals(0, bridge.view().waiting)
    }

    @Test
    fun `a message the laptop repeats is acknowledged again and acted on once`() {
        pair()
        val request = laptop.approvalRequest("7d6e5f4a-3b2c-4d1e-9f0a-b1c2d3e4f5a6", "0b6a2f4e-3c1d-4e7a-9b8c-2d5e6f7a8b9c")
        val first = laptop.push("approval.request", request)
        laptop.push("approval.request", request, msgId = first.msgId)
        assertEquals(1, bridge.view().approvals.size)
        assertEquals("both deliveries are acknowledged", 2, laptop.framesOf("ack").count { it.re == first.msgId })
    }

    // ---- approvals ----

    @Test
    fun `an approval request is shown and the phone's answer decides it`() {
        pair()
        val id = "7d6e5f4a-3b2c-4d1e-9f0a-b1c2d3e4f5a6"
        laptop.approvals[id] = null
        laptop.push("approval.request", laptop.approvalRequest(id, "0b6a2f4e-3c1d-4e7a-9b8c-2d5e6f7a8b9c"))
        val shown = bridge.view().approvals.single()
        assertEquals("shell", shown.tool)
        assertEquals("git status", shown.arguments.string("command"))

        bridge.answerApproval(id, approve = true)
        val answer = laptop.framesOf("approval.answer").single()
        assertEquals("approve", answer.text("decision"))
        assertEquals("once", answer.text("scope"))
        assertTrue("an answered request no longer waits", bridge.view().approvals.isEmpty())
        val stored = store.load().approvals.single()
        assertEquals("approved", stored.decision)
        assertEquals("n30", stored.answeredBy)
        assertEquals(0, bridge.view().waiting)
    }

    @Test
    fun `an answer sent late gets the stored result back`() {
        pair()
        val id = "7d6e5f4a-3b2c-4d1e-9f0a-b1c2d3e4f5a6"
        laptop.approvals[id] = null
        laptop.push("approval.request", laptop.approvalRequest(id, "0b6a2f4e-3c1d-4e7a-9b8c-2d5e6f7a8b9c"))
        // The phone goes away with the request on its screen. The owner answers there.
        laptop.drop()
        laptop.reachable = false
        bridge.answerApproval(id, approve = true)
        assertEquals(1, bridge.view().waiting)
        // Meanwhile the owner denied it on the laptop.
        laptop.approvals[id] = laptop.resolved(id, "denied", "laptop")

        laptop.reachable = true
        now += 6_000
        bridge.tick()
        assertEquals("the answer was delivered", 1, laptop.framesOf("approval.answer").size)
        assertEquals(0, bridge.view().waiting)
        val stored = store.load().approvals.single()
        assertEquals("the laptop's stored result, not the phone's wish", "denied", stored.decision)
        assertEquals("laptop", stored.answeredBy)
    }

    @Test
    fun `the laptop's answer closes the request on the phone`() {
        pair()
        val id = "7d6e5f4a-3b2c-4d1e-9f0a-b1c2d3e4f5a6"
        laptop.push("approval.request", laptop.approvalRequest(id, "0b6a2f4e-3c1d-4e7a-9b8c-2d5e6f7a8b9c"))
        val resolved = laptop.push("approval.resolved", laptop.resolved(id, "expired", "nobody"))
        assertTrue(bridge.view().approvals.isEmpty())
        assertEquals("expired", store.load().approvals.single().decision)
        assertEquals(resolved.msgId, laptop.framesOf("ack").last().re)
    }

    @Test
    fun `a snapshot says where things stand after a time away`() {
        pair()
        val key = bridge.submitTask(TaskRequest(goal = "say hello"))!!
        val taskId = laptop.tasks[key]!!
        laptop.push("approval.request", laptop.approvalRequest("11111111-1111-4111-8111-111111111111", taskId))
        assertEquals(1, bridge.view().approvals.size)
        laptop.drop()

        // While the phone was away the task finished, the old request ended and a new one came.
        val newer = laptop.approvalRequest("22222222-2222-4222-8222-222222222222", taskId)
        laptop.snapshot = buildJsonObject {
            put(
                "tasks",
                JsonArray(
                    listOf(
                        buildJsonObject {
                            put("task_id", taskId)
                            put("state", "succeeded")
                            put("goal", "say hello")
                            put("summary", "Said hello.")
                            put("updated_at", now + 5)
                        },
                        buildJsonObject {
                            put("task_id", "c1d2e3f4-a5b6-4c7d-8e9f-0a1b2c3d4e5f")
                            put("state", "failed")
                            put("goal", "sent before this phone was reset")
                            put("error", buildJsonObject {
                                put("code", "lease_expired")
                                put("message", "The lease ran out.")
                                put("retryable", true)
                            })
                            put("updated_at", now + 6)
                        },
                    ),
                ),
            )
            put("approvals", JsonArray(listOf(newer)))
        }
        now += 6_000
        bridge.tick()
        val tasks = bridge.view().tasks
        assertEquals(2, tasks.size)
        assertEquals("succeeded", tasks[0].state)
        assertEquals("Said hello.", tasks[0].summary)
        assertEquals("sent before this phone was reset", tasks[1].goal)
        assertEquals("lease_expired", tasks[1].errorCode)
        assertEquals(listOf("22222222-2222-4222-8222-222222222222"), bridge.view().approvals.map { it.approvalId })
    }

    // ---- unpairing ----

    @Test
    fun `unpairing on the phone tells the laptop and deletes the pin`() {
        pair()
        bridge.submitTask(TaskRequest(goal = "kept as a record"))
        bridge.unpair("Reset by the owner.")
        val told = laptop.framesOf("unpair").single()
        assertEquals("Reset by the owner.", told.text("reason"))
        assertTrue(laptop.paired.isEmpty())
        assertEquals(Connection.NOT_PAIRED, bridge.view().connection)
        assertNull(store.load().laptop)
        assertEquals("the tasks stay, as a record", 1, bridge.view().tasks.size)
        assertFalse(laptop.connected)
    }

    @Test
    fun `unpairing while away takes effect at once and the laptop is told when it can be reached`() {
        pair()
        laptop.drop()
        laptop.reachable = false
        bridge.unpair()
        assertEquals("for the owner the phone is unpaired now", Connection.NOT_PAIRED, bridge.view().connection)
        assertNull(bridge.view().laptop)
        assertNotNull("the pin is kept only to tell the laptop", store.load().laptop)
        assertTrue(laptop.paired.isNotEmpty())

        laptop.reachable = true
        now += 11_000
        bridge.tick()
        assertEquals(1, laptop.framesOf("unpair").size)
        assertTrue(laptop.paired.isEmpty())
        assertNull(store.load().laptop)
        assertEquals("no snapshot is asked for in that session", 1, laptop.framesOf("sync.request").size)
    }

    @Test
    fun `the laptop unpairing the phone deletes the pin`() {
        pair()
        laptop.push("unpair", buildJsonObject { put("reason", "The owner unpaired this device.") })
        assertEquals(Connection.NOT_PAIRED, bridge.view().connection)
        assertNull(store.load().laptop)
        assertTrue(store.load().outbox.isEmpty())
    }

    // ---- restarts ----

    @Test
    fun `the pin, the outbox and the tasks survive a restart of the app`() {
        val folder = Files.createTempDirectory("geeg-bridge-test")
        val files = FileStore(folder)
        val first = bridge(files)
        pair(first)
        laptop.drop()
        laptop.reachable = false
        val key = first.submitTask(TaskRequest(goal = "written before the phone restarted"))!!

        // A new process: nothing but the files.
        val second = bridge(FileStore(folder))
        assertEquals(Connection.OFFLINE, second.view().connection)
        assertEquals(1, second.view().waiting)
        assertEquals(key, second.view().tasks.single().idempotencyKey)
        laptop.reachable = true
        second.connect()
        assertEquals(Connection.ONLINE, second.view().connection)
        assertEquals(1, laptop.framesOf("task.submit").size)
        assertEquals(0, second.view().waiting)
        assertTrue("the pin is in the file as a fingerprint, and no key is", Files.readString(folder.resolve("bridge.json")).contains(laptop.fingerprint.toHex()))
    }
}
