package com.example.voiceassistant

import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.provider.ContactsContract
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject

object AndroidExecutor {

    fun openApp(context: Context, appName: String): String {
        val pm = context.packageManager
        val mainIntent = Intent(Intent.ACTION_MAIN, null).apply {
            addCategory(Intent.CATEGORY_LAUNCHER)
        }
        val resolveInfoList = pm.queryIntentActivities(mainIntent, 0)
        
        fun normalize(s: String): String {
            val normalized = java.text.Normalizer.normalize(s, java.text.Normalizer.Form.NFD)
            return normalized.replace("\\p{Mn}+".toRegex(), "").replace("[^a-zA-Z0-9]".toRegex(), "").lowercase()
        }
        
        val searchName = normalize(appName)
        
        for (resolveInfo in resolveInfoList) {
            val label = resolveInfo.loadLabel(pm).toString()
            val normLabel = normalize(label)
            if (normLabel.contains(searchName) || searchName.contains(normLabel)) {
                val intent = pm.getLaunchIntentForPackage(resolveInfo.activityInfo.packageName)
                if (intent != null) {
                    context.startActivity(intent.apply {
                        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    })
                    return "Opening $label."
                }
            }
        }
        return "Couldn't find $appName installed."
    }

    suspend fun playVideo(context: Context, query: String): String {
        val apiKey = BuildConfig.YOUTUBE_API_KEY
        if (apiKey.isEmpty() || apiKey == "YOUR_YOUTUBE_API_KEY_HERE") return "YouTube API key is missing."
        
        val url = "https://www.googleapis.com/youtube/v3/search?part=snippet&q=${android.net.Uri.encode(query)}&type=video&maxResults=1&key=$apiKey"
        val request = Request.Builder().url(url).build()
        val client = OkHttpClient()
        
        return try {
            client.newCall(request).execute().use { response ->
                if (!response.isSuccessful) return "Failed to search YouTube."
                
                val responseData = response.body?.string() ?: return "Empty response from YouTube."
                val json = JSONObject(responseData)
                val items = json.optJSONArray("items")
                if (items != null && items.length() > 0) {
                    val firstItem = items.getJSONObject(0)
                    val videoId = firstItem.getJSONObject("id").getString("videoId")
                    val title = firstItem.getJSONObject("snippet").getString("title")
                    
                    val intent = Intent(Intent.ACTION_VIEW, Uri.parse("https://www.youtube.com/watch?v=$videoId"))
                    intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    context.startActivity(intent)
                    "Playing $title."
                } else {
                    "No videos found for $query."
                }
            }
        } catch (e: Exception) {
            "Error searching YouTube: ${e.message}"
        }
    }

    /**
     * Never places a call by itself: opens the dialer pre-filled (ACTION_DIAL)
     * so the user sees who will be called and taps the call button.
     * Ambiguous names are not guessed - the user is asked to be specific.
     */
    fun makeCall(context: Context, contact: String): String {
        VoiceDecisions.spokenNumber(contact)?.let { number ->
            return openDialer(context, number, "Opening the dialer for $number. Tap call to confirm.")
        }

        val candidates = mutableListOf<VoiceDecisions.Contact>()
        try {
            context.contentResolver.query(
                ContactsContract.CommonDataKinds.Phone.CONTENT_URI,
                arrayOf(
                    ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME,
                    ContactsContract.CommonDataKinds.Phone.NUMBER
                ),
                "${ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME} LIKE ?",
                arrayOf("%$contact%"),
                null
            )?.use { cursor ->
                while (cursor.moveToNext()) {
                    val name = cursor.getString(0) ?: continue
                    val number = cursor.getString(1) ?: continue
                    candidates.add(VoiceDecisions.Contact(name, number))
                }
            }
        } catch (e: SecurityException) {
            return "I need permission to read your contacts first."
        }

        return when (val pick = VoiceDecisions.pickContact(contact, candidates)) {
            is VoiceDecisions.ContactPick.One ->
                openDialer(context, pick.contact.number,
                    "Opening the dialer for ${pick.contact.name}. Tap call to confirm.")
            is VoiceDecisions.ContactPick.Ambiguous ->
                "I found ${pick.names.joinToString(" and ")}. Please say the full name."
            VoiceDecisions.ContactPick.NotFound ->
                "Couldn't find a contact matching '$contact'."
        }
    }

    private fun openDialer(context: Context, number: String, spoken: String): String {
        val intent = Intent(Intent.ACTION_DIAL, Uri.parse("tel:${Uri.encode(number)}"))
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        return try {
            context.startActivity(intent)
            spoken
        } catch (e: Exception) {
            "Couldn't open the dialer."
        }
    }

    fun answerQuestion(question: String, callback: (String) -> Unit) {
        val client = BrainClient()
        CoroutineScope(Dispatchers.IO).launch {
            try {
                val answer = client.getAnswer(question)
                callback(answer)
            } catch (e: Exception) {
                callback("Sorry, I had trouble connecting to the brain.")
            }
        }
    }

    fun dispatch(action: String, params: JSONObject, context: Context, speak: (String) -> Unit) {
        when (action) {
            "open_app" -> {
                val appName = params.optString("app_name")
                val result = openApp(context, appName)
                speak(result)
            }
            "play_video" -> {
                val query = params.optString("query")
                CoroutineScope(Dispatchers.IO).launch {
                    val result = playVideo(context, query)
                    speak(result)
                }
            }
            "make_call" -> {
                val contact = params.optString("contact")
                val result = makeCall(context, contact)
                speak(result)
            }
            "send_message" -> {
                val contact = params.optString("contact")
                val message = params.optString("message")
                val appName = params.optString("app_name")
                
                // Copy to clipboard
                val clipboard = context.getSystemService(Context.CLIPBOARD_SERVICE) as android.content.ClipboardManager
                val clip = android.content.ClipData.newPlainText("draft", message)
                clipboard.setPrimaryClip(clip)
                
                val result = if (appName.lowercase().contains("whatsapp")) {
                    val intent = Intent(Intent.ACTION_SEND).apply {
                        type = "text/plain"
                        putExtra(Intent.EXTRA_TEXT, message)
                        setPackage("com.whatsapp")
                        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    }
                    try {
                        context.startActivity(intent)
                        "Drafted message to $contact and opened WhatsApp. Select the contact to send."
                    } catch (e: Exception) {
                        "WhatsApp is not installed."
                    }
                } else {
                    openApp(context, appName)
                    "Drafted message for $contact and copied to clipboard."
                }
                speak(result)
            }
            "answer_question" -> {
                val question = params.optString("question")
                answerQuestion(question) { answer ->
                    speak(answer)
                }
            }
            "no_action" -> {
                speak("Didn't catch a clear command.")
            }
            else -> {
                speak("I can't do that on Android yet.")
            }
        }
    }
}