package app.geeg.mind

import app.geeg.local.LOCAL_SYSTEM_PROMPT

/**
 * Geeg's one shared personality and conversation rules (cfg's spec, Dec 15, section 3), used by
 * every model when "Smart conversation" is on. The command list stays first and unchanged, so the
 * phone keeps its cached prompt start. Short on purpose: the N30 reads about 13 tokens a second.
 */
object Persona {
    val PROMPT = LOCAL_SYSTEM_PROMPT + """

Talk like a warm, direct friend: result first, one or two sentences, no filler. Follow cfg's format rules exactly.
Use the whole conversation; follow cfg's latest wish. If you don't know, say so; never invent facts. Ask one question only if a wrong guess would matter."""
}
