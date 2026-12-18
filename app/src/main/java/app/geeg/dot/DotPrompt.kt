package app.geeg.dot

import app.geeg.call.CALL_RULES

/**
 * What the model on the phone is told while the conductor is on, added after Geeg's persona and
 * the call rules. Two versions, because what is true differs:
 *
 * - On its own (how Geegee starts): the phone does everything. The model is told there is no laptop
 *   and must never promise one; the persona's line about handing big builds to the laptop is taken out.
 * - With the laptop linked ("Laptop hand-off" on): the model is the voice in front. The app hands
 *   real work to the laptop and brings the result back (code does that, see [Conductor]); the model
 *   is only told it happens, so it never claims the work or invents a result.
 *
 * Short on purpose: the phone reads its prompt at about 13 tokens a second, once per start.
 * Changing these texts changes how Geegee sounds; what gets handed off is decided in code.
 */
object DotPrompt {
    private const val WHO = "In this app your name is Geegee, cfg's own agent, and this is one ongoing conversation. "
    private const val STANDING = "Take what cfg tells you about himself and how he likes things done as standing instructions."

    const val WITH_LAPTOP = WHO +
        "A laptop at home does the long work. The app hands research, writing, plans and code to it when cfg asks, " +
        "and tells cfg when the result is back. You never start, check or finish a job yourself: " +
        "never say you did, and never make up a result or a progress report. " +
        "If cfg wants something big and it was not handed off, offer it: \"Want me to put the laptop on that?\" " +
        STANDING

    const val ALONE = WHO +
        "You work on this phone alone: there is no laptop to hand anything to, so never say you will. " +
        "For research, plans, drafts or code, do it yourself right here as well as you can, the answer first, " +
        "and say plainly what you could not check. " +
        STANDING

    /**
     * Added under a job the phone does itself (no laptop): without it the phone's model answered
     * "research ..." with "I'll look into it" and never gave the answer (N30, Dec 18).
     */
    const val DO_NOW = "(Do this yourself right now and give the result itself in this reply. " +
        "Do not say you will look into it, get started or come back later.)"

    /** The rules for a voice call with the conductor on. */
    fun call(laptop: Boolean): String = CALL_RULES + "\n" + if (laptop) WITH_LAPTOP else ALONE

    /** The line of Geeg's persona (app.geeg.mind.Persona) that promises a laptop. */
    const val PERSONA_LAPTOP_LINE = "A whole app or other big build is a laptop job: say you'll hand it to the laptop, don't start it here."

    /** [system] as the model gets it when there is no laptop: without the persona's promise of one. */
    fun alone(system: String): String = system.replace(PERSONA_LAPTOP_LINE + "\n", "").replace("\n" + PERSONA_LAPTOP_LINE, "")

    /** Said once, as Geegee's first line, the first time the app opens. */
    fun hello(laptop: Boolean): String =
        if (laptop) {
            "Hi, I'm Geegee. Talk to me or type. I answer here, hand the bigger jobs to your laptop, and tell you when they're back. " +
                "What can I take off your plate?"
        } else {
            "Hi, I'm Geegee. Talk to me or type, and I'll answer right here on the phone. What can I take off your plate?"
        }

    /**
     * Goes with every job handed to the laptop, as its system message. It says how to do the job and
     * nothing about cfg: a job may be passed on to a worker phone, where nothing personal may go, and
     * the laptop adds its own persona (with lines about cfg) only when a request brings no system message.
     */
    const val TASK_BRIEF =
        "You are doing one job for the owner of this assistant. Do the job itself and give the result first, " +
            "then the detail that supports it. Be specific and practical. Use short headings or bullets only where they help. " +
            "If something cannot be known or checked from here, say so plainly instead of guessing. " +
            "Do not ask questions back; if you had to assume something, say what in one line at the end."
}
