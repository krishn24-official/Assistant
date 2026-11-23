package com.example.voiceassistant

import com.example.voiceassistant.VoiceDecisions.CallDecision
import com.example.voiceassistant.VoiceDecisions.Contact
import com.example.voiceassistant.VoiceDecisions.ContactPick
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Regression tests for audit findings A1 (call target) and A2 (answer/decline). */
class VoiceDecisionsTest {

    private fun decision(text: String) = VoiceDecisions.classifyCallDecision(text)

    @Test fun clearAnswers() {
        listOf("answer", "Answer it", "accept", "yes", "yeah pick up", "take the call")
            .forEach { assertEquals(it, CallDecision.ANSWER, decision(it)) }
    }

    @Test fun clearDeclines() {
        listOf("decline", "reject it", "no", "nope", "hang up", "not now", "ignore it",
               "don't answer", "do not pick up")
            .forEach { assertEquals(it, CallDecision.DECLINE, decision(it)) }
    }

    @Test fun substringsNoLongerTrigger() {
        // Before the fix: "know"/"now" matched "no", and "eyes" matched "yes".
        listOf("I don't know who that is", "eyes", "who is it", "", "nobody")
            .forEach { assertEquals(it, CallDecision.UNCLEAR, decision(it)) }
    }

    @Test fun mixedRepliesLetItRing() {
        listOf("yes no wait decline", "nope I'll answer later")
            .forEach { assertEquals(it, CallDecision.UNCLEAR, decision(it)) }
    }

    private val book = listOf(
        Contact("Aarav Sharma", "111"), Contact("Rahul Office", "222"),
        Contact("Rahul Verma", "333"), Contact("Rahul Verma", "334"),
        Contact("Priya", "444"), Contact("Ra One Pizza", "555")
    )

    @Test fun twoDifferentRahulsAreAmbiguous() {
        val pick = VoiceDecisions.pickContact("Rahul", book)
        assertEquals(ContactPick.Ambiguous(listOf("Rahul Office", "Rahul Verma")), pick)
    }

    @Test fun fullNamePicksThatPerson() {
        assertEquals(ContactPick.One(Contact("Rahul Verma", "333")), VoiceDecisions.pickContact("Rahul Verma", book))
        assertEquals(ContactPick.One(Contact("Priya", "444")), VoiceDecisions.pickContact("priya", book))
    }

    @Test fun shortFragmentsDoNotMatchInsideNames() {
        // Before the fix, "ra" dialed "Aarav Sharma" (first LIKE match).
        assertEquals(ContactPick.One(Contact("Ra One Pizza", "555")), VoiceDecisions.pickContact("ra", book))
        assertEquals(ContactPick.NotFound, VoiceDecisions.pickContact("a", book))
        assertEquals(ContactPick.NotFound, VoiceDecisions.pickContact("Vikram", book))
    }

    @Test fun spokenNumbers() {
        assertEquals("112", VoiceDecisions.spokenNumber("112"))
        assertEquals("+919876543210", VoiceDecisions.spokenNumber("+91 98765 43210"))
        assertNull(VoiceDecisions.spokenNumber("Mom 2"))
        assertNull(VoiceDecisions.spokenNumber("12"))
    }
}
