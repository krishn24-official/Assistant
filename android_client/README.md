# Android Client

Kotlin app for Android 10+ (minSdk 29). It handles incoming calls by voice and
listens for "Hey Jarvis" in the background.

> **Status:** the code builds and its decision logic is unit-tested, but it has
> **not yet been tested on a real phone**. Treat everything below as "should work".

## What it does

| Feature | Status |
|---|---|
| **Incoming calls**: announces the caller (contact name if known), you say "answer" or "decline". Unclear or mixed replies let it keep ringing. | Built, untested on a device. Android 14 may block the background microphone service when the app isn't open; this needs checking. |
| **Wake word** "Hey Jarvis" as a background service, with Bluetooth or wired headset mics | Built (openWakeWord ONNX models in `app/src/main/assets`), untested on a device |
| **"Call Rahul"** opens the dialer with the number filled in; you tap Call. Two contacts with the same name: it asks for the full name. | Built, untested on a device |
| **Voice commands** (open apps, YouTube, questions, WhatsApp drafts) | **Not working**: `BrainClient.kt` still calls Groq/Mistral directly and the keys are empty by design. Planned: route through the brain on the PC (with the access token) so the phone never holds API keys. |

## Build

Requirements: Android Studio (or JDK 17 + Gradle), Android SDK 34.

1. Open the `android_client` folder in Android Studio.
2. Connect a phone with USB debugging on, then **Run**. Real calls need a real phone; an emulator can fake one with `adb emu gsm call <number>`.
3. On first launch, grant the permissions and accept the **Call Screening** role.

Command line: `gradle assembleDebug` (debug APK) or `gradle testDebugUnitTest lintDebug`.
There is no Gradle wrapper (`gradlew`) in the repo yet, so a local Gradle install is used.

### Release builds

Release builds are shrunk (R8) and never signed with the debug key. To sign them, create
your own key once and point to it from `android_client/keystore.properties`. Both the key
and this file are git-ignored; keep the passwords safe.

```
keytool -genkeypair -v -keystore C:\keys\voiceassistant-release.jks -alias voiceassistant -keyalg RSA -keysize 2048 -validity 10000
```

`android_client/keystore.properties`:
```
storeFile=C:/keys/voiceassistant-release.jks
storePassword=...
keyAlias=voiceassistant
keyPassword=...
```

Without that file, `gradle assembleRelease` produces an **unsigned** APK.

## Privacy

- Caller numbers and names, and what you say, are **not written to the system log** (logcat is
  readable over USB and in bug reports). Release builds also strip all debug-level logs.
- App data is excluded from Google Drive backup and phone-to-phone transfer.
- Speech recognition uses Android's built-in recognizer, which may send audio to Google
  unless the device is set to offline recognition.

## Code layout

```
app/src/main/
  AndroidManifest.xml
  assets/                         openWakeWord models (mel spectrogram, embedding, hey_jarvis)
  res/xml/data_extraction_rules.xml   backup exclusions
  java/com/example/voiceassistant/
    MainActivity.kt               permissions, call-screening role, "Ask" button, start/stop service
    CallScreeningServiceImpl.kt   lets incoming calls ring, hands the announcement to WakeWordService
    WakeWordService.kt            background wake word, voice commands, call answer/decline
    WakeWordDetector.kt           openWakeWord pipeline on ONNX Runtime
    VoiceDecisions.kt             answer/decline and contact matching (pure Kotlin, unit-tested)
    AndroidExecutor.kt            open apps, YouTube, dialer, message drafts
    BrainClient.kt                LLM calls (to be replaced by calls to the brain)
app/src/test/                     JUnit tests for VoiceDecisions
```
