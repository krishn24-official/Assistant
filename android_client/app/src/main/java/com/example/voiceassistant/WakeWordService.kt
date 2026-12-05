package com.example.voiceassistant

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.media.AudioDeviceInfo
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.AutomaticGainControl
import android.media.audiofx.NoiseSuppressor
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.telecom.TelecomManager
import android.util.Log
import androidx.core.app.ActivityCompat
import androidx.core.app.NotificationCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import java.util.Locale
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

class WakeWordService : Service(), TextToSpeech.OnInitListener {

    companion object {
        var instance: WakeWordService? = null

        /** Callers check this before starting the service: it records audio. */
        fun hasMicPermission(context: Context): Boolean =
            ActivityCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) ==
                PackageManager.PERMISSION_GRANTED
    }

    private var tts: TextToSpeech? = null
    private var ttsReady = false
    private var detector: WakeWordDetector? = null
    private var audioRecord: AudioRecord? = null
    
    private val serviceScope = CoroutineScope(Dispatchers.IO + Job())
    private var isRecording = false
    private var isProcessingCommand = false
    private var isBluetoothConnected = false
    private var preferredAudioDevice: AudioDeviceInfo? = null
    private var agc: AutomaticGainControl? = null
    private var ns: NoiseSuppressor? = null
    private var lastNotificationText: String? = null

    override fun onCreate() {
        super.onCreate()
        instance = this
        tts = TextToSpeech(this, this)
        createNotificationChannel()
        startForeground(1, buildNotification("Initializing Wake Word..."))
        
        serviceScope.launch {
            try {
                detector = WakeWordDetector(this@WakeWordService)
                startWakeWordLoop()
            } catch (e: Exception) {
                Log.e("WakeWordService", "Init error", e)
                stopSelf()
            }
        }
    }

    override fun onInit(status: Int) {
        ttsReady = (status == TextToSpeech.SUCCESS)
        if (ttsReady) {
            tts?.language = Locale.US
        }
    }

    private fun setupAudioRouting(): AudioDeviceInfo? {
        val audioManager = getSystemService(AudioManager::class.java)

        // Log all connected input devices for troubleshooting
        val inputDevices = audioManager.getDevices(AudioManager.GET_DEVICES_INPUTS)
        Log.d("WakeWordService", "=== Scanning Input Audio Devices (${inputDevices.size}) ===")
        inputDevices.forEach { dev ->
            Log.d("WakeWordService", "  Input Device: '${dev.productName}', type=${dev.type}, id=${dev.id}")
        }

        // 1. Android 12+ (API 31+) modern communication device routing
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            val commDevices = audioManager.availableCommunicationDevices
            Log.d("WakeWordService", "=== Available Communication Devices (${commDevices.size}) ===")
            commDevices.forEach { dev ->
                Log.d("WakeWordService", "  Comm Device: '${dev.productName}', type=${dev.type}, id=${dev.id}")
            }

            val targetComm = commDevices.firstOrNull {
                it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO ||
                it.type == AudioDeviceInfo.TYPE_BLE_HEADSET ||
                it.type == AudioDeviceInfo.TYPE_WIRED_HEADSET ||
                it.type == AudioDeviceInfo.TYPE_USB_HEADSET
            }

            if (targetComm != null) {
                audioManager.mode = AudioManager.MODE_IN_COMMUNICATION
                val success = audioManager.setCommunicationDevice(targetComm)
                isBluetoothConnected = (targetComm.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO || targetComm.type == AudioDeviceInfo.TYPE_BLE_HEADSET)
                Log.d("WakeWordService", "Android 12+ routed communication device to '${targetComm.productName}' (type=${targetComm.type}, success=$success)")
                return targetComm
            }
        }

        // 2. Legacy / fallback headset detection
        val btDevice = inputDevices.firstOrNull {
            it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO ||
            (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S && it.type == AudioDeviceInfo.TYPE_BLE_HEADSET)
        }
        val wiredDevice = inputDevices.firstOrNull {
            it.type == AudioDeviceInfo.TYPE_WIRED_HEADSET || it.type == AudioDeviceInfo.TYPE_USB_HEADSET
        }

        if (btDevice != null) {
            val latch = CountDownLatch(1)
            var isScoConnected = false

            val scoReceiver = object : BroadcastReceiver() {
                override fun onReceive(context: Context?, intent: Intent?) {
                    val state = intent?.getIntExtra(AudioManager.EXTRA_SCO_AUDIO_STATE, -1)
                    if (state == AudioManager.SCO_AUDIO_STATE_CONNECTED) {
                        isScoConnected = true
                        latch.countDown()
                    }
                }
            }

            val filter = IntentFilter(AudioManager.ACTION_SCO_AUDIO_STATE_UPDATED)
            registerReceiver(scoReceiver, filter)

            try {
                audioManager.mode = AudioManager.MODE_IN_COMMUNICATION
                audioManager.startBluetoothSco()
                audioManager.isBluetoothScoOn = true
                val connectedInTime = latch.await(3, TimeUnit.SECONDS)

                if (connectedInTime && isScoConnected) {
                    isBluetoothConnected = true
                    Log.d("WakeWordService", "Legacy Bluetooth SCO connected, using '${btDevice.productName}'")
                    return btDevice
                } else {
                    Log.w("WakeWordService", "Legacy Bluetooth SCO timed out, falling back to built-in mic")
                }
            } catch (e: Exception) {
                Log.e("WakeWordService", "Error during legacy Bluetooth SCO connection", e)
            } finally {
                try {
                    unregisterReceiver(scoReceiver)
                } catch (e: Exception) {
                    Log.e("WakeWordService", "Error unregistering SCO receiver", e)
                }
            }
        } else if (wiredDevice != null) {
            Log.d("WakeWordService", "Wired headset selected: '${wiredDevice.productName}'")
            return wiredDevice
        }

        Log.d("WakeWordService", "No external headset mic found. Using phone built-in mic.")
        return null
    }

    private fun startWakeWordLoop() {
        // Checked inline (not via hasMicPermission) so Android lint can see the check.
        if (ActivityCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) !=
            PackageManager.PERMISSION_GRANTED) {
            // Without RECORD_AUDIO, AudioRecord throws (and Android 14 refuses a microphone
            // foreground service). Stop instead of crashing; incoming calls just ring normally.
            Log.w("WakeWordService", "Microphone permission not granted - stopping")
            stopSelf()
            return
        }
        preferredAudioDevice = setupAudioRouting()

        val sampleRate = 16000
        val channelConfig = AudioFormat.CHANNEL_IN_MONO
        val audioFormat = AudioFormat.ENCODING_PCM_16BIT
        val minBufferSize = AudioRecord.getMinBufferSize(sampleRate, channelConfig, audioFormat)

        val record = AudioRecord(
            MediaRecorder.AudioSource.VOICE_RECOGNITION,
            sampleRate,
            channelConfig,
            audioFormat,
            maxOf(minBufferSize, 1280 * 2)
        )
        audioRecord = record

        if (preferredAudioDevice != null) {
            val setSuccess = record.setPreferredDevice(preferredAudioDevice)
            Log.d("WakeWordService", "AudioRecord setPreferredDevice: '${preferredAudioDevice?.productName}' (success=$setSuccess)")
        }

        // Enable hardware AGC (Automatic Gain Control) & Noise Suppression
        try {
            if (AutomaticGainControl.isAvailable()) {
                agc = AutomaticGainControl.create(record.audioSessionId)
                agc?.enabled = true
                Log.d("WakeWordService", "Hardware Automatic Gain Control (AGC) enabled")
            }
            if (NoiseSuppressor.isAvailable()) {
                ns = NoiseSuppressor.create(record.audioSessionId)
                ns?.enabled = true
                Log.d("WakeWordService", "Hardware Noise Suppressor enabled")
            }
        } catch (e: Exception) {
            Log.e("WakeWordService", "Error configuring hardware audio effects", e)
        }

        audioRecord?.startRecording()
        isRecording = true
        
        updateNotification("Listening for 'Hey Jarvis'...")

        val buffer = ShortArray(1280)
        
        while (isRecording) {
            if (isProcessingCommand) {
                Thread.sleep(100)
                continue
            }
            
            var read = 0
            while (read < 1280 && isRecording && !isProcessingCommand) {
                val result = audioRecord?.read(buffer, read, 1280 - read) ?: -1
                if (result < 0) break
                read += result
            }
            
            if (read == 1280) {
                // Apply software digital gain boost for increased pickup range & sensitivity
                val gain = if (preferredAudioDevice != null) 2.2f else 1.4f
                for (i in 0 until 1280) {
                    val boosted = (buffer[i] * gain).toInt()
                    buffer[i] = boosted.coerceIn(Short.MIN_VALUE.toInt(), Short.MAX_VALUE.toInt()).toShort()
                }

                val score = detector?.processChunk(buffer)
                val threshold = if (preferredAudioDevice != null) 0.38f else 0.45f
                if (score != null && score > threshold) {
                    Log.d("WakeWordService", "Wake word detected! Score: $score (threshold: $threshold)")
                    handleWakeWord()
                }
            }
        }
    }

    private fun handleWakeWord() {
        isProcessingCommand = true
        audioRecord?.stop() // Pause recording so we don't buffer old audio
        detector?.reset() // Clear embedding buffers to avoid immediate re-trigger
        updateNotification("Listening for command...")
        
        if (ttsReady) {
            tts?.speak("Yes?", TextToSpeech.QUEUE_FLUSH, null, null)
        }
        
        CoroutineScope(Dispatchers.Main).launch {
            val recognizer = SpeechRecognizer.createSpeechRecognizer(this@WakeWordService)
            val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
                putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                putExtra(RecognizerIntent.EXTRA_LANGUAGE, Locale.US)
            }
            
            recognizer.setRecognitionListener(object : RecognitionListener {
                override fun onResults(results: Bundle?) {
                    val matches = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                    val transcript = matches?.firstOrNull() ?: ""
                    Log.d("WakeWordService", "Heard a command (${transcript.length} chars)")
                    
                    if (transcript.isNotEmpty()) {
                        processCommand(transcript)
                    } else {
                        resumeWakeWord()
                    }
                    recognizer.destroy()
                }

                override fun onError(error: Int) {
                    Log.e("WakeWordService", "Speech recognition error: $error")
                    resumeWakeWord()
                    recognizer.destroy()
                }

                override fun onReadyForSpeech(params: Bundle?) {
                    Log.d("WakeWordService", "SpeechRecognizer ready for speech")
                }
                override fun onBeginningOfSpeech() {
                    Log.d("WakeWordService", "SpeechRecognizer detected speech start")
                }
                override fun onRmsChanged(rmsdB: Float) {}
                override fun onBufferReceived(buffer: ByteArray?) {}
                override fun onEndOfSpeech() {
                    Log.d("WakeWordService", "SpeechRecognizer detected speech end")
                }
                override fun onPartialResults(partialResults: Bundle?) {}
                override fun onEvent(eventType: Int, params: Bundle?) {}
            })
            
            recognizer.startListening(intent)
        }
    }

    /**
     * Seamlessly handles incoming phone calls completely in the background without launching any activity!
     */
    fun handleIncomingCall(callerName: String) {
        Log.d("WakeWordService", "handleIncomingCall")
        isProcessingCommand = true
        audioRecord?.stop() // Release mic immediately
        detector?.reset()
        updateNotification("Incoming Call: $callerName")

        CoroutineScope(Dispatchers.Main).launch {
            // Ensure TTS is initialized
            var waitCount = 0
            while (!ttsReady && waitCount < 20) {
                delay(100)
                waitCount++
            }

            val utteranceId = "call_announce_${System.currentTimeMillis()}"
            tts?.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
                override fun onStart(id: String?) {}
                override fun onDone(id: String?) {
                    Handler(Looper.getMainLooper()).post {
                        listenForCallDecision()
                    }
                }
                override fun onError(id: String?) {
                    Handler(Looper.getMainLooper()).post {
                        listenForCallDecision()
                    }
                }
            })

            tts?.speak(
                "$callerName is calling. Say answer or decline.",
                TextToSpeech.QUEUE_FLUSH,
                null,
                utteranceId
            )
        }
    }

    private fun listenForCallDecision() {
        Log.d("WakeWordService", "listenForCallDecision starting...")
        val recognizer = SpeechRecognizer.createSpeechRecognizer(this@WakeWordService)
        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, Locale.US)
            putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS, 2000L)
            putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_POSSIBLY_COMPLETE_SILENCE_LENGTH_MILLIS, 2000L)
        }

        recognizer.setRecognitionListener(object : RecognitionListener {
            override fun onResults(results: Bundle?) {
                val matches = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                val text = matches?.firstOrNull()?.lowercase(Locale.US) ?: ""
                Log.d("WakeWordService", "Call decision reply received (${text.length} chars)")

                when (VoiceDecisions.classifyCallDecision(text)) {
                    VoiceDecisions.CallDecision.ANSWER -> {
                        Log.d("WakeWordService", "Action: Answering call...")
                        val telecomManager = getSystemService(Context.TELECOM_SERVICE) as TelecomManager
                        if (ActivityCompat.checkSelfPermission(this@WakeWordService, Manifest.permission.ANSWER_PHONE_CALLS) == PackageManager.PERMISSION_GRANTED) {
                            try {
                                @Suppress("DEPRECATION")
                                telecomManager.acceptRingingCall()
                                Log.d("WakeWordService", "acceptRingingCall() invoked successfully")
                            } catch (e: Exception) {
                                Log.e("WakeWordService", "acceptRingingCall failed", e)
                            }
                        }
                    }
                    VoiceDecisions.CallDecision.DECLINE -> {
                        Log.d("WakeWordService", "Action: Declining call...")
                        val telecomManager = getSystemService(Context.TELECOM_SERVICE) as TelecomManager
                        if (ActivityCompat.checkSelfPermission(this@WakeWordService, Manifest.permission.ANSWER_PHONE_CALLS) == PackageManager.PERMISSION_GRANTED) {
                            try {
                                @Suppress("DEPRECATION")
                                telecomManager.endCall()
                                Log.d("WakeWordService", "endCall() invoked successfully")
                            } catch (e: Exception) {
                                Log.e("WakeWordService", "endCall failed", e)
                            }
                        }
                    }
                    VoiceDecisions.CallDecision.UNCLEAR -> {
                        Log.d("WakeWordService", "Call decision unclear - letting call ring normally")
                    }
                }
                recognizer.destroy()
                resumeWakeWord()
            }

            override fun onError(error: Int) {
                Log.e("WakeWordService", "Call speech recognition error code: $error")
                recognizer.destroy()
                resumeWakeWord()
            }

            override fun onReadyForSpeech(params: Bundle?) {
                Log.d("WakeWordService", "Call recognition ready for speech")
            }
            override fun onBeginningOfSpeech() {
                Log.d("WakeWordService", "Call recognition user speaking")
            }
            override fun onRmsChanged(rmsdB: Float) {}
            override fun onBufferReceived(buffer: ByteArray?) {}
            override fun onEndOfSpeech() {}
            override fun onPartialResults(partialResults: Bundle?) {}
            override fun onEvent(eventType: Int, params: Bundle?) {}
        })

        recognizer.startListening(intent)
    }
    
    private fun processCommand(transcript: String) {
        updateNotification("Processing: $transcript")
        serviceScope.launch {
            try {
                val intentObj = BrainClient().getIntent(transcript)
                val action = intentObj.getString("action")
                val params = intentObj.getJSONObject("params")
                
                AndroidExecutor.dispatch(action, params, this@WakeWordService) { textToSpeak ->
                    if (ttsReady && textToSpeak.isNotEmpty()) {
                        // Wait for TTS to finish speaking before re-enabling the microphone
                        // so the detector doesn't hear Jarvis's own voice as a new command
                        val utteranceId = "response_${System.currentTimeMillis()}"
                        tts?.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
                            override fun onStart(id: String?) {}
                            override fun onDone(id: String?) {
                                // Extra 800ms buffer after TTS finishes before mic reopens
                                Handler(Looper.getMainLooper()).postDelayed({
                                    resumeWakeWord()
                                }, 800)
                            }
                            override fun onError(id: String?) { resumeWakeWord() }
                        })
                        tts?.speak(textToSpeak, TextToSpeech.QUEUE_FLUSH, null, utteranceId)
                    } else {
                        resumeWakeWord()
                    }
                }
            } catch (e: Exception) {
                Log.e("WakeWordService", "Groq request failed", e)
                resumeWakeWord()
            }
        }
    }
    
    private fun resumeWakeWord() {
        updateNotification("Listening for 'Hey Jarvis'...")
        isProcessingCommand = false
        detector?.reset() // Clear out any old audio frames

        if (preferredAudioDevice != null) {
            audioRecord?.setPreferredDevice(preferredAudioDevice)
        }
        audioRecord?.startRecording() // Resume microphone
    }

    private fun buildNotification(text: String): Notification {
        return NotificationCompat.Builder(this, "WakeWordChannel")
            .setContentTitle("Voice Assistant")
            .setContentText(text)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .build()
    }

    private fun updateNotification(text: String) {
        if (text == lastNotificationText) return
        lastNotificationText = text
        val notificationManager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        notificationManager.notify(1, buildNotification(text))
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                "WakeWordChannel",
                "Wake Word Service",
                NotificationManager.IMPORTANCE_LOW
            )
            val manager = getSystemService(NotificationManager::class.java)
            manager.createNotificationChannel(channel)
        }
    }

    override fun onDestroy() {
        super.onDestroy()
        instance = null
        try {
            agc?.release()
            ns?.release()
            val audioManager = getSystemService(AudioManager::class.java)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                audioManager.clearCommunicationDevice()
            }
            audioManager.mode = AudioManager.MODE_NORMAL
            if (audioManager.isBluetoothScoOn) {
                audioManager.stopBluetoothSco()
                audioManager.isBluetoothScoOn = false
            }
            Log.d("WakeWordService", "Cleaned up audio routing and reset mode")
        } catch (e: Exception) {
            Log.e("WakeWordService", "Error in audio cleanup", e)
        }
        isRecording = false
        audioRecord?.stop()
        audioRecord?.release()
        detector?.close()
        tts?.shutdown()
    }

    override fun onBind(intent: Intent?): IBinder? = null
}
