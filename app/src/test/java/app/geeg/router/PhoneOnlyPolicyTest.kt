package app.geeg.router

import app.geeg.providers.ChatMessage
import app.geeg.providers.Provider
import org.junit.Assert.assertEquals
import org.junit.Test

/** Dec 15: Geeg runs on the phone only; paid models only when cfg picks one. */
class PhoneOnlyPolicyTest {

    private fun ask(text: String) = listOf(ChatMessage(ChatMessage.Role.USER, text))

    @Test
    fun autoUsesOnlyThePhoneForEveryKindOfTask() {
        listOf("play Hey Jude", "Draft an email to my landlord about the heating", "Summarise this long report")
            .forEach { assertEquals(listOf(Provider.ON_PHONE), RoutePolicy.PhoneOnly.order(ask(it), null)) }
    }

    @Test
    fun aPaidModelIsUsedOnlyWhenPickedWithThePhoneAsFallback() {
        assertEquals(listOf(Provider.CLAUDE, Provider.ON_PHONE), RoutePolicy.PhoneOnly.order(ask("hi"), Provider.CLAUDE))
        assertEquals(listOf(Provider.ON_PHONE), RoutePolicy.PhoneOnly.order(ask("hi"), Provider.ON_PHONE))
    }
}
