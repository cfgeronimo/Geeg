package app.geeg.providers

import java.time.Duration
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Test

class ChatGptClientTest : ChatClientContractTest() {

    override val providerName = "ChatGPT"
    override val model = "gpt-6.2-sol"
    override val expectedPath = "/v1/responses"
    override val authHeaderName = "Authorization"
    override val authHeaderValue get() = "Bearer ${key.value}"
    override val maxTokensField = "max_output_tokens"

    override fun newClient(serverUrl: String, readTimeout: Duration) = ChatGptClient("$serverUrl/v1", readTimeout)

    override val successBody = response(
        """
        {"type": "reasoning", "id": "rs_0a1b", "summary": []},
        {
          "type": "message",
          "id": "msg_0a1b",
          "status": "completed",
          "role": "assistant",
          "content": [{"type": "output_text", "text": "Hello there.", "annotations": []}]
        }
        """,
    )

    override val refusalBody = response(
        """
        {
          "type": "message",
          "id": "msg_0a1c",
          "status": "completed",
          "role": "assistant",
          "content": [{"type": "refusal", "refusal": "I can't help with that."}]
        }
        """,
    )

    override val emptyAnswerBody = response("""{"type": "reasoning", "id": "rs_0a1d", "summary": []}""")

    override fun errorBody(message: String) = """
        {"error": {"message": "$message", "type": "invalid_request_error", "param": null, "code": "invalid_api_key"}}
    """.trimIndent()

    @Test
    fun sendsTheSystemPromptAndTheConversationInOrderWithoutStoring() {
        server.enqueue(json(200, successBody))

        complete()

        val body = server.takeRequest().bodyJson()
        assertEquals("\"You are Geeg, a concise personal assistant.\"", body.getValue("instructions").toString())
        assertEquals("false", body.getValue("store").toString())
        val turns = body.getValue("input").jsonArray.map { it.jsonObject }
        assertEquals(listOf("\"user\"", "\"assistant\"", "\"user\""), turns.map { it.getValue("role").toString() })
        assertEquals("\"Say hello again\"", turns.last().getValue("content").toString())
    }

    private fun response(outputItems: String) = """
        {
          "id": "resp_0a1b2c3d",
          "object": "response",
          "created_at": 1797000000,
          "status": "completed",
          "error": null,
          "incomplete_details": null,
          "instructions": "You are Geeg, a concise personal assistant.",
          "max_output_tokens": 4096,
          "model": "gpt-6.2-sol",
          "output": [$outputItems],
          "parallel_tool_calls": true,
          "store": false,
          "temperature": 1.0,
          "tool_choice": "auto",
          "tools": [],
          "top_p": 1.0,
          "metadata": {},
          "usage": {
            "input_tokens": 12,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 5,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 17
          }
        }
    """.trimIndent()
}
