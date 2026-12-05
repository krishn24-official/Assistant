package com.example.voiceassistant

import android.app.role.RoleManager
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.provider.Settings
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import android.util.Log
import androidx.activity.ComponentActivity
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import java.util.Locale

class MainActivity : ComponentActivity(), TextToSpeech.OnInitListener {

    private var tts: TextToSpeech? = null
    private var ttsReady = false
    private lateinit var statusText: TextView

    private val roleRequestLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        if (result.resultCode == RESULT_OK) {
            println("Call screening role granted")
        } else {
            println("Call screening role NOT granted - call handling won't work")
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        
        tts = TextToSpeech(this, this)
        
        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = android.view.Gravity.CENTER
            setPadding(64, 64, 64, 64)
        }
        
        statusText = TextView(this).apply {
            text = "Voice Assistant\n\nCall screening service is active."
            textSize = 18f
            gravity = android.view.Gravity.CENTER
            setPadding(0, 0, 0, 64)
        }
        
        val askButton = Button(this).apply {
            text = "Ask"
            textSize = 24f
            setOnClickListener {
                startListening()
            }
        }
        
        val serviceButton = Button(this).apply {
            text = "Start Background Assistant"
            textSize = 18f
            setOnClickListener {
                if (!WakeWordService.hasMicPermission(this@MainActivity)) {
                    statusText.text = "Allow microphone access first, then try again."
                    requestRuntimePermissions()
                    return@setOnClickListener
                }
                val intent = Intent(this@MainActivity, WakeWordService::class.java)
                startForegroundService(intent)
                statusText.text = "Background service started"
            }
        }
        
        val stopServiceButton = Button(this).apply {
            text = "Disable Background Assistant"
            textSize = 18f
            setOnClickListener {
                val intent = Intent(this@MainActivity, WakeWordService::class.java)
                stopService(intent)
                statusText.text = "Background service stopped"
            }
        }
        
        layout.addView(statusText)
        layout.addView(askButton)
        layout.addView(serviceButton)
        layout.addView(stopServiceButton)
        setContentView(layout)

        requestRuntimePermissions()
        requestCallScreeningRole()
        requestOverlayPermission()

        // Log current permission/role state so we can diagnose call screening issues
        // Filter Logcat by tag "StartupCheck" to see this output
        val roleManager = getSystemService(RoleManager::class.java)
        val roleHeld = roleManager?.isRoleHeld(RoleManager.ROLE_CALL_SCREENING) ?: false
        Log.d("StartupCheck", "Call screening role held: $roleHeld")

        val checkList = mutableListOf(
            android.Manifest.permission.READ_PHONE_STATE,
            android.Manifest.permission.READ_CONTACTS,
            android.Manifest.permission.RECORD_AUDIO,
            android.Manifest.permission.ANSWER_PHONE_CALLS
        )
        if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.S) {
            checkList.add(android.Manifest.permission.BLUETOOTH_CONNECT)
        }
        checkList.forEach {
            val granted = ContextCompat.checkSelfPermission(this, it) == PackageManager.PERMISSION_GRANTED
            Log.d("StartupCheck", "$it granted: $granted")
        }
    }
    
    private fun requestOverlayPermission() {
        if (!Settings.canDrawOverlays(this)) {
            val intent = Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName"))
            startActivity(intent)
        }
    }
    
    override fun onInit(status: Int) {
        ttsReady = (status == TextToSpeech.SUCCESS)
        if (ttsReady) {
            tts?.language = Locale.US
        }
    }
    
    private fun speak(text: String) {
        if (ttsReady) {
            tts?.speak(text, TextToSpeech.QUEUE_FLUSH, null, null)
        }
    }
    

    private fun startListening() {
        statusText.text = "Listening..."
        val recognizer = SpeechRecognizer.createSpeechRecognizer(this)
        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, Locale.US)
        }
        
        recognizer.setRecognitionListener(object : RecognitionListener {
            override fun onResults(results: Bundle?) {
                val matches = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                val transcript = matches?.firstOrNull() ?: ""
                statusText.text = "Heard: $transcript"
                
                if (transcript.isNotEmpty()) {
                    CoroutineScope(Dispatchers.Main).launch {
                        try {
                            statusText.text = "Processing..."
                            val intentObj = BrainClient().getIntent(transcript)
                            val action = intentObj.getString("action")
                            val params = intentObj.getJSONObject("params")
                            
                            statusText.text = "Action: $action"
                            AndroidExecutor.dispatch(action, params, this@MainActivity) { textToSpeak ->
                                runOnUiThread {
                                    statusText.text = textToSpeak
                                    speak(textToSpeak)
                                }
                            }
                        } catch (e: Exception) {
                            statusText.text = "Error: ${e.message}"
                            speak("Error connecting to brain")
                        }
                    }
                }
                recognizer.destroy()
            }
            override fun onError(error: Int) {
                statusText.text = "Speech Error: $error"
                recognizer.destroy()
            }
            override fun onReadyForSpeech(params: Bundle?) {}
            override fun onBeginningOfSpeech() {}
            override fun onRmsChanged(rmsdB: Float) {}
            override fun onBufferReceived(buffer: ByteArray?) {}
            override fun onEndOfSpeech() {}
            override fun onPartialResults(partialResults: Bundle?) {}
            override fun onEvent(eventType: Int, params: Bundle?) {}
        })
        recognizer.startListening(intent)
    }

    private fun requestRuntimePermissions() {
        val needed = listOf(
            android.Manifest.permission.READ_PHONE_STATE,
            android.Manifest.permission.READ_CONTACTS,
            android.Manifest.permission.RECORD_AUDIO,
            android.Manifest.permission.ANSWER_PHONE_CALLS
        ).toMutableList()
        
        if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.TIRAMISU) {
            needed.add(android.Manifest.permission.POST_NOTIFICATIONS)
        }
        if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.S) {
            needed.add(android.Manifest.permission.BLUETOOTH_CONNECT)
        }
        
        val missing = needed.filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }

        if (missing.isNotEmpty()) {
            ActivityCompat.requestPermissions(this, missing.toTypedArray(), 100)
        }
    }

    private fun requestCallScreeningRole() {
        val roleManager = getSystemService(RoleManager::class.java)
        if (roleManager != null && roleManager.isRoleAvailable(RoleManager.ROLE_CALL_SCREENING)) {
            if (!roleManager.isRoleHeld(RoleManager.ROLE_CALL_SCREENING)) {
                val intent = roleManager.createRequestRoleIntent(RoleManager.ROLE_CALL_SCREENING)
                roleRequestLauncher.launch(intent)
            } else {
                println("Already the default call screening app")
            }
        } else {
            println("Call screening role not available on this device")
        }
    }
    
    override fun onDestroy() {
        tts?.stop()
        tts?.shutdown()
        super.onDestroy()
    }
}