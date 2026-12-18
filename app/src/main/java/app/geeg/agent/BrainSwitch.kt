package app.geeg.agent

/**
 * cfg's pick of a model service, changed by saying so (cfg, Dec 18: "connected and ready to go and
 * I'll just swap through them"). Only a service that can be asked right now is ever picked; one
 * that bills him says so when it is taken.
 */
class BrainSwitch(
    /** True when a service has its key, or needs none and those are allowed. */
    private val usable: suspend (BrainProvider) -> Boolean,
    private val current: () -> BrainChoice?,
    /** Saves the pick: no service = automatic; no model = that service's model stays as it is. */
    private val pick: (BrainProvider?, String?) -> Unit,
    /** The "Cloud brain" switch. */
    private val on: suspend () -> Boolean = { true },
) : app.geeg.dot.BrainSwap {

    override suspend fun next(): String {
        val ready = BrainProvider.entries.filter { usable(it) }
        if (ready.isEmpty()) return NONE_READY
        // Round and round: automatic, then each service that is ready.
        val round: List<BrainProvider?> = listOf<BrainProvider?>(null) + ready
        val next = round[(round.indexOf(current()?.provider).coerceAtLeast(0) + 1) % round.size]
        pick(next, null)
        return if (next == null) "Back on automatic: the free services, the strongest first." else "Now on ${name(next)}." + bills(next) + off()
    }

    /** The models of [service] in the order they are gone through: its picks for thinking, then the others. */
    private fun modelsOf(service: BrainProvider): List<String> = service.models.values.flatten().distinct()

    override suspend fun nextModel(): String {
        val picked = current()?.takeIf { usable(it.provider) }
        // On automatic the first service that would be asked is the one whose models are gone through.
        val service = picked?.provider ?: BrainProvider.order(Purpose.REASON).firstOrNull { usable(it) } ?: return NONE_READY
        val models = modelsOf(service)
        val next = models[(models.indexOf(picked?.model) + 1) % models.size]
        pick(service, next)
        return "Now on ${name(service)}, model $next." + bills(service) + off()
    }

    /** A model of a service that is ready, by a few words of its name: "glyph cluster", "nemotron ultra", "helium". */
    private suspend fun modelNamed(name: String): BrainChoice? {
        val words = Said.norm(name).split(' ').filter { it.isNotBlank() && it !in FILLER }
        if (words.isEmpty()) return null
        // The service in use first: the same model may be on several.
        for (service in (listOfNotNull(current()?.provider) + BrainProvider.entries).distinct()) {
            if (!usable(service)) continue
            modelsOf(service).firstOrNull { id -> Said.norm(id).split(' ').containsAll(words) }?.let { return BrainChoice(service, it) }
        }
        return null
    }

    override suspend fun use(name: String): String? {
        if (Said.norm(name).removePrefix("the ") in AUTOMATIC) {
            pick(null, null)
            return "Okay, back on automatic: the free services, the strongest first." + off()
        }
        // A service by its name; else a model of a service that is ready; else whatever service the words point to.
        val choice = BrainProvider.exactly(name)?.let { BrainChoice(it) } ?: modelNamed(name) ?: BrainProvider.named(name) ?: return null
        val service = choice.provider
        if (!usable(service)) {
            return if (service.keyless) "${name(service)} needs the no-account switch on. It's under Brain, in the menu."
            else "${name(service)} has no key yet. Brain, in the menu, is where it goes."
        }
        pick(service, choice.model)
        return "Okay, larger jobs go to ${name(service)}${choice.model?.let { ", model $it," } ?: ""} now." + bills(service) + off()
    }

    override suspend fun which(): String {
        if (!on()) return "The cloud brain is switched off, so everything stays with the phone's own model."
        val picked = current()?.takeIf { usable(it.provider) }
        if (picked != null) return "Larger jobs go to ${name(picked.provider)}${picked.model?.let { ", model $it" } ?: ""}. $TALKING"
        val first = BrainProvider.order(Purpose.REASON).firstOrNull { usable(it) } ?: return NONE_READY
        return "It's on automatic: the free services, the strongest first. Right now that starts with ${name(first)}. $TALKING"
    }

    /** "Kilo", not "Kilo, no account": the name as it is said. */
    private fun name(provider: BrainProvider) = provider.label.substringBefore(',')

    private fun bills(provider: BrainProvider) = if (provider.paid) " That one bills your own account for each request." else ""

    private suspend fun off() = if (on()) "" else " The cloud brain itself is switched off, though."

    private companion object {
        const val NONE_READY = "No model service is set up yet. Brain, in the menu, is where the keys go."
        const val TALKING = "Talking stays with the phone's own model."
        val AUTOMATIC = setOf("automatic", "auto", "default", "free ones", "free one", "best one", "best free one")

        /** Words in a model's spoken name that say nothing about which one. */
        val FILLER = setOf("the", "a", "an", "one", "model", "free", "version")
    }
}
