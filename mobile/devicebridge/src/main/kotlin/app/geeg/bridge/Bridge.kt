package app.geeg.bridge

import java.util.Base64
import java.util.UUID
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.put

/** Whether the phone can reach its laptop. */
enum class Connection {
    /** No laptop is paired, or the laptop unpaired this phone. */
    NOT_PAIRED,
    OFFLINE,
    CONNECTING,
    ONLINE,

    /** The laptop showed another certificate than the one this phone paired with. The owner is told. */
    PIN_MISMATCH,
}

/** How far a pairing has come, for the phone's screen. */
sealed interface PairingProgress {
    data object Connecting : PairingProgress

    /** Both screens show six digits. The owner compares them and confirms on each. */
    data class Compare(val checkString: String, val laptopConfirmed: Boolean, val phoneConfirmed: Boolean) : PairingProgress

    data object Done : PairingProgress

    data class Failed(val reason: String) : PairingProgress
}

/** A task the owner asks for from the phone. */
data class TaskRequest(
    val goal: String,
    /** `agent` for work that needs a model; `work` for a concrete action. */
    val kind: String = "agent",
    val taskClass: String = "manual",
    /** `personal`: the owner's own words, which never go to a worker phone. */
    val sensitivity: String = "personal",
    /** For `work`: `probe`, `shell` or `script`. */
    val action: String? = null,
    val requiredCapabilities: List<String> = emptyList(),
    /** False when a repeat would do harm. */
    val idempotent: Boolean = true,
)

/** What the phone's screens show. */
data class BridgeView(
    val connection: Connection,
    val pairing: PairingProgress?,
    val laptop: Laptop?,
    val tasks: List<TaskEntry>,
    /** The approval requests that wait for an answer. */
    val approvals: List<ApprovalEntry>,
    /** How many messages wait for the laptop to acknowledge them. */
    val waiting: Int,
)

/**
 * The N30's side of the protocol: pairing, signing in, sending tasks, answering approvals, and
 * the outbox that keeps what the laptop has not acknowledged (docs/PROTOCOL.md).
 *
 * It owns no thread and no timer. The connection calls it when something arrives, and the host
 * calls [tick] about once a second, so the same code runs in a test, in a service and on a
 * screen. Every call is safe from any thread.
 */
