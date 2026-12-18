package app.geeg.agent

import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * House rule 3: nothing personal goes to a free cloud model. This is the phone's one screen for it,
 * the same idea as the laptop's (an email, a phone number, a street address, a name on the list).
 */
class PrivateTest {

    private val screen = Private(names = { setOf("Alex Rivera", "Dana", "Mom") })

    @Test
    fun workAboutTheWorldMayLeaveThePhone() {
        listOf(
            "Find me the best budget phone for my phone swarm",
            "how to tie a bowline knot",
            "Write a Kotlin function that reverses a linked list",
            "compare the Pixel 9a and the Galaxy A56 for running small local models",
            "cfg's phone swarm: eight Android worker phones that each run a small local model",
        ).forEach { assertNull(it, screen.why(it)) }
    }

    @Test
    fun anAddressANumberOrAMailboxStaysOnThePhone() {
        listOf(
            "email the report to sam.jones@example.com",
            "call me back on 415-555-0137",
            "my number is +1 (415) 555 0137",
            "send it to 1420 Maple Street, Springfield",
            "the wifi password is hunter2",
            "my card number is 4111 1111 1111 1111",
        ).forEach { assertTrue(it, screen.personal(it)) }
    }

    @Test
    fun someoneCfgKnowsByNameStaysOnThePhone() {
        assertTrue(screen.personal("what should I get Alex Rivera for his birthday"))
        assertTrue(screen.personal("plan a dinner with dana on friday"))
        assertTrue(screen.personal("text mom that I'm running late"))
        // A name inside another word is not that person.
        assertFalse(screen.personal("is the Danaher share price up today"))
    }

    @Test
    fun aContactWhoseNameIsAnEverydayWordDoesNotMakeEverySentencePersonal() {
        // The N30, Dec 18: 96 contacts, and "find me the best budget phone for my phone swarm" was held back.
        // A shop, "Home" and "Work" are in a phone book too; their words are in half of what is said.
        val phoneBook = Private(names = { setOf("Best Buy", "Home", "Work", "Phone Repair Shop", "Budget Car Rental", "Dana Smith", "Mom") })
        assertNull(phoneBook.why("find me the best budget phone for my phone swarm"))
        assertNull(phoneBook.why("what is the best way to work from home"))
        // A shop's whole name is still a name, and people still are.
        assertTrue(phoneBook.personal("when does best buy close today"))
        assertTrue(phoneBook.personal("plan a dinner with dana on friday"))
        assertTrue(phoneBook.personal("text mom that I'm running late"))
    }

    @Test
    fun cfgsOwnLifeStaysOnThePhone() {
        listOf(
            "my wife thinks we should move",
            "what should I say to my boss about the raise",
            "I have been feeling anxious lately",
            "my doctor changed my prescription",
            "how much is in my bank account",
            "remind me what I said about my salary",
            "what's my home address",
        ).forEach { assertTrue(it, screen.personal(it)) }
    }
}
