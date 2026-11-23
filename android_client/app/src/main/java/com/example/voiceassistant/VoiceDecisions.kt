package com.example.voiceassistant

/**
 * Pure decision logic for voice-driven phone actions. No Android APIs here,
 * so everything is covered by JVM unit tests (see VoiceDecisionsTest).
 *
 * Matching is on whole words/phrases, never substrings: "I don't know"
 * must not count as "no", and "eyes" must not count as "yes".
 */
object VoiceDecisions {

    enum class CallDecision { ANSWER, DECLINE, UNCLEAR }

    private val ANSWER_PHRASES = listOf("answer", "accept", "yes", "yeah", "pick up", "take it", "take the call")
    private val DECLINE_PHRASES = listOf("decline", "reject", "no", "nope", "hang up", "not now", "ignore", "cut")
    private val NEGATED_ANSWER = listOf(
        "don't answer", "dont answer", "do not answer",
        "don't pick up", "dont pick up", "do not pick up",
        "don't accept", "dont accept", "do not accept"
    )

    fun tokens(text: String): List<String> =
        text.lowercase().replace(Regex("[^a-z0-9' ]"), " ").split(Regex("\\s+")).filter { it.isNotBlank() }

    private fun containsPhrase(words: List<String>, phrase: String): Boolean {
        val p = phrase.split(" ")
        if (p.size > words.size) return false
        return (0..words.size - p.size).any { i -> p.indices.all { j -> words[i + j] == p[j] } }
    }

    /** Mixed or unrecognised replies return UNCLEAR, and the call keeps ringing. */
    fun classifyCallDecision(text: String): CallDecision {
        val words = tokens(text)
        if (NEGATED_ANSWER.any { containsPhrase(words, it) }) return CallDecision.DECLINE
        val answer = ANSWER_PHRASES.any { containsPhrase(words, it) }
        val decline = DECLINE_PHRASES.any { containsPhrase(words, it) }
        return when {
            answer && !decline -> CallDecision.ANSWER
            decline && !answer -> CallDecision.DECLINE
            else -> CallDecision.UNCLEAR
        }
    }

    data class Contact(val name: String, val number: String)

    sealed class ContactPick {
        data class One(val contact: Contact) : ContactPick()
        data class Ambiguous(val names: List<String>) : ContactPick()
        object NotFound : ContactPick()
    }

    /**
     * Ranks candidates: exact full name > a whole word of the name >
     * name starts with the query > name contains the query (3+ chars only).
     * Several different people at the best rank => Ambiguous (ask the user).
     */
    fun pickContact(query: String, candidates: List<Contact>): ContactPick {
        val q = tokens(query).joinToString(" ")
        if (q.length < 2) return ContactPick.NotFound

        fun rank(c: Contact): Int? {
            val name = tokens(c.name).joinToString(" ")
            return when {
                name == q -> 0
                containsPhrase(tokens(c.name), q) -> 1
                name.startsWith(q) -> 2
                q.length >= 3 && name.contains(q) -> 3
                else -> null
            }
        }

        val ranked = candidates.mapNotNull { c -> rank(c)?.let { it to c } }
        if (ranked.isEmpty()) return ContactPick.NotFound
        val best = ranked.minOf { it.first }
        val top = ranked.filter { it.first == best }.map { it.second }
        val distinctNames = top.map { it.name }.distinct()
        return if (distinctNames.size == 1) ContactPick.One(top.first())
        else ContactPick.Ambiguous(distinctNames.take(3))
    }

    /** A spoken phone number: no letters, at least 3 digits (covers 112, 100, etc.). */
    fun spokenNumber(query: String): String? {
        if (query.any { it.isLetter() }) return null
        val digits = query.filter { it.isDigit() || it == '+' }
        return if (digits.count { it.isDigit() } >= 3) digits else null
    }
}
