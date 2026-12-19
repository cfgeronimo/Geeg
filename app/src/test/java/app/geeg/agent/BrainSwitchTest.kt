package app.geeg.agent

import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** cfg, Dec 18: "connected and ready to go and I'll just swap through them". The swap, by saying so. */
class BrainSwitchTest {

    private var ready = mutableSetOf(BrainProvider.GOOGLE, BrainProvider.GROQ, BrainProvider.KILO)
    private var picked: BrainChoice? = null
    private var switchedOn = true

    private fun switch() = BrainSwitch(
        usable = { it in ready },
        current = { picked },
        pick = { provider, model -> picked = provider?.let { BrainChoice(it, model ?: picked?.takeIf { p -> p.provider == it }?.model) } },
        on = { switchedOn },
    )

    @Test
    fun nextGoesRoundTheServicesThatAreReadyAndBackToAutomatic() = runTest {
        val s = switch()
        assertEquals("Now on Google.", s.next())
        assertEquals(BrainProvider.GOOGLE, picked?.provider)
        assertEquals("Now on Groq.", s.next())
        // "Kilo, no account" is said as "Kilo".
        assertEquals("Now on Kilo.", s.next())
        assertEquals("Back on automatic: the free services, the strongest first.", s.next())
        assertNull(picked)
        assertEquals("Now on Google.", s.next())
    }

    @Test
    fun claudeMeansHisPlanWhenItIsLinkedAndTheKeyOnlyWhenAskedForByName() = runTest {
        ready += BrainProvider.PLAN
        assertEquals(
            "Okay, larger jobs go to Claude plan now. That is your own subscription, through the laptop: nothing is billed.",
            switch().use("Claude"),
        )
        assertEquals(BrainChoice(BrainProvider.PLAN), picked)
        // As the phone hears it, and by what he calls it.
        listOf("cloud", "my claude plan", "the laptop", "my subscription", "claude code").forEach { said ->
            picked = null
            switch().use(said)
            assertEquals(said, BrainProvider.PLAN, picked?.provider)
        }
        // A Claude model by name is a model of the plan.
        switch().use("sonnet")
        assertEquals(BrainChoice(BrainProvider.PLAN, "claude-sonnet-5-5"), picked)
        assertEquals(
            "Okay, larger jobs go to Claude plan, model claude-fable-5-2, now. That is your own subscription, through the laptop: nothing is billed.",
            switch().use("fable"),
        )
        // The key by name: it has none yet, and the plan is not taken in its place.
        assertEquals("Claude has no key yet. Brain, in the menu, is where it goes.", switch().use("the Claude API"))
        ready += BrainProvider.CLAUDE
        assertEquals("Okay, larger jobs go to Claude now. That one bills your own account for each request.", switch().use("the Claude API key"))
        assertEquals(BrainProvider.CLAUDE, picked?.provider)
        // And it is one of the round.
        picked = null
        assertEquals("Now on Claude plan. That is your own subscription, through the laptop: nothing is billed.", switch().next())
    }

    @Test
    fun aPlanThatIsNotLinkedSaysHowThatIsDone() = runTest {
        assertEquals(
            "Claude plan is not linked to the laptop yet. That is done once from the laptop, with the phone on the cable.",
            switch().use("my claude plan"),
        )
        assertNull(picked)
        // Without the plan, "Claude" is the one with the key, as before.
        assertEquals("Claude has no key yet. Brain, in the menu, is where it goes.", switch().use("Claude"))
    }

    @Test
    fun aPickWhoseKeyIsGoneDoesNotStopTheRound() = runTest {
        picked = BrainChoice(BrainProvider.NVIDIA)
        assertEquals("Now on Google.", switch().next())
    }

    @Test
    fun withNothingSetUpItSaysWhereTheKeysGo() = runTest {
        ready.clear()
        assertEquals("No model service is set up yet. Brain, in the menu, is where the keys go.", switch().next())
        assertEquals("No model service is set up yet. Brain, in the menu, is where the keys go.", switch().which())
        assertNull(picked)
    }

