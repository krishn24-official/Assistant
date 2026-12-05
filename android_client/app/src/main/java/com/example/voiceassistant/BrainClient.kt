package com.example.voiceassistant

import android.util.Log
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/**
 * Makes LLM requests with a Groq → Mistral fallback cascade,
 * mirroring the provider_order logic in brain/config.py.
 */
class BrainClient {
    private val client = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(30, TimeUnit.SECONDS)
        .writeTimeout(15, TimeUnit.SECONDS)
        .build()

    private val jsonMediaType = "application/json; charset=utf-8".toMediaType()

    // --- Provider configs (mirrors brain/config.py) ---
    private data class Provider(
        val name: String,
        val url: String,
        val apiKey: String,
        val model: String
    ) {
        val isAvailable get() = apiKey.isNotEmpty()
    }

    private val groq = Provider(
        name = "Groq",
        url = "https://api.groq.com/openai/v1/chat/completions",
        apiKey = BuildConfig.GROQ_API_KEY,
        model = "openai/gpt-oss-120b"
    )

    private val mistral = Provider(
        name = "Mistral",
        url = "https://api.mistral.ai/v1/chat/completions",
        apiKey = BuildConfig.MISTRAL_API_KEY,
        model = "mistral-large-latest"
    )

    // Try Groq first, fall back to Mistral — same order as LLM_PROVIDER_ORDER in .env
    private val providerOrder = listOf(groq, mistral)

    // --- Tool definitions ---
    private val toolsJson = """
    [
        {
            "type": "function",
            "function": {
                "name": "open_app",
                "description": "Open a desktop or mobile application by name.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "app_name": {
                            "type": "string",
                            "description": "e.g. 'chrome', 'outlook', 'spotify', 'whatsapp'"
                        }
                    },
                    "required": ["app_name"]
                }
            }
        },
        {
            "type": "function",
            "function": {
                "name": "answer_question",
                "description": "Use this when the user is asking a factual question or wants a spoken answer, not a device action.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "question": {"type": "string"}
                    },
                    "required": ["question"]
                }
            }
        },
        {
            "type": "function",
            "function": {
                "name": "no_action",
                "description": "Use this when the input isn't a clear command - unclear audio, silence, or unrelated speech",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "reason": {"type": "string"}
                    },
                    "required": ["reason"]
                }
            }
        },
        {
            "type": "function",
            "function": {
                "name": "play_video",
                "description": "Play a video on YouTube",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"}
                    },
                    "required": ["query"]
                }
            }
        },
        {
            "type": "function",
            "function": {
                "name": "make_call",
                "description": "Place a phone call to a contact or number.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "contact": {"type": "string"}
                    },
                    "required": ["contact"]
                }
            }
        },
        {
            "type": "function",
            "function": {
                "name": "send_message",
                "description": "Draft a message to a contact on a specific app (e.g. WhatsApp, Messages)",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "contact": {"type": "string"},
                        "message": {"type": "string"},
                        "app_name": {"type": "string"}
                    },
                    "required": ["contact", "message", "app_name"]
                }
            }
        }
    ]
    """.trimIndent()

    // --- Public API ---

    suspend fun getIntent(text: String): JSONObject = withContext(Dispatchers.IO) {
        val systemPrompt = "You are a voice assistant intent parser. Given a spoken command, call exactly one of the available tools with the right arguments. Never respond with plain text - always use a tool call. The `make_call` tool is available for placing phone calls. Do not use `open_app` for phone call requests."

        val lastError = StringBuilder()
        for (provider in providerOrder.filter { it.isAvailable }) {
            try {
                val body = JSONObject().apply {
                    put("model", provider.model)
                    put("messages", JSONArray().apply {
                        put(JSONObject().apply { put("role", "system"); put("content", systemPrompt) })
                        put(JSONObject().apply { put("role", "user"); put("content", text) })
                    })
                    put("tools", JSONArray(toolsJson))
                    put("tool_choice", "required")
                }
                return@withContext callProvider(provider, body) { json ->
                    val fn = json.getJSONArray("choices")
                        .getJSONObject(0)
                        .getJSONObject("message")
                        .getJSONArray("tool_calls")
                        .getJSONObject(0)
                        .getJSONObject("function")
                    JSONObject().apply {
                        put("action", fn.getString("name"))
                        put("params", JSONObject(fn.getString("arguments")))
                    }
                }
            } catch (e: Exception) {
                Log.w("BrainClient", "${provider.name} failed for getIntent: ${e.javaClass.simpleName}")
                lastError.append("${provider.name}: ${e.message}\n")
            }
        }
        throw Exception("All providers failed:\n$lastError")
    }

    suspend fun getAnswer(question: String): String = withContext(Dispatchers.IO) {
        val systemPrompt = "You are a helpful voice assistant. Answer in at most 2 short spoken sentences, under 40 words. No markdown."

        val lastError = StringBuilder()
        for (provider in providerOrder.filter { it.isAvailable }) {
            try {
                val body = JSONObject().apply {
                    put("model", provider.model)
                    put("messages", JSONArray().apply {
                        put(JSONObject().apply { put("role", "system"); put("content", systemPrompt) })
                        put(JSONObject().apply { put("role", "user"); put("content", question) })
                    })
                }
                return@withContext callProvider(provider, body) { json ->
                    json.getJSONArray("choices")
                        .getJSONObject(0)
                        .getJSONObject("message")
                        .getString("content")
                }
            } catch (e: Exception) {
                Log.w("BrainClient", "${provider.name} failed for getAnswer: ${e.javaClass.simpleName}")
                lastError.append("${provider.name}: ${e.message}\n")
            }
        }
        throw Exception("All providers failed:\n$lastError")
    }

    // --- Internal ---

    private fun <T> callProvider(provider: Provider, body: JSONObject, parse: (JSONObject) -> T): T {
        val request = Request.Builder()
            .url(provider.url)
            .post(body.toString().toRequestBody(jsonMediaType))
            .addHeader("Authorization", "Bearer ${provider.apiKey}")
            .build()

        client.newCall(request).execute().use { response ->
            if (!response.isSuccessful) {
                val errorBody = response.body?.string() ?: "no body"
                throw Exception("${provider.name} API error ${response.code}: $errorBody")
            }
            val responseData = response.body?.string() ?: throw Exception("Empty response body")
            Log.d("BrainClient", "provider_used=${provider.name} model=${provider.model}")
            return parse(JSONObject(responseData))
        }
    }
}
