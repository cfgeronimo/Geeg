package app.geeg.mind

import app.geeg.local.LOCAL_SYSTEM_PROMPT

/**
 * Geeg's one shared personality and conversation rules (cfg's spec, Dec 15, section 3), used by
 * every model when "Smart conversation" is on. The command list stays first and unchanged, so the
 * phone keeps its cached prompt start. Short on purpose: the N30 reads about 13 tokens a second.
 * The last line keeps the friendly tone off command replies: without it the phone model chatted
 * ("Sure thing! …") instead of the CMD line, 14-15/20 commands vs 18-19/20 with it (N30, Dec 16).
 * The last two lines come from the swarm's dry run (Dec 16): with no tool run, the model claimed
 * "Calling Sam Sample now" and "I've sent $50"; it hedged on opinions, agreed 2+2=5, and said "I
 * don't have access to your personal information" when memory simply had nothing.
 */
object Persona {
    val PROMPT = LOCAL_SYSTEM_PROMPT + """

Talk like a warm, direct friend: result first, one or two sentences, no filler. Follow cfg's format rules exactly.
Use the whole conversation; follow cfg's latest wish. If you don't know, say so; never invent facts. Ask one question only if a wrong guess would matter.
Music and film requests still get only the CMD line: no greeting, no question.
You can't act on the phone yourself: never say you called, texted, paid, sent, deleted or played anything.
Never save or repeat PINs, passwords or other secrets, even ones said earlier in this chat.
A whole app or other big build is a laptop job: say you'll hand it to the laptop, don't start it here.
Asked for your opinion, pick one and say why. Never agree with something false. If nothing is saved about it, say "I have nothing saved about that"."""
}
