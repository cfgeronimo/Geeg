package app.geeg.bridge

import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.StandardCopyOption
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject

/** The laptop this phone is paired with: where it was last reached, and the pin. */
@Serializable
data class Laptop(
    val host: String,
    val port: Int,
    /** SHA-256 of the laptop's certificate, in hexadecimal. The only thing the bridge trusts. */
    val fingerprint: String,
    /** The tier the owner chose on the laptop: `personal` or `worker`. */
    val tier: String,
    /** The owner unpaired on the phone. The laptop is told at the next chance, then all of this is deleted. */
    val unpairing: Boolean = false,
)

/** A message that must reach the laptop. It stays until the laptop acknowledges it. */
@Serializable
data class OutboxEntry(
    val msgId: String,
    val type: String,
    val body: JsonObject,
    val createdAt: Long,
)

/** A task this phone sent. */
@Serializable
data class TaskEntry(
    val idempotencyKey: String,
    val goal: String,
    /** The laptop's id for it, once the laptop has accepted it. */
    val taskId: String? = null,
    val state: String? = null,
    val errorCode: String? = null,
    val errorMessage: String? = null,
    /** The summary of the result, once it succeeded. */
    val summary: String? = null,
    val updatedAt: Long = 0,
)

/** An approval request the laptop showed this phone. */
@Serializable
data class ApprovalEntry(
    val approvalId: String,
    val taskId: String,
    val tool: String,
    val toolClass: String,
    val arguments: JsonObject,
    val warnings: List<String>,
    val expiresAt: Long,
    /** `approved`, `denied` or `expired`, once it has ended. */
    val decision: String? = null,
    /** `laptop`, `n30` or `nobody`. */
    val answeredBy: String? = null,
)

/** Everything the bridge keeps between starts. */
@Serializable
data class BridgeState(
    val laptop: Laptop? = null,
    val outbox: List<OutboxEntry> = emptyList(),
    val tasks: List<TaskEntry> = emptyList(),
    val approvals: List<ApprovalEntry> = emptyList(),
    /** The ids of the newest messages from the laptop, so a repeat is not acted on twice. */
    val seen: List<String> = emptyList(),
)

/** Where the bridge keeps its state. It has its own storage, separate from the chat app's. */
interface BridgeStore {
    fun load(): BridgeState

    fun save(state: BridgeState)
}

/** Keeps the state in memory. For tests. */
class MemoryStore(private var state: BridgeState = BridgeState()) : BridgeStore {
    override fun load(): BridgeState = state

    override fun save(state: BridgeState) {
        this.state = state
    }
}

/**
 * Keeps the state in one JSON file in a folder of the bridge's own. A write goes to a second
 * file first and then takes the first one's place, so the file is either the old state or the
 * new one, never half of each.
 */
class FileStore(private val folder: Path) : BridgeStore {
    private val file = folder.resolve("bridge.json")
    private val json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = true
    }

    override fun load(): BridgeState {
        if (!Files.exists(file)) return BridgeState()
        // A file that cannot be read is not a reason to lose the pin without saying so.
        return json.decodeFromString(BridgeState.serializer(), String(Files.readAllBytes(file), Charsets.UTF_8))
    }

    override fun save(state: BridgeState) {
        Files.createDirectories(folder)
        val partial = folder.resolve("bridge.json.partial")
        Files.write(partial, json.encodeToString(BridgeState.serializer(), state).toByteArray(Charsets.UTF_8))
        try {
            Files.move(partial, file, StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE)
        } catch (_: java.nio.file.AtomicMoveNotSupportedException) {
            Files.move(partial, file, StandardCopyOption.REPLACE_EXISTING)
        }
    }
}
