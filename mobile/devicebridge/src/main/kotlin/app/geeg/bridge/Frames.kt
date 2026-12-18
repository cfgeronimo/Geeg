package app.geeg.bridge

import java.util.UUID
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put

/** The version of the protocol this code speaks. */
const val PROTOCOL_VERSION = 1

/** The largest frame, in bytes. */
const val MAX_FRAME_BYTES = 1_048_576

/**
 * One WebSocket message (docs/PROTOCOL.md, section 2). The body stays JSON: a receiver ignores
 * fields it does not know, so nothing here fails on a field a later laptop adds.
 */
data class Frame(
    val type: String,
    val msgId: String,
    val re: String? = null,
    val sentAt: Long? = null,
    val ageMs: Long? = null,
    val body: JsonObject = JsonObject(emptyMap()),
) {
    fun toJson(): JsonObject = buildJsonObject {
        put("v", PROTOCOL_VERSION)
        put("type", type)
        put("msg_id", msgId)
        re?.let { put("re", it) }
        sentAt?.let { put("sent_at", it) }
        ageMs?.let { put("age_ms", it) }
        put("body", body)
    }

    fun toText(): String = toJson().toString()

    fun text(name: String): String? = (body[name] as? JsonPrimitive)?.contentOrNull

    fun long(name: String): Long? = (body[name] as? JsonPrimitive)?.longOrNull

    fun int(name: String): Int? = (body[name] as? JsonPrimitive)?.intOrNull

    companion object {
        fun newId(): String = UUID.randomUUID().toString()

        /** A new message with a fresh id. */
        fun of(type: String, body: JsonObject = JsonObject(emptyMap()), re: String? = null): Frame =
            Frame(type = type, msgId = newId(), re = re, body = body)

        /** Says that the message [re] arrived and is stored. */
        fun ack(re: String): Frame = of("ack", re = re)

        fun error(code: String, message: String, re: String? = null): Frame =
            of(
                "error",
                buildJsonObject {
                    put("code", code)
                    put("message", message)
                    put("retryable", false)
                },
                re,
            )

        /**
         * Reads one frame. Null for anything that is not a frame of this version: text that is
         * not JSON, a missing type or id, or a body that is not an object.
         */
        fun parse(text: String): Frame? {
            if (text.length > MAX_FRAME_BYTES) return null
            val json = runCatching { Json.parseToJsonElement(text) }.getOrNull() as? JsonObject ?: return null
            if ((json["v"] as? JsonPrimitive)?.intOrNull != PROTOCOL_VERSION) return null
            val type = json.string("type") ?: return null
            val msgId = json.string("msg_id") ?: return null
            val body = json["body"] as? JsonObject ?: return null
            return Frame(
                type = type,
                msgId = msgId,
                re = json.string("re"),
                sentAt = (json["sent_at"] as? JsonPrimitive)?.longOrNull,
                ageMs = (json["age_ms"] as? JsonPrimitive)?.longOrNull,
                body = body,
            )
        }
    }
}

internal fun JsonObject.string(name: String): String? = (this[name] as? JsonPrimitive)?.takeIf { it.isString }?.content

internal fun JsonObject.obj(name: String): JsonObject? = this[name] as? JsonObject

internal fun JsonObject.array(name: String): JsonArray? = this[name] as? JsonArray

internal fun JsonElement.asObject(): JsonObject? = this as? JsonObject

/** What the phone is, for its manifest (docs/PROTOCOL.md, section 5). Read from the phone, never assumed. */
data class DeviceFacts(
    val displayName: String,
    val model: String,
    val androidVersion: String,
    val sdkInt: Int,
    val appVersion: String,
    /** The kinds of network the phone has: `wifi`, `cellular`, `ethernet`, `mesh`. */
    val networks: List<String> = listOf("wifi"),
)

/** What a heartbeat says about the phone now. Anything the phone does not report stays out. */
data class PhoneStatus(
    val batteryPct: Int? = null,
    val charging: Boolean? = null,
    val network: String? = null,
)

/** The bridge's manifest. A bridge runs no tasks: it sends them and answers approvals. */
fun manifestOf(identity: Identity, facts: DeviceFacts): JsonObject = buildJsonObject {
    put("device_id", identity.deviceId)
    put("display_name", facts.displayName.take(64))
    put("model", facts.model.take(64))
    put("android_version", facts.androidVersion.take(16))
    put("sdk_int", facts.sdkInt)
    put("program", "bridge")
    put("app_version", facts.appVersion.take(64))
    put("key_storage", identity.keyStorage)
    put(
        "capabilities",
        buildJsonObject {
            put("shell", false)
            put("display", buildJsonObject { put("present", true) })
            put("network", JsonArray(facts.networks.map(::JsonPrimitive)))
        },
    )
    put(
        "limits",
        buildJsonObject {
            put("concurrent_tasks", 0)
            put("max_artifact_bytes", 0)
        },
    )
}

internal fun JsonObject.primitiveText(name: String): String? = runCatching { this[name]?.jsonPrimitive?.contentOrNull }.getOrNull()

internal fun JsonObject.child(name: String): JsonObject? = runCatching { this[name]?.jsonObject }.getOrNull()
