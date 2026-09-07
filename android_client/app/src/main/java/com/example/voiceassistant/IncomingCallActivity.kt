package com.example.voiceassistant

import android.Manifest
import android.app.Activity
import android.content.pm.PackageManager
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.telephony.PhoneStateListener
import android.telephony.TelephonyManager
import android.telecom.TelecomManager
import android.util.Log
import android.view.WindowManager
import androidx.core.app.ActivityCompat
import java.util.Locale

private const val TAG = "IncomingCallActivity"

/**
 * Transparent Activity that:
 * 1. Announces the caller via TTS
 * 2. Listens for "answer" / "decline"
 * 3a. On "answer": waits for CALL_STATE_RINGING (via PhoneStateListener, 5s timeout),
 *     then calls TelecomManager.acceptRingingCall().
 * 3b. On "decline": calls TelecomManager.endCall().
 *
 * Runs AFTER respondToCall() — no timeout pressure from CallScreeningService.
 */
class IncomingCallActivity : Activity(), TextToSpeech.OnInitListener {

    private var tts: TextToSpeech? = null
    private var ttsReady = false
    private var recognizer: SpeechRecognizer? = null

    private lateinit var callerName: String
    private lateinit var callerNumber: String

    // For the RINGING-wait approach on accept
    private var phoneStateListener: PhoneStateListener? = null
    private val mainHandler = Handler(Looper.getMainLooper())
    private var ringTimeoutRunnable: Runnable? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Log.d(TAG, "onCreate")

        // Keep screen on and show over lock screen
        window.addFlags(
            WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON or
            WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED or
            WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON
        )

        callerName = intent.getStringExtra("caller_name") ?: "Unknown"
        callerNumber = intent.getStringExtra("caller_number") ?: ""
        Log.d(TAG, "Caller: $callerName ($callerNumber)")

