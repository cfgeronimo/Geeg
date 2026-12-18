package app.geeg.dot

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.add
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put

/**
 * The phone's side of the Geeg Laptop app's hand-off routes (docs/LAPTOP_APP.md "N30 hand-off"),
 * all of them open to the phone token:
 *   POST /handoff {"text", "swarm": "auto", "max_tokens"}  starts a task or a job split over the workers
 *   GET  /handoff/<id>?since=<state>&wait=25               waits for a change
 *   POST /handoff/<id>/cancel, POST /handoff/<id>/feedback {"good"}
 * [post] and [get] return (HTTP status, body), or null when hand-off is off, not linked, or no route
 * answered. The laptop only writes text; anything that sends, pays or deletes is confirmed on the phone.
 */
class LaptopJobs(
    private val post: suspend (path: String, body: String) -> Pair<Int, String>?,
    private val get: suspend (path: String, timeoutMs: Int) -> Pair<Int, String>?,
) {
    /** The laptop's view of one job. [swarm] and [kind] come with a new job only (its triage). */
    data class View(
        val id: String,
        val state: String,
        val progress: String,
        val text: String?,
        val error: String?,
        val final: Boolean,
        val swarm: Boolean?,
        val kind: String?,
        /** The laptop holds it until cfg says yes (it would send, delete, pay or install something). */
        val needsYes: Boolean,
    )

    sealed interface Started {
        data class Ok(val view: View) : Started

        /** [why] is a sentence Geegee can say. */
        data class Failed(val why: String, val unreachable: Boolean) : Started
    }

    sealed interface Look {
        data class Seen(val view: View) : Look

        /** The laptop has no such job (any more). */
        data object Gone : Look
        data object Unreachable : Look
    }

    /**
     * Starts the laptop on [task]. With [swarm] null the laptop decides how to run it and may hold
     * it for a yes; with [swarm] set (after cfg's yes on the phone) it runs as decided, unheld.
     */
    suspend fun start(task: String, swarm: Boolean? = null, kind: String? = null): Started {
        val body = buildJsonObject {
            put("text", task)
            // The job's own brief as the system message: nothing about cfg goes with a job (see DotPrompt.TASK_BRIEF).
            put(
                "messages",
                buildJsonArray {
                    add(buildJsonObject { put("role", "system"); put("content", DotPrompt.TASK_BRIEF) })
                    add(buildJsonObject { put("role", "user"); put("content", task) })
                },
            )
            if (swarm == null) {
                put("swarm", "auto")
            } else {
                put("swarm", swarm)
                put("needs_approval", false)
                if (kind != null) put("kind", kind)
            }
            put("max_tokens", MAX_TOKENS)
        }.toString()
        val (code, reply) = post("/handoff", body) ?: return Started.Failed("I can't reach the laptop right now.", unreachable = true)
        if (code == 401 || code == 403) return Started.Failed("The laptop did not accept Geegee's token.", unreachable = false)
        val json = parse(reply)
        val view = json?.takeIf { code in 200..299 }?.let(::viewOf)
        if (view != null) return Started.Ok(view)
        val said = json?.string("error")?.trim()?.trimEnd('.')?.takeIf { it.isNotEmpty() && code in 200..499 }
        return Started.Failed(if (said != null) "The laptop said: $said." else "The laptop could not take that just now.", unreachable = false)
    }

    /** The job now; with [waitSeconds] the laptop holds the answer until its state differs from [since]. */
    suspend fun view(id: String, since: String? = null, waitSeconds: Int = 0): Look {
        if (!ID.matches(id)) return Look.Gone
        val query = if (since == null && waitSeconds <= 0) "" else
            "?since=" + java.net.URLEncoder.encode(since.orEmpty(), "UTF-8") + "&wait=" + waitSeconds.coerceIn(0, MAX_WAIT_S)
        val (code, reply) = get("/handoff/$id$query", (waitSeconds.coerceIn(0, MAX_WAIT_S) + EXTRA_WAIT_S) * 1000) ?: return Look.Unreachable
        if (code == 404) return Look.Gone
        if (code !in 200..299) return Look.Unreachable
        return parse(reply)?.let(::viewOf)?.let { Look.Seen(it) } ?: Look.Unreachable
    }

    suspend fun cancel(id: String): Boolean {
        if (!ID.matches(id)) return false
        val (code, reply) = post("/handoff/$id/cancel", "{}") ?: return false
        return code in 200..299 && parse(reply)?.get("ok")?.let { (it as? JsonPrimitive)?.booleanOrNull } != false
    }

    /** cfg's thumbs up or down; the laptop's learner counts it double for the worker and model that answered. */
    suspend fun feedback(id: String, good: Boolean): Boolean {
        if (!ID.matches(id)) return false
        val (code, _) = post("/handoff/$id/feedback", buildJsonObject { put("good", good) }.toString()) ?: return false
        return code in 200..299
    }

    private fun parse(body: String): JsonObject? = runCatching { Json.parseToJsonElement(body).jsonObject }.getOrNull()

    private fun JsonObject.string(name: String): String? = (this[name] as? JsonPrimitive)?.takeIf { it !is JsonNull }?.contentOrNull

    private fun viewOf(json: JsonObject): View? {
        val id = json.string("id")?.takeIf { ID.matches(it) } ?: return null
        val state = json.string("state") ?: return null
        val triage = json["triage"] as? JsonObject
        val progress = when (val p = json["progress"]) {
            null, is JsonNull -> ""
            is JsonPrimitive -> p.content
            else -> p.toString()
        }
        return View(
            id = id,
            state = state,
            progress = progress,
            text = json.string("text")?.takeIf { it.isNotBlank() },
            error = json.string("error")?.takeIf { it.isNotBlank() },
            final = (json["final"] as? JsonPrimitive)?.booleanOrNull == true,
            swarm = triage?.let { (it.string("route") ?: it.string("mode")) == "swarm" },
            kind = triage?.string("kind"),
            needsYes = state == "awaiting_approval",
        )
    }

    private companion object {
        /** The laptop's own ids only ("t12", "j3"): nothing else is ever put into a URL. */
        val ID = Regex("^[tj]\\d{1,12}$")
        const val MAX_TOKENS = 1024
        const val MAX_WAIT_S = 30

        /** The phone waits this much longer than the laptop holds the request. */
        const val EXTRA_WAIT_S = 10
    }
}
