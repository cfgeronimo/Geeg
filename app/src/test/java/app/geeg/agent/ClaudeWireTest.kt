package app.geeg.agent

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * cfg, Dec 18: "claude login so i can use my weekly usage through geeg as well" and "if i run
 * sonnet through geeg, will it show better results?". The subscription cannot be signed into from
 * another app, so Claude is asked with an API key, over Anthropic's Messages interface. These are
 * the request and answer shapes of API version 2026-10-21.
 */
class ClaudeWireTest {

    private val ask = listOf(
        BrainMessage("system", "You are a careful researcher."),
        BrainMessage("user", "Which budget phone has the most RAM?"),
    )

    @Test
    fun theRequestIsAMessagesRequestWithRoomToThink() {
        assertEquals(
            """{"model":"claude-sonnet-5-5","max_tokens":16000,"system":"You are a careful researcher.",""" +
                """"messages":[{"role":"user","content":"Which budget phone has the most RAM?"}],""" +
                """"output_config":{"effort":"medium"},"fallbacks":"default"}""",
            ClaudeWire.request("claude-sonnet-5-5", ask, Purpose.REASON),
        )
        // No temperature (this API version refuses one) and no fixed thinking budget (the current models refuse that).
        val body = ClaudeWire.request("claude-opus-5-5", ask, Purpose.CODE)
        assertFalse("temperature" in body)
        assertFalse("budget_tokens" in body)
        assertFalse("\"thinking\"" in body)
    }

    @Test
    fun aQuickStepAsksForLittleEffort() {
        assertTrue(""""output_config":{"effort":"low"}""" in ClaudeWire.request("claude-sonnet-5-5", ask, Purpose.QUICK))
        assertTrue(""""output_config":{"effort":"medium"}""" in ClaudeWire.request("claude-sonnet-5-5", ask, Purpose.READ))
    }

    @Test
    fun theKeyGoesInAnthropicsOwnHeader() {
        val headers = ClaudeWire.headers("sk-ant-test", "claude-sonnet-5-5")
        assertEquals("sk-ant-test", headers["x-api-key"])
        assertEquals("2026-10-21", headers["anthropic-version"])
        assertEquals("server-side-fallback-2026-07-01", headers["anthropic-beta"])
        assertFalse("Authorization" in headers)
        // For the list of models no model is named, and nothing beta is asked for.
        assertEquals(setOf("x-api-key", "anthropic-version"), ClaudeWire.headers("sk-ant-test").keys)
    }

    @Test
    fun haikuHasNoStandInSoNoneIsAskedFor() {
        val body = ClaudeWire.request("claude-haiku-5-5", ask, Purpose.QUICK)
        assertFalse("fallbacks" in body)
        assertTrue("output_config" in body)
        assertFalse("anthropic-beta" in ClaudeWire.headers("sk-ant-test", "claude-haiku-5-5"))
    }

    @Test
    fun plainLeavesOutWhatAnOlderModelRefuses() {
        val body = ClaudeWire.request("claude-sonnet-5-5", ask, Purpose.REASON, plain = true)
        assertFalse("output_config" in body)
        assertFalse("fallbacks" in body)
        assertFalse("anthropic-beta" in ClaudeWire.headers("sk-ant-test", "claude-sonnet-5-5", plain = true))
    }

    @Test
    fun theFirstTurnIsAlwaysTheUsersAndThereMayBeNoSystemText() {
        val body = ClaudeWire.request(
            "claude-haiku-5-5",
            listOf(BrainMessage("assistant", "Hello."), BrainMessage("user", "Hi"), BrainMessage("assistant", "Yes?"), BrainMessage("user", "Go on")),
            Purpose.QUICK,
        )
        assertTrue(body, """"messages":[{"role":"user","content":"Hi"},{"role":"assistant","content":"Yes?"},{"role":"user","content":"Go on"}]""" in body)
        assertFalse("\"system\"" in body)
    }

    @Test
    fun theAnswerIsItsTextBlocksWithoutTheThinking() {
        val read = ClaudeWire.read(
            """{"id":"msg_1","type":"message","role":"assistant","model":"claude-sonnet-5-5","stop_reason":"end_turn",
               "content":[{"type":"thinking","thinking":"","signature":"abc"},{"type":"text","text":"The Moto G "},{"type":"text","text":"has 8 GB."}],
               "usage":{"input_tokens":20,"output_tokens":9}}""",
        )
        assertEquals("The Moto G has 8 GB.", read.text)
        assertEquals("claude-sonnet-5-5", read.model)
        assertFalse(read.declined)
    }

    @Test
    fun aDeclinedRequestComesBackAsAnAnswerThatSaysSo() {
        val read = ClaudeWire.read("""{"model":"claude-sonnet-5-5","stop_reason":"refusal","stop_details":{"type":"refusal","category":"cyber"},"content":[]}""")
        assertTrue(read.declined)
        assertNull(read.text)
    }

    @Test
    fun aStandInThatAnsweredIsNamed() {
        // The model that was asked declined; the one Anthropic re-ran the request on wrote the answer.
        val read = ClaudeWire.read(
            """{"model":"claude-opus-4-8","stop_reason":"end_turn","content":[{"type":"fallback","from":{"model":"claude-sonnet-5-5"},"to":{"model":"claude-opus-4-8"}},{"type":"text","text":"Here it is."}]}""",
        )
        assertEquals("Here it is.", read.text)
        assertEquals("claude-opus-4-8", read.model)
        assertFalse(read.declined)
    }

    @Test
    fun somethingThatIsNotAnAnswerIsNoAnswer() {
        assertNull(ClaudeWire.read("not json").text)
        assertNull(ClaudeWire.read("""{"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}""").text)
        assertNull(ClaudeWire.read("""{"stop_reason":"max_tokens","content":[{"type":"thinking","thinking":""}]}""").text)
    }
}
