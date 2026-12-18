package app.geeg.bridge

import java.security.KeyFactory
import java.security.SecureRandom
import java.security.Signature
import java.security.spec.X509EncodedKeySpec
import java.util.Base64
import java.util.UUID
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/**
 * A laptop for the bridge's tests: it plays the laptop's side of docs/PROTOCOL.md frame by
 * frame, with no socket. It checks what a real laptop checks — the keyed hash and the proof —
 * with its own computation, and it checks every frame it is sent against the schemas.
 */
class FakeLaptop : Connector {
    /** The fingerprint of the certificate this laptop shows. A test changes it to play another laptop. */
    var fingerprint: ByteArray = ByteArray(32).also(SecureRandom()::nextBytes)

    /** False when the laptop cannot be reached. */
    var reachable = true

    /** The code on the laptop's screen while a pairing is open. */
    var code: String? = null
    var tier = "personal"

    /** When false, the laptop takes a submission and loses the connection before it answers. */
    var answersSubmissions = true

    /** When true, the laptop takes a submission and says nothing, so a test can answer for it. */
    var silentOnSubmit = false

    /** Called with a task's id after the laptop took its submission and before it answers. */
    var beforeAccepting: ((String) -> Unit)? = null

    /** When true, the laptop takes a hello and never answers it. */
    var silentOnHello = false

    /** When true, the laptop does not acknowledge heartbeats. */
    var deaf = false

    /**
     * Not a laptop but someone in its place, who tries to be pinned without the owner's
     * confirmation: `early` says "done" right after the phone's start; `no-re` and
     * `other-device` answer the phone's confirm with a "done" that is not an answer to it, or
     * that names another device.
     */
    var cheat: String? = null
    var heartbeatMs = 10_000L

    /** What the laptop puts in a snapshot. */
    var snapshot: JsonObject = buildJsonObject {
        put("tasks", JsonArray(emptyList()))
        put("approvals", JsonArray(emptyList()))
    }

    /** Public keys of the devices that are paired, by device id. */
    val paired = HashMap<String, ByteArray>()

    /** Every frame the phone sent, in order. */
    val received = ArrayList<Frame>()

    /** The tasks the laptop holds: idempotency key to task id. */
    val tasks = LinkedHashMap<String, String>()

    /** Approval requests and how they ended: approval id to the body of `approval.resolved`, or null while waiting. */
    val approvals = LinkedHashMap<String, JsonObject?>()

    /** Frames that failed their schema, with why. A test expects this to stay empty. */
    val invalid = ArrayList<String>()
    var connections = 0

    private var listener: WireListener? = null
    private var candidateKey: ByteArray? = null
    private var pairingId: String? = null
    private var nonce: ByteArray? = null
    private var helloDevice: String? = null
    private var session: String? = null

    val connected: Boolean get() = listener != null
    val signedIn: Boolean get() = session != null

    fun framesOf(type: String): List<Frame> = received.filter { it.type == type }

    override fun open(host: String, port: Int, trust: Trust, listener: WireListener): Wire {
        connections++
        val dead = object : Wire {
            override fun send(text: String) {}

            override fun close() {}
        }
        if (!reachable) {
            listener.onClosed(false)
            return dead
        }
        if (trust is Trust.Pinned && !trust.fingerprint.contentEquals(fingerprint)) {
            listener.onClosed(true)
            return dead
        }
        this.listener = listener
        session = null
        nonce = null
        val wire = object : Wire {
            override fun send(text: String) {
                if (this@FakeLaptop.listener === listener) onText(text)
            }

            override fun close() {
                if (this@FakeLaptop.listener === listener) {
                    this@FakeLaptop.listener = null
                    session = null
                }
                listener.onClosed(false)
            }
        }
        listener.onOpen(fingerprint)
        return wire
    }

    /** Sends a frame to the phone, as the laptop does without being asked. */
    fun push(type: String, body: JsonObject, re: String? = null, msgId: String = Frame.newId()): Frame {
        val frame = Frame(type, msgId, re = re, body = body)
        listener?.onText(frame.toText())
        return frame
    }

    /** Ends the connection from the laptop's side. */
    fun drop() {
        val gone = listener ?: return
        listener = null
        session = null
        gone.onClosed(false)
    }

    /** The owner confirms on the laptop that the six digits match. */
    fun confirmPairing() {
        push("pair.laptop_confirmed", buildJsonObject { put("pairing_id", pairingId) })
    }

    /** What the laptop's screen shows for the owner to compare. */
    fun checkString(): String = PairingMath.checkString(fingerprint, candidateKey!!, code!!)

    private fun reply(to: Frame, type: String, body: JsonObject = JsonObject(emptyMap())) = push(type, body, re = to.msgId)

    private fun refuse(to: Frame, code: String) {
        reply(
            to,
            "error",
            buildJsonObject {
                put("code", code)
                put("message", "Refused.")
                put("retryable", false)
            },
        )
        drop()
    }