    @Test
    fun aServiceIsPickedByNameAsThePhoneHearsIt() = runTest {
        assertEquals("Okay, larger jobs go to Groq now.", switch().use("grok"))
        assertEquals(BrainProvider.GROQ, picked?.provider)
        assertEquals("Okay, larger jobs go to Google now.", switch().use("Gemini"))
        assertEquals("Okay, back on automatic: the free services, the strongest first.", switch().use("automatic"))
        assertNull(picked)
        // Not a service: the turn is not this one's.
        assertNull(switch().use("the toaster"))
    }

    @Test
    fun nextModelGoesRoundTheModelsOfTheServiceInUse() = runTest {
        picked = BrainChoice(BrainProvider.KILO)
        val models = BrainProvider.KILO.models.values.flatten().distinct()
        assertTrue(models.size >= 4)
        val s = switch()
        models.forEach { model ->
            assertEquals("Now on Kilo, model $model.", s.nextModel())
            assertEquals(BrainChoice(BrainProvider.KILO, model), picked)
        }
        // Round again from the first.
        assertEquals("Now on Kilo, model ${models[0]}.", s.nextModel())
        // "Next brain" still goes round the services: after the last one it is back on automatic.
        picked = BrainChoice(BrainProvider.KILO, models[2])
        assertEquals("Back on automatic: the free services, the strongest first.", s.next())
    }

    @Test
    fun onAutomaticNextModelTakesTheServiceThatWouldBeAskedFirst() = runTest {
        assertEquals("Now on Google, model ${BrainProvider.GOOGLE.models.getValue(Purpose.REASON)[0]}.", switch().nextModel())
        assertEquals(BrainProvider.GOOGLE, picked?.provider)
        ready.clear()
        picked = null
        assertEquals("No model service is set up yet. Brain, in the menu, is where the keys go.", switch().nextModel())
    }

    @Test
    fun aModelIsPickedByAFewWordsOfItsName() = runTest {
        assertEquals("Okay, larger jobs go to Kilo, model stealth/glyph-cluster, now.", switch().use("glyph cluster"))
        assertEquals(BrainChoice(BrainProvider.KILO, "stealth/glyph-cluster"), picked)
        assertEquals("Okay, larger jobs go to Google, model gemini-helium, now.", switch().use("the helium one"))
        // NVIDIA has the same model, but no key: the service that is ready is taken.
        picked = null
        assertEquals("Okay, larger jobs go to Kilo, model nvidia/nemotron-3-ultra-550b-a55b:free, now.", switch().use("nemotron ultra"))
        // The service in use comes first when several that are ready have the model.
        ready += BrainProvider.OPENROUTER
        picked = BrainChoice(BrainProvider.OPENROUTER)
        assertEquals(BrainProvider.OPENROUTER, switch().use("nemotron ultra").let { picked?.provider })
    }

    @Test
    fun aServiceWithoutItsKeyIsNotPicked() = runTest {
        assertEquals("NVIDIA has no key yet. Brain, in the menu, is where it goes.", switch().use("nvidia"))
        assertNull(picked)
        ready.remove(BrainProvider.KILO)
        assertEquals("Kilo needs the no-account switch on. It's under Brain, in the menu.", switch().use("kilo"))
    }

    @Test
    fun aServiceThatBillsSaysSoWhenItIsTaken() = runTest {
        ready += BrainProvider.CLAUDE
        // "Sonnet" names the service and the model.
        assertEquals("Okay, larger jobs go to Claude, model claude-sonnet-5-5, now. That one bills your own account for each request.", switch().use("sonnet"))
        assertEquals(BrainChoice(BrainProvider.CLAUDE, "claude-sonnet-5-5"), picked)
        ready += BrainProvider.DEEPSEEK
        assertTrue(switch().use("deep seek")!!.endsWith("That one bills your own account for each request."))
    }

    @Test
    fun whichSaysWhoDoesTheLargerJobsAndThatTalkingStaysOnThePhone() = runTest {
        assertEquals(
            "It's on automatic: the free services, the strongest first. Right now that starts with Google. Talking stays with the phone's own model.",
            switch().which(),
        )
        picked = BrainChoice(BrainProvider.GROQ, "openai/gpt-oss-120b")
        assertEquals("Larger jobs go to Groq, model openai/gpt-oss-120b. Talking stays with the phone's own model.", switch().which())
        switchedOn = false
        assertEquals("The cloud brain is switched off, so everything stays with the phone's own model.", switch().which())
        assertTrue(switch().next().endsWith("The cloud brain itself is switched off, though."))
    }
}
