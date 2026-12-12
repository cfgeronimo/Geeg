package app.geeg.providers

import java.time.Duration
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Test

class DeepSeekClientTest : ChatClientContractTest() {

    override val providerName = "DeepSeek"
    override val model = "deepseek-flash"
    override val expectedPath = "/chat/completions"
    override val authHeaderName = "Authorization"
    override val authHeaderValue get() = "Bearer ${key.value}"
    override val maxTokensField = "max_tokens"

    override fun newClient(serverUrl: String, readTimeout: Duration) = DeepSeekClient(serverUrl, readTimeout)

    override val successBody = completion(content = "Hello there.", finishReason = "stop")
    override val refusalBody = completion(content = "", finishReason = "content_filter")
    override val emptyAnswerBody = completion(content = "", finishReason = "stop")

    override fun errorBody(message: String) = """
        {"error": {"message": "$message", "type": "invalid_request_error", "param": null, "code": "invalid_request_error"}}
    """.trimIndent()

    @Test
    fun sendsTheSystemPromptAndTheConversationInOrder() {
        server.enqueue(json(200, successBody))

        complete()

        val turns = server.takeRequest().bodyJson().getValue("messages").jsonArray.map { it.jsonObject }
        assertEquals(
            listOf("\"system\"", "\"user\"", "\"assistant\"", "\"user\""),
            turns.map { it.getValue("role").toString() },
        )
        assertEquals("\"You are Geeg, a concise personal assistant.\"", turns.first().getValue("content").toString())
        assertEquals("\"Say hello again\"", turns.last().getValue("content").toString())
    }

    private fun completion(content: String, finishReason: String) = """
        {
          "id": "930c60df-bf64-41c9-a88e-3ec75f81e00e",
          "object": "chat.completion",
          "created": 1797000000,
          "model": "deepseek-flash",
          "system_fingerprint": "fp_ds_0001",
          "choices": [
            {
              "index": 0,
              "message": {"role": "assistant", "content": "$content"},
              "logprobs": null,
              "finish_reason": "$finishReason"
            }
          ],
          "usage": {
            "prompt_tokens": 12,
            "completion_tokens": 5,
            "total_tokens": 17,
            "prompt_cache_hit_tokens": 0,
            "prompt_cache_miss_tokens": 12
          }
        }
    """.trimIndent()
}
