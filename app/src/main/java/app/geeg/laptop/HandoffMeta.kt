package app.geeg.laptop

import app.geeg.assist.TaskPlacement

/**
 * What the phone tells the laptop app about a hand-off, and what the laptop says back (finish plan
 * step 3 item 10, "smallest first, checked, then escalate"). Sent as "geeg" in the /v1 request:
 * {"kind": a [TaskPlacement.Job] name, "difficulty": 0-3, "call": true|false}. The answer's top-level
 * "geeg" is {"by": who answered, "checked_by": who checked it (only when checked), "pending": false}.
 */
object HandoffMeta {
    /** True while a voice call is running, so the laptop keeps to its short call budget. */
    @Volatile var inCall: Boolean = false

    /** 0 = a quick line, 1 = an ordinary question, 2 = real work, 3 = long or multi-part work. */
    fun difficulty(request: String, job: TaskPlacement.Job = TaskPlacement.classify(request)): Int {
        val words = request.trim().split(Regex("\\s+")).count { it.isNotBlank() }
        val parts = Regex("""\b(and then|then|after that|also|step \d|first|second|finally)\b|[;\n]""", RegexOption.IGNORE_CASE).findAll(request).count()
        return when {
            job == TaskPlacement.Job.CODE_OR_BUILD || job == TaskPlacement.Job.LONG_RESEARCH -> if (words > 40 || parts >= 2) 3 else 2
            job.heavy -> if (words > 60 || parts >= 3) 3 else 2
            words > 25 || parts >= 2 -> 1
            else -> 0
        }
    }

    fun forRequest(request: String, call: Boolean = inCall, extras: Map<String, String> = emptyMap()): Map<String, Any> {
        val job = TaskPlacement.classify(request)
        // "cue" and "traits" (step 7.3) ride along when Smart conversation gives them.
        return mapOf<String, Any>("kind" to job.name, "difficulty" to difficulty(request, job), "call" to call) +
            extras.filterKeys { it == "cue" || it == "traits" }.filterValues { it.isNotBlank() }
    }

    /** Set by the app: the cue and trait lines for a conversation (see MindLayer.handoffExtras). */
    @Volatile var extras: (suspend (List<app.geeg.providers.ChatMessage>, Boolean) -> Map<String, String>)? = null

    /** "L1", or "L1, checked by Claude" when the laptop says another model checked the answer. */
    fun answeredBy(model: String, by: String?, checkedBy: String?): String {
        val who = by?.takeIf { it.isNotBlank() && !model.contains(it, ignoreCase = true) }?.let { "$it $model" } ?: model
        return if (checkedBy.isNullOrBlank()) who else "$who, checked by $checkedBy"
    }
}