    private fun onText(text: String) {
        val frame = Frame.parse(text) ?: return invalid.add("not a frame: $text").let {}
        Schemas.frameProblems(frame).takeIf { it.isNotEmpty() }?.let { invalid.add("${frame.type}: $it") }
        received.add(frame)
        when (frame.type) {
            "pair.start" -> {
                if (code == null) return refuse(frame, "not_paired")
                candidateKey = Base64.getDecoder().decode(frame.text("public_key"))
                pairingId = UUID.randomUUID().toString()
                reply(frame, "pair.ready", buildJsonObject { put("pairing_id", pairingId) })
                if (cheat == "early") push("pair.done", done(PairingMath.deviceId(candidateKey!!)))
            }
            "pair.confirm" -> {
                val key = candidateKey ?: return refuse(frame, "not_paired")
                val expected = PairingMath.keyedHash(fingerprint, key, code ?: "", pairingId ?: "")
                // Right or wrong, the code is used up.
                code = null
                if (frame.text("keyed_hash") != expected) return refuse(frame, "not_paired")
                val deviceId = PairingMath.deviceId(key)
                paired[deviceId] = key
                val pairingConnection = listener
                when (cheat) {
                    "no-re" -> push("pair.done", done(deviceId))
                    "other-device" -> reply(frame, "pair.done", done("ab".repeat(16)))
                    else -> reply(frame, "pair.done", done(deviceId))
                }
                // The phone may already have opened its session. Only the pairing connection ends.
                if (listener === pairingConnection) drop()
            }
            "hello" -> {
                if (silentOnHello) return
                val deviceId = frame.text("device_id")
                if (deviceId !in paired) return refuse(frame, "not_paired")
                helloDevice = deviceId
                nonce = ByteArray(32).also(SecureRandom()::nextBytes)
                reply(
                    frame,
                    "challenge",
                    buildJsonObject {
                        put("nonce", Base64.getEncoder().encodeToString(nonce))
                        put("version", 1)
                    },
                )
            }
            "proof" -> {
                val deviceId = helloDevice ?: return refuse(frame, "bad_message")
                val key = KeyFactory.getInstance("EC").generatePublic(X509EncodedKeySpec(paired[deviceId]))
                val valid = Signature.getInstance("SHA256withECDSA").run {
                    initVerify(key)
                    update(PairingMath.proofMessage(nonce!!, fingerprint, deviceId, 1))
                    verify(Base64.getDecoder().decode(frame.text("signature")))
                }
                if (!valid) return refuse(frame, "not_paired")
                session = deviceId
                reply(
                    frame,
                    "welcome",
                    buildJsonObject {
                        put("session_token", Base64.getEncoder().encodeToString(ByteArray(32)))
                        put("heartbeat_interval_ms", heartbeatMs)
                        put("lease_ms", 30_000)
                        put("tier", tier)
                        put(
                            "limits",
                            buildJsonObject {
                                put("max_frame_bytes", 1_048_576)
                                put("max_artifact_bytes", 0)
                            },
                        )
                    },
                )
            }
            else -> if (session != null) sessionFrame(frame)
        }
    }

    private fun sessionFrame(frame: Frame) {
        when (frame.type) {
            "heartbeat" -> if (!deaf) {
                reply(
                    frame,
                    "heartbeat.ack",
                    buildJsonObject {
                        put("renewed", JsonArray(emptyList()))
                        put("abandon", JsonArray(emptyList()))
                    },
                )
            }
            "task.submit" -> {
                val key = frame.text("idempotency_key")!!
                val known = key in tasks
                val taskId = tasks.getOrPut(key) { UUID.randomUUID().toString() }
                if (!answersSubmissions) return drop()
                if (silentOnSubmit) return
                beforeAccepting?.invoke(taskId)
                reply(
                    frame,
                    "task.accepted",
                    buildJsonObject {
                        put("task_id", taskId)
                        put("idempotency_key", key)
                        put("duplicate", known)
                    },
                )
                reply(frame, "ack")
            }
            "approval.answer" -> {
                val id = frame.text("approval_id")!!
                if (id !in approvals) return refuse(frame, "bad_message")
                // The first answer wins. A later one gets the stored result back.
                val result = approvals[id] ?: resolved(id, if (frame.text("decision") == "approve") "approved" else "denied", "n30").also { approvals[id] = it }
                reply(frame, "approval.resolved", result)
                reply(frame, "ack")
            }
            "sync.request" -> reply(frame, "sync.snapshot", snapshot)
            "unpair" -> {
                paired.remove(session)
                reply(frame, "ack")
                drop()
            }
        }
    }

    private fun done(deviceId: String): JsonObject = buildJsonObject {
        put("device_id", deviceId)
        put("display_name", "N30")
        put("tier", tier)
    }

    fun resolved(approvalId: String, decision: String, by: String): JsonObject = buildJsonObject {
        put("approval_id", approvalId)
        put("decision", decision)
        if (decision != "expired") put("scope", "once")
        put("answered_by", by)
        put("resolved_at", 1_800_000_000_000)
    }

    fun approvalRequest(approvalId: String, taskId: String): JsonObject = buildJsonObject {
        put("approval_id", approvalId)
        put("task_id", taskId)
        put("tool", "shell")
        put("tool_class", "side_effect")
        put("arguments", buildJsonObject { put("command", "git status") })
        put("warnings", JsonArray(emptyList()))
        put("expires_at", 1_800_000_900_000)
    }
}