        tts = TextToSpeech(this, this)
    }

    override fun onInit(status: Int) {
        ttsReady = (status == TextToSpeech.SUCCESS)
        Log.d(TAG, "TTS init: ttsReady=$ttsReady")
        if (ttsReady) {
            tts?.language = Locale.US
            announceAndListen()
        } else {
            Log.e(TAG, "TTS init failed — finishing activity")
            finish()
        }
    }

    private fun announceAndListen() {
        Log.d(TAG, "TTS: starting speak for $callerName")
        val utteranceId = "call_announce"
        tts?.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(id: String?) {
                Log.d(TAG, "TTS: onStart")
            }
            override fun onDone(id: String?) {
                Log.d(TAG, "TTS: onDone — starting speech recognizer")
                runOnUiThread { startListening() }
            }
            override fun onError(id: String?) {
                Log.e(TAG, "TTS: onError — starting speech recognizer anyway")
                runOnUiThread { startListening() }
            }
        })
        tts?.speak(
            "$callerName is calling. Say answer or decline.",
            TextToSpeech.QUEUE_FLUSH,
            null,
            utteranceId
        )
    }

    private fun startListening() {
        Log.d(TAG, "Recognizer: startListening")
        recognizer = SpeechRecognizer.createSpeechRecognizer(this)
        val intent = android.content.Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, Locale.US)
            putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS, 1500L)
            putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_POSSIBLY_COMPLETE_SILENCE_LENGTH_MILLIS, 1500L)
        }

        recognizer?.setRecognitionListener(object : RecognitionListener {
            override fun onResults(results: Bundle?) {
                val matches = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                val text = matches?.firstOrNull()?.lowercase(Locale.US) ?: ""
                Log.d(TAG, "Recognizer: result = \"$text\"")
                when {
                    text.contains("answer") || text.contains("accept") || text.contains("yes") -> {
                        Log.d(TAG, "Decision: ANSWER")
                        acceptCall()
                    }
                    text.contains("decline") || text.contains("reject") || text.contains("no") -> {
                        Log.d(TAG, "Decision: DECLINE")
                        declineCall()
                    }
                    else -> {
                        Log.d(TAG, "Decision: unclear — letting call ring, closing overlay")
                        finish()
                    }
                }
            }

            override fun onError(error: Int) {
                Log.e(TAG, "Recognizer: error code $error — closing overlay")
                finish()
            }
            override fun onReadyForSpeech(params: Bundle?) { Log.d(TAG, "Recognizer: ready for speech") }
            override fun onBeginningOfSpeech() { Log.d(TAG, "Recognizer: speech begun") }
            override fun onRmsChanged(rmsdB: Float) {}
            override fun onBufferReceived(buffer: ByteArray?) {}
            override fun onEndOfSpeech() { Log.d(TAG, "Recognizer: speech ended") }
            override fun onPartialResults(partialResults: Bundle?) {}
            override fun onEvent(eventType: Int, params: Bundle?) {}
        })
        recognizer?.startListening(intent)
    }

    /**
     * Accept path:
     * Register a PhoneStateListener watching for CALL_STATE_RINGING.
     * Once ringing is confirmed, call acceptRingingCall().
     * Timeout after 5s in case ringing state never fires (race condition).
     */
    private fun acceptCall() {
        if (ActivityCompat.checkSelfPermission(this, Manifest.permission.ANSWER_PHONE_CALLS)
            != PackageManager.PERMISSION_GRANTED) {
            Log.e(TAG, "ANSWER_PHONE_CALLS permission not granted — cannot auto-answer")
            cleanup()
            return
        }

        val telephonyManager = getSystemService(TELEPHONY_SERVICE) as TelephonyManager
        val telecomManager   = getSystemService(TELECOM_SERVICE)   as TelecomManager

        val listener = object : PhoneStateListener() {
            @Suppress("DEPRECATION")
            override fun onCallStateChanged(state: Int, phoneNumber: String?) {
                if (state == TelephonyManager.CALL_STATE_RINGING) {
                    Log.d(TAG, "PhoneStateListener: CALL_STATE_RINGING detected — calling acceptRingingCall()")
                    cancelRingTimeout()
                    unregisterListener()
                    try {
                        @Suppress("DEPRECATION")
                        telecomManager.acceptRingingCall()
                        Log.d(TAG, "acceptRingingCall() called successfully")
                    } catch (e: Exception) {
                        Log.e(TAG, "acceptRingingCall() threw", e)
                    }
                    cleanup()
                }
            }
        }
        phoneStateListener = listener

        Log.d(TAG, "Registering PhoneStateListener for RINGING state (5s timeout)")
        @Suppress("DEPRECATION")
        telephonyManager.listen(listener, PhoneStateListener.LISTEN_CALL_STATE)

        // 5-second safety timeout — if RINGING never fires, give up and close overlay
        val timeout = Runnable {
            Log.w(TAG, "Ring-wait timeout (5s) — RINGING state never observed, closing overlay")
            unregisterListener()
            // Don't call acceptRingingCall() — the call was already allowed to ring,
            // user can answer it manually
            cleanup()
        }
        ringTimeoutRunnable = timeout
        mainHandler.postDelayed(timeout, 5000L)
    }

    private fun declineCall() {
        val telecomManager = getSystemService(TELECOM_SERVICE) as TelecomManager
        if (ActivityCompat.checkSelfPermission(this, Manifest.permission.ANSWER_PHONE_CALLS)
            == PackageManager.PERMISSION_GRANTED) {
            try {
                @Suppress("DEPRECATION")
                telecomManager.endCall()
                Log.d(TAG, "endCall() called")
            } catch (e: Exception) {
                Log.e(TAG, "endCall() threw", e)
            }
        } else {
            Log.e(TAG, "ANSWER_PHONE_CALLS not granted — cannot decline programmatically")
        }
        cleanup()
    }

    private fun unregisterListener() {
        phoneStateListener?.let {
            try {
                val tm = getSystemService(TELEPHONY_SERVICE) as TelephonyManager
                @Suppress("DEPRECATION")
                tm.listen(it, PhoneStateListener.LISTEN_NONE)
                Log.d(TAG, "PhoneStateListener unregistered")
            } catch (e: Exception) {
                Log.e(TAG, "Failed to unregister PhoneStateListener", e)
            }
            phoneStateListener = null
        }
    }

    private fun cancelRingTimeout() {
        ringTimeoutRunnable?.let { mainHandler.removeCallbacks(it) }
        ringTimeoutRunnable = null
    }

    private fun cleanup() {
        Log.d(TAG, "cleanup()")
        cancelRingTimeout()
        unregisterListener()
        recognizer?.destroy()
        recognizer = null
        tts?.stop()
        tts?.shutdown()
        tts = null
        finish()
    }

    override fun onDestroy() {
        Log.d(TAG, "onDestroy")
        cancelRingTimeout()
        unregisterListener()
        recognizer?.destroy()
        tts?.stop()
        tts?.shutdown()
        super.onDestroy()
    }
}