class Bridge(
    private val identity: Identity,
    private val facts: DeviceFacts,
    private val store: BridgeStore,
    private val connector: Connector,
    private val clock: () -> Long = System::currentTimeMillis,
    private val status: () -> PhoneStatus = { PhoneStatus() },
    private val onChanged: () -> Unit = {},
) {
    private class PairingRun(val code: String, val host: String, val port: Int) {
        var fingerprint: ByteArray? = null
        var pairingId: String? = null
        var laptopConfirmed = false
        var phoneConfirmed = false
        var confirmSent = false
    }

    private val lock = Any()
    private var state: BridgeState = store.load()
    private var wire: Wire? = null

    /** Raised for each connection, so that what an old connection still says is ignored. */
    private var generation = 0
    private var run: PairingRun? = null
    private var progress: PairingProgress? = null
    private var online = false
    private var connecting = false

    /** The host wants a session: "stay connected" is on. A lost connection is then tried again. */
    private var wanted = true
    private var pinMismatch = false
    private var heartbeatMs = 10_000L
    private var lastBeatAt = 0L
    private var lastTryAt = 0L

    // ---- for the screens ----

    fun view(): BridgeView = synchronized(lock) {
        val paired = state.laptop?.takeUnless { it.unpairing }
        BridgeView(
            connection = when {
                paired == null -> Connection.NOT_PAIRED
                pinMismatch -> Connection.PIN_MISMATCH
                online -> Connection.ONLINE
                connecting -> Connection.CONNECTING
                else -> Connection.OFFLINE
            },
            pairing = progress,
            laptop = paired,
            tasks = state.tasks,
            approvals = state.approvals.filter { it.decision == null },
            waiting = state.outbox.size,
        )
    }

    // ---- pairing ----

    /**
     * Starts pairing with the laptop at this address, with the code the owner read off the
     * laptop's screen. False when what was typed is not a code. The code itself is never sent.
     */
    fun startPairing(host: String, port: Int, typedCode: String): Boolean {
        val code = PairingMath.normalizeCode(typedCode) ?: return false
        act {
            closeWire()
            run = PairingRun(code, host, port)
            progress = PairingProgress.Connecting
            open(host, port, Trust.FirstUse)
        }
        return true
    }

    /** The owner says on the phone that the six digits match the laptop's. */
    fun confirmPairing() = act {
        val pairing = run ?: return@act
        pairing.phoneConfirmed = true
        showCompare(pairing)
        maybeConfirm(pairing)
    }

    /** The owner says no on the phone. The code is used up. */
    fun cancelPairing() = act {
        if (run == null) return@act
        send(Frame.error("canceled", "The owner canceled the pairing on the phone."))
        run = null
        progress = null
        closeWire()
    }

    // ---- the session ----

    /** Opens a session with the paired laptop, if there is one and none is open, and keeps trying. */
    fun connect() = act {
        wanted = true
        openSession()
    }

    /** Closes the session and stops trying, until [connect] is called again. What must arrive waits in the outbox. */
    fun disconnect() = act {
        wanted = false
        closeWire()
    }

    /**
     * Lets time pass: a heartbeat when one is due, and another try to connect after a while
     * offline. The host calls this about once a second.
     */
    fun tick() = act {
        val now = clock()
        if (online && now - lastBeatAt >= heartbeatMs) heartbeat(now)
        if (wanted && wire == null && run == null && state.laptop != null && !pinMismatch && now - lastTryAt >= RETRY_MS) openSession()
    }

    /**
     * Sends a task to the laptop and returns its idempotency key. Offline, it waits in the
     * outbox and is sent once the laptop is reached; sending it twice still makes one task.
     */
    fun submitTask(request: TaskRequest): String {
        val key = UUID.randomUUID().toString()
        act {
            val body = buildJsonObject {
                put("idempotency_key", key)
                put("kind", request.kind)
                put("task_class", request.taskClass)
                put("sensitivity", request.sensitivity)
                put("goal", request.goal)
                request.action?.let { action ->
                    put(
                        "inputs",
                        buildJsonObject {
                            put("action", action)
                            put("input_artifacts", JsonArray(emptyList()))
                        },
                    )
                }
                if (request.requiredCapabilities.isNotEmpty()) {
                    put("required_capabilities", JsonArray(request.requiredCapabilities.map { buildJsonObject { put("name", it) } }))
                }
                if (!request.idempotent) put("idempotent", false)
            }
            state = state.copy(tasks = state.tasks + TaskEntry(idempotencyKey = key, goal = request.goal, updatedAt = clock()))
            enqueue("task.submit", body)
        }
        return key
    }

    /** The owner's answer to an approval request. The laptop holds the one record; the first answer wins. */
    fun answerApproval(approvalId: String, approve: Boolean, scope: String = "once") = act {
        enqueue(
            "approval.answer",
            buildJsonObject {
                put("approval_id", approvalId)
                put("decision", if (approve) "approve" else "deny")
                put("scope", scope)
            },
        )
    }

    /**
     * Unpairs on the phone. The pin is no longer used for anything but telling the laptop, which
     * happens now if it can be reached and otherwise at the next chance. After that everything
     * about the laptop is deleted.
     */
    fun unpair(reason: String? = null) = act {
        val laptop = state.laptop ?: return@act
        state = state.copy(laptop = laptop.copy(unpairing = true), outbox = emptyList(), approvals = emptyList())
        save()
        unpairReason = reason
        // The laptop must be told, whatever "stay connected" says.
        wanted = true
        if (online) sendUnpair() else openSession()
    }

    private var unpairReason: String? = null

    // ---- inside ----

    private fun act(work: () -> Unit) {
        synchronized(lock) { work() }
        onChanged()
    }

    private fun save() = store.save(state)

    private fun send(frame: Frame) {
        wire?.send(frame.toText())
    }

    private fun closeWire() {
        generation++
        wire?.close()
        wire = null
        online = false
        connecting = false
    }

    private fun open(host: String, port: Int, trust: Trust) {
        val mine = ++generation
        connecting = true
        lastTryAt = clock()
        // A connector may call back before it has returned the connection: at once when the
        // laptop cannot be reached, and in tests always. What it says then is kept until the
        // connection is in place, so that an answer to it has somewhere to go.
        var ready = false
        val early = ArrayList<() -> Unit>()
        val listener = object : WireListener {
            private fun at(work: () -> Unit) = act {
                when {
                    mine != generation -> Unit
                    ready -> work()
                    else -> early.add(work)
                }
            }

            override fun onOpen(fingerprint: ByteArray) = at { opened(fingerprint) }

            override fun onText(text: String) = at { received(text) }

            override fun onClosed(pinMismatch: Boolean) = at { closed(pinMismatch) }
        }
        wire = connector.open(host, port, trust, listener)
        ready = true
        for (work in early) if (mine == generation) work()
    }

    private fun openSession() {
        val laptop = state.laptop ?: return
        if (wire != null || run != null) return
        val pin = laptop.fingerprint.hexToBytes() ?: return
        pinMismatch = false
        open(laptop.host, laptop.port, Trust.Pinned(pin))
    }

    private fun opened(fingerprint: ByteArray) {
        val pairing = run
        if (pairing != null) {
            pairing.fingerprint = fingerprint
            send(
                Frame.of(
                    "pair.start",
                    buildJsonObject {
                        put("public_key", Base64.getEncoder().encodeToString(identity.publicKeyDer))
                        put("manifest", manifestOf(identity, facts))
                    },
                ),
            )
            return
        }
        send(
            Frame.of(
                "hello",
                buildJsonObject {
                    put("device_id", identity.deviceId)
                    put("versions", JsonArray(listOf(JsonPrimitive(PROTOCOL_VERSION))))
                    put("program", "bridge")
                    put("program_version", facts.appVersion.take(64))
                },
            ),
        )
    }

    private fun closed(mismatch: Boolean) {
        wire = null
        online = false
        connecting = false
        // The next try waits a while, counted from now.
        lastTryAt = clock()
        if (mismatch) pinMismatch = true
        if (run != null) {
            // A pairing lives and dies with its connection.
            run = null
            if (progress != PairingProgress.Done) progress = PairingProgress.Failed("The connection to the laptop closed. Pair again with a new code.")
        }
    }

    private fun received(text: String) {
        val frame = Frame.parse(text) ?: return
        val pairing = run
        if (pairing != null) pairingFrame(pairing, frame) else sessionFrame(frame)
    }

    private fun showCompare(pairing: PairingRun) {
        val fingerprint = pairing.fingerprint ?: return
        if (pairing.pairingId == null) return
        progress = PairingProgress.Compare(
            checkString = PairingMath.checkString(fingerprint, identity.publicKeyDer, pairing.code),
            laptopConfirmed = pairing.laptopConfirmed,
            phoneConfirmed = pairing.phoneConfirmed,
        )
    }

    /** The keyed hash is sent only when the owner has confirmed on both screens. */
    private fun maybeConfirm(pairing: PairingRun) {
        val fingerprint = pairing.fingerprint ?: return
        val pairingId = pairing.pairingId ?: return
        if (!pairing.laptopConfirmed || !pairing.phoneConfirmed || pairing.confirmSent) return
        pairing.confirmSent = true
        send(
            Frame.of(
                "pair.confirm",
                buildJsonObject {
                    put("pairing_id", pairingId)
                    put("keyed_hash", PairingMath.keyedHash(fingerprint, identity.publicKeyDer, pairing.code, pairingId))
                },
            ),
        )
    }

    private fun pairingFrame(pairing: PairingRun, frame: Frame) {
        when (frame.type) {
            "pair.ready" -> {
                pairing.pairingId = frame.text("pairing_id")
                showCompare(pairing)
            }
            "pair.laptop_confirmed" -> {
                pairing.laptopConfirmed = true
                showCompare(pairing)
                maybeConfirm(pairing)
            }
            "pair.done" -> {
                val fingerprint = pairing.fingerprint ?: return
                state = BridgeState(
                    laptop = Laptop(pairing.host, pairing.port, fingerprint.toHex(), frame.text("tier") ?: "personal"),
                    tasks = state.tasks,
                )
                save()
                run = null
                progress = PairingProgress.Done
                // The laptop closes this connection. The session that follows proves the pin.
                closeWire()
                wanted = true
                openSession()
            }
            "error" -> {
                run = null
                progress = PairingProgress.Failed(
                    if (frame.text("code") == "canceled") "The pairing was canceled on the laptop." else "The laptop refused the pairing. Pair again with a new code.",
                )
                closeWire()
            }
        }
    }

    private fun sessionFrame(frame: Frame) {
        val laptop = state.laptop ?: return
        when (frame.type) {
            "challenge" -> {
                val nonce = runCatching { Base64.getDecoder().decode(frame.text("nonce") ?: "") }.getOrNull() ?: return
                val version = frame.int("version") ?: return
                val pin = laptop.fingerprint.hexToBytes() ?: return
                if (nonce.size != 32 || version != PROTOCOL_VERSION) return
                val signature = identity.sign(PairingMath.proofMessage(nonce, pin, identity.deviceId, version))
                send(
                    Frame.of(
                        "proof",
                        buildJsonObject {
                            put("signature", Base64.getEncoder().encodeToString(signature))
                            put("manifest", manifestOf(identity, facts))
                        },
                        re = frame.msgId,
                    ),
                )
            }
            "welcome" -> {
                online = true
                connecting = false
                heartbeatMs = frame.long("heartbeat_interval_ms")?.coerceIn(1_000L, 3_600_000L) ?: 10_000L
                if (laptop.unpairing) {
                    sendUnpair()
                    return
                }
                val now = clock()
                // What the laptop did not acknowledge is sent again, under the same ids.
                state.outbox.forEach { entry ->
                    send(Frame(entry.type, entry.msgId, sentAt = now, ageMs = (now - entry.createdAt).coerceAtLeast(0), body = entry.body))
                }
                send(Frame.of("sync.request"))
                heartbeat(now)
            }
            "ack" -> frame.re?.let(::acknowledged)
            "error" -> errorFrame(frame)
            "task.accepted" -> {
                val key = frame.text("idempotency_key") ?: return
                val taskId = frame.text("task_id") ?: return
                updateTask({ it.idempotencyKey == key }) { it.copy(taskId = taskId) }
            }
            "task.state" -> stored(frame) { taskState(frame.body) }
            "approval.request" -> stored(frame) { approvalRequest(frame.body) }
            "approval.resolved" -> stored(frame) { approvalResolved(frame.body) }
            "sync.snapshot" -> snapshot(frame.body)
            "unpair" -> forgetLaptop()
        }
    }

    /**
     * A message the laptop repeats until it is acknowledged. It is acted on once, whatever is
     * stored about it is saved, and only then is it acknowledged. An answer to one of the
     * phone's own messages is not acknowledged: it is not in the laptop's outbox.
     */
    private fun stored(frame: Frame, apply: () -> Unit) {
        if (frame.msgId !in state.seen) {
            apply()
            state = state.copy(seen = (state.seen + frame.msgId).takeLast(SEEN_KEPT))
            save()
        }
        if (frame.re == null) send(Frame.ack(frame.msgId))
    }

    private fun acknowledged(msgId: String) {
        val entry = state.outbox.find { it.msgId == msgId }
        if (entry == null && state.laptop?.unpairing == true && msgId == unpairId) {
            forgetLaptop()
            return
        }
        if (entry == null) return
        state = state.copy(outbox = state.outbox - entry)
        save()
    }

    private fun errorFrame(frame: Frame) {
        val code = frame.text("code")
        if (!online && code == "not_paired") {
            // The laptop no longer knows this phone: it was unpaired there.
            forgetLaptop()
            return
        }
        val entry = state.outbox.find { it.msgId == frame.re } ?: return
        if ((frame.body["retryable"] as? JsonPrimitive)?.contentOrNull == "true") return
        // The laptop's last word on that message: it is not sent again.
        state = state.copy(outbox = state.outbox - entry)
        entry.body.string("idempotency_key")?.let { key ->
            updateTask({ it.idempotencyKey == key }) {
                it.copy(state = "failed", errorCode = code, errorMessage = frame.text("message"), updatedAt = clock())
            }
        }
        save()
    }

    private fun updateTask(which: (TaskEntry) -> Boolean, change: (TaskEntry) -> TaskEntry) {
        state = state.copy(tasks = state.tasks.map { if (which(it)) change(it) else it })
        save()
    }

    private fun taskState(body: JsonObject) {
        val taskId = body.string("task_id") ?: return
        val error = body.obj("error")
        val change = { task: TaskEntry ->
            task.copy(
                taskId = taskId,
                state = body.string("state") ?: task.state,
                errorCode = error?.string("code"),
                errorMessage = error?.string("message"),
                summary = body.string("summary") ?: task.summary,
                goal = body.string("goal") ?: task.goal,
                updatedAt = body.primitiveText("updated_at")?.toLongOrNull() ?: task.updatedAt,
            )
        }
        if (state.tasks.none { it.taskId == taskId }) {
            // A task this phone sent before it lost its own record of it.
            state = state.copy(tasks = state.tasks + change(TaskEntry(idempotencyKey = taskId, goal = "")))
        } else {
            state = state.copy(tasks = state.tasks.map { if (it.taskId == taskId) change(it) else it })
        }
    }

    private fun approvalOf(body: JsonObject): ApprovalEntry? {
        return ApprovalEntry(
            approvalId = body.string("approval_id") ?: return null,
            taskId = body.string("task_id") ?: return null,
            tool = body.string("tool") ?: return null,
            toolClass = body.string("tool_class") ?: "side_effect",
            arguments = body.obj("arguments") ?: JsonObject(emptyMap()),
            warnings = body.array("warnings")?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull } ?: emptyList(),
            expiresAt = body.primitiveText("expires_at")?.toLongOrNull() ?: 0,
        )
    }

    private fun approvalRequest(body: JsonObject) {
        val request = approvalOf(body) ?: return
        if (state.approvals.none { it.approvalId == request.approvalId }) state = state.copy(approvals = state.approvals + request)
    }

    private fun approvalResolved(body: JsonObject) {
        val id = body.string("approval_id") ?: return
        state = state.copy(
            approvals = state.approvals.map {
                if (it.approvalId == id) it.copy(decision = body.string("decision"), answeredBy = body.string("answered_by")) else it
            },
        )
    }

    /** Where things stand on the laptop, after a time away. It replaces what the phone believed. */
    private fun snapshot(body: JsonObject) {
        body.array("tasks")?.forEach { item -> item.asObject()?.let(::taskState) }
        val waiting = body.array("approvals")?.mapNotNull { it.asObject()?.let(::approvalOf) } ?: emptyList()
        val ids = waiting.map { it.approvalId }.toSet()
        // A request that no longer waits on the laptop ended while the phone was away.
        val kept = state.approvals.filter { it.decision != null || it.approvalId in ids }
        state = state.copy(approvals = kept + waiting.filter { new -> kept.none { it.approvalId == new.approvalId } })
        save()
    }

    private fun enqueue(type: String, body: JsonObject) {
        val entry = OutboxEntry(Frame.newId(), type, body, clock())
        // Stored first: a message that was sent but not stored would be lost with the connection.
        state = state.copy(outbox = state.outbox + entry)
        save()
        if (online) send(Frame(entry.type, entry.msgId, sentAt = entry.createdAt, body = entry.body))
    }

    private fun heartbeat(now: Long) {
        lastBeatAt = now
        val phone = status()
        send(
            Frame.of(
                "heartbeat",
                buildJsonObject {
                    put("free_slots", 0)
                    put("leases", JsonArray(emptyList()))
                    phone.batteryPct?.let { put("battery_pct", it.coerceIn(0, 100)) }
                    phone.charging?.let { put("charging", it) }
                    phone.network?.let { put("network", it) }
                },
            ),
        )
    }

    private var unpairId: String? = null

    private fun sendUnpair() {
        val frame = Frame.of("unpair", buildJsonObject { unpairReason?.let { put("reason", it.take(200)) } })
        unpairId = frame.msgId
        send(frame)
    }

    /** Deletes the pin and everything that was waiting for the laptop. The tasks stay, as a record. */
    private fun forgetLaptop() {
        state = BridgeState(tasks = state.tasks)
        save()
        unpairId = null
        closeWire()
    }

    private companion object {
        /** How long the bridge waits before it tries the laptop again. */
        const val RETRY_MS = 5_000L

        /** How many message ids from the laptop are remembered. */
        const val SEEN_KEPT = 256
    }
}
