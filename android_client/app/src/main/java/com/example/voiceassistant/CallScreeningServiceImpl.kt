package com.example.voiceassistant

import android.content.ContentResolver
import android.content.Intent
import android.database.Cursor
import android.provider.ContactsContract
import android.telecom.Call
import android.telecom.CallScreeningService
import android.util.Log

private const val TAG = "CallScreening"

class CallScreeningServiceImpl : CallScreeningService() {

    override fun onScreenCall(callDetails: Call.Details) {
        // Outgoing calls — pass through immediately, no screening needed
        if (callDetails.callDirection != Call.Details.DIRECTION_INCOMING) {
            Log.d(TAG, "Outgoing call — skipping screening")
            respondToCall(callDetails, allowResponse())
            return
        }

        var respondCalled = false

        try {
            Log.d(TAG, "onScreenCall: incoming call received")

            val number = callDetails.handle?.schemeSpecificPart ?: "unknown"
            // Caller number / name are never logged: logcat is readable over USB and in bug reports.

            val callerName = lookupContactName(number) ?: number
            Log.d(TAG, "Caller lookup done (in contacts: ${callerName != number})")

            // MUST be called quickly — Android will time out if we block here
            Log.d(TAG, "respondToCall: allowing call to ring")
            respondToCall(callDetails, allowResponse())
            respondCalled = true
            Log.d(TAG, "respondToCall: completed")

            // Delegate to background WakeWordService directly without opening any UI / Activity window
            val service = WakeWordService.instance
            if (service != null) {
                Log.d(TAG, "Delegating incoming call announcement to running WakeWordService")
                service.handleIncomingCall(callerName)
            } else if (!WakeWordService.hasMicPermission(this)) {
                Log.w(TAG, "No microphone permission - not announcing; the call rings normally")
            } else {
                Log.d(TAG, "WakeWordService not active; starting WakeWordService for call")
                val intent = Intent(this, WakeWordService::class.java)
                startForegroundService(intent)
                // Small delay to let service initialize
                android.os.Handler(android.os.Looper.getMainLooper()).postDelayed({
                    WakeWordService.instance?.handleIncomingCall(callerName)
                }, 500)
            }

        } catch (e: Exception) {
            Log.e(TAG, "Exception in onScreenCall", e)
        } finally {
            // Safety net: if respondToCall was never reached, always allow call so it rings
            if (!respondCalled) {
                Log.e(TAG, "respondToCall was NOT called before exception — calling safe default now")
                try {
                    respondToCall(callDetails, allowResponse())
                    Log.d(TAG, "respondToCall: safe-default called in finally")
                } catch (e2: Exception) {
                    Log.e(TAG, "respondToCall in finally threw", e2)
                }
            }
        }
    }

    private fun allowResponse() = CallResponse.Builder()
        .setDisallowCall(false)
        .setRejectCall(false)
        .setSkipNotification(false)
        .build()

    private fun lookupContactName(phoneNumber: String): String? {
        return try {
            val resolver: ContentResolver = contentResolver
            val uri = android.net.Uri.withAppendedPath(
                ContactsContract.PhoneLookup.CONTENT_FILTER_URI,
                android.net.Uri.encode(phoneNumber)
            )
            val cursor: Cursor? = resolver.query(
                uri,
                arrayOf(ContactsContract.PhoneLookup.DISPLAY_NAME),
                null, null, null
            )
            cursor?.use {
                if (it.moveToFirst()) {
                    return it.getString(it.getColumnIndexOrThrow(ContactsContract.PhoneLookup.DISPLAY_NAME))
                }
            }
            null
        } catch (e: Exception) {
            Log.e(TAG, "lookupContactName failed", e)
            null
        }
    }
}