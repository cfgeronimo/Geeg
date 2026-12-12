package app.geeg.providers

import java.time.Duration
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Test

class ClaudeClientTest : ChatClientContractTest() {

    override val providerName = "Claude"
    override val model = "claude-opus-5-5"
    override val expectedPath = "/v1/messages"
    override val authHeaderName = "Authorization"
    override val authHeaderValue get() = "Bearer ${key.value}"
    override val maxTokensField = "max_tokens"

    override fun newClient(serverUrl: String, readTimeout: Duration) = ClaudeClient(serverUrl, readTimeout)

    override val successBody = """
        {
          "id": "msg_01XFDUDYJgAACzvnptvVoYEL",
          "type": "message",
          "role": "assistant",
          "model": "claude-opus-5-5",
          "content": [
            {"type": "thinking", "thinking": "", "signature": "EqQBCgIYAhIM"},
            {"type": "text", "text": "Hello there."}
          ],
          "stop_reason": "end_turn",
          "stop_sequence": null,
          "usage": {
            "input_tokens": 12,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "output_tokens": 5,
            "service_tier": "standard"
          }
        }
    """.trimIndent()

    override val refusalBody = """
        {
          "id": "msg_01Refused",
          "type": "message",
          "role": "assistant",
          "model": "claude-opus-5-5",
          "content": [],
          "stop_reason": "refusal",
          "stop_sequence": null,
          "usage": {"input_tokens": 12, "output_tokens": 1}
        }
    """.trimIndent()

    override val emptyAnswerBody = """
        {
          "id": "msg_01Empty",
          "type": "message",
          "role": "assistant",
          "model": "claude-opus-5-5",
          "content": [],
          "stop_reason": "end_turn",
          "stop_sequence": null,
          "usage": {"input_tokens": 12, "output_tokens": 0}
        }
    """.trimIndent()

    override fun errorBody(message: String) = """
        {
          "type": "error",
          "error": {"type": "invalid_request_error", "message": "$message"},
          "request_id": "req_011CSHoEeqs5C35K2UUqR7Fy"
        }
    """.trimIndent()

    @Test
    fun sendsTheSystemPromptAndTheConversationInOrder() {
        server.enqueue(json(200, successBody))

        complete()

        val request = server.takeRequest()
        assertNotNull(request.getHeader("anthropic-version"))
        val body = request.bodyJson()
        assertEquals("\"You are Geeg, a concise personal assistant.\"", body.getValue("system").toString())
        val turns = body.getValue("messages").jsonArray.map { it.jsonObject }
        assertEquals(listOf("\"user\"", "\"assistant\"", "\"user\""), turns.map { it.getValue("role").toString() })
        assertEquals("\"Say hello again\"", turns.last().getValue("content").toString())
    }

    @Test
    fun doesNotSendSamplingThinkingToolOrBetaSettings() {
        server.enqueue(json(200, successBody))

        complete()

        val request = server.takeRequest()
        assertEquals(null, request.getHeader("anthropic-beta"))
        val fields = request.bodyJson().keys
        for (unwanted in listOf("temperature", "top_p", "top_k", "thinking", "tool_choice", "tools")) {
            assertFalse("$unwanted was sent", unwanted in fields)
        }
    }
}
