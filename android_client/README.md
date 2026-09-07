# Android Client

Companion app to the `brain/` service, currently focused on call handling
(v1 feature). Talks to the same brain API used by `windows_client/` for
future features (open apps, WhatsApp drafts, Gmail) once wake-word +
brain connectivity are added here too.

## Current status

- **Call screening**: working standalone, no brain dependency yet.
  Detects incoming calls, looks up the contact, announces via on-device
  TTS, listens for "answer"/"decline" via on-device speech recognition,
  and allows or blocks the call accordingly - all before the phone
  audibly rings.

## Setup (Android Studio)

1. Open Android Studio → New Project → Empty Views Activity → Kotlin.
   Name it VoiceAssistant, package com.example.voiceassistant,
   minimum SDK 26.
2. Once created, this folder's app/src/main/java/com/example/voiceassistant/
   files replace/add to your generated project at the same path.
3. Merge AndroidManifest-snippet.xml's contents into your project's
   real app/src/main/AndroidManifest.xml (add the permissions above
   <application>, and the <service> block inside it) - this snippet
   is NOT a complete manifest on its own.
4. Run on a physical phone via USB debugging (emulators can't receive
   real calls). Grant permissions and accept the Call Screening role
   prompt when it appears.

## Why on-device, not via the brain

Call handling is time-sensitive (a live incoming call, not a typed
command) and privacy-sensitive (contacts, live audio) - so TTS and
speech recognition run entirely on-device via Android's own APIs rather
than round-tripping to the Windows brain/ over the network. Future
non-call features (open apps, WhatsApp, Gmail) will reuse the existing
brain/ HTTP API, same as windows_client/.

## Folder layout

app/src/main/
  AndroidManifest-snippet.xml   Permissions + service registration to merge in
  java/com/example/voiceassistant/
    MainActivity.kt              Requests permissions + Call Screening role
    CallScreeningServiceImpl.kt  Core call interception/announce/decision logic
