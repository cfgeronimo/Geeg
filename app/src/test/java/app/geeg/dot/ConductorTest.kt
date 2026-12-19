package app.geeg.dot

import app.geeg.dot.Conductor.Intent
import app.geeg.dot.Conductor.Scene
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** What cfg's words mean for the laptop's work (docs/COMMANDS.md section 21). Rules only, no model. */
class ConductorTest {

    private val working = Scene(open = true, recent = true)

    @Test
    fun askingWhatGeegeeIsWorkingOnIsAStatusCheck() {
        listOf(
            "what are you working on", "What are you working on right now?", "any updates", "any update?", "status",
            "what's the status", "what's on your plate", "what's the laptop doing", "what is the laptop working on",
        ).forEach { assertEquals(it, Intent.Status, Conductor.intent(it)) }
    }

    @Test
    fun looserStatusQuestionsOnlyCountWhileThereIsWork() {
        listOf(
            "is it done yet", "is that done?", "are you done", "how's the research going", "how is that going",
            "how's it going with the report", "are you still working on that", "what are you doing",
        ).forEach {
            assertEquals(it, Intent.Status, Conductor.intent(it, working))
            assertEquals(it, Intent.Chat, Conductor.intent(it))
        }
    }

    @Test
    fun aGreetingIsNeverAStatusCheck() {
        listOf("how's it going", "how are you", "what's up", "what are you up to this weekend").forEach {
            assertEquals(it, Intent.Chat, Conductor.intent(it, working))
        }
    }

    @Test
    fun cancellingNeedsOpenWorkAndCanMeanEverything() {
        assertEquals(Intent.Cancel(all = false), Conductor.intent("cancel that", working))
        assertEquals(Intent.Cancel(all = false), Conductor.intent("never mind the research", working))
        assertEquals(Intent.Cancel(all = false), Conductor.intent("Stop working on that.", working))
        assertEquals(Intent.Cancel(all = true), Conductor.intent("cancel everything", working))
        assertEquals(Intent.Cancel(all = true), Conductor.intent("cancel all the jobs", working))
        assertEquals(Intent.Chat, Conductor.intent("cancel that"))
        assertEquals(Intent.Chat, Conductor.intent("stop the music", working))
    }

    @Test
    fun askingForWhatCameBackReadsTheResult() {
        listOf("what did you find", "what did the laptop come up with", "read me the result", "read it out", "give me the rest", "let's hear it")
            .forEach { assertEquals(it, Intent.Result, Conductor.intent(it, Scene(recent = true))) }
        assertEquals(Intent.Chat, Conductor.intent("what did you find"))
    }

    @Test
    fun workNamedForTheLaptopIsHandedOffWithoutTheNaming() {
        assertEquals(Intent.Delegate("research the best e-bikes under 2000 dollars", named = true), Conductor.intent("have the laptop research the best e-bikes under 2000 dollars"))
        assertEquals(Intent.Delegate("find flights to Denver in March", named = true), Conductor.intent("Ask the laptop to find flights to Denver in March."))
        assertEquals(Intent.Delegate("compare the Pixel 9 and the iPhone 16", named = true), Conductor.intent("compare the Pixel 9 and the iPhone 16 on the laptop"))
        assertEquals(Intent.Delegate("summarize the history of Rome", named = true), Conductor.intent("in the background, summarize the history of Rome"))
        // Named for the laptop, even a question goes.
        assertEquals(Intent.Delegate("what are the best budget laptops this year", named = true), Conductor.intent("ask the laptop what are the best budget laptops this year"))
    }

    @Test
    fun myLaptopAndYourComputerNameItAsWellAsTheLaptop() {
        assertEquals(Intent.Delegate("research the best e-bikes", named = true), Conductor.intent("have my laptop research the best e-bikes"))
        assertEquals(Intent.Delegate("draft a plan for the garden", named = true), Conductor.intent("Ask your computer to draft a plan for the garden."))
        assertEquals(Intent.Redo, Conductor.intent("do that on my laptop"))
        assertEquals(Intent.Redo, Conductor.intent("send it to your computer"))
        assertEquals(Intent.Status, Conductor.intent("what's your computer working on"))
    }

    @Test
    fun aLaptopIsAnyLaptopAndNeverNamesThisOne() {
        assertEquals(Intent.Chat, Conductor.intent("get a laptop for my son"))
        assertEquals(Intent.Chat, Conductor.intent("is it bad to eat on a laptop"))
        // Nor does talking about cfg's own laptop make a job of it.
        assertEquals(Intent.Chat, Conductor.intent("the screen flickers on my laptop"))
    }

    @Test
    fun withAWorkerOnThePhoneFindingAndShoppingAreJobsToo() {
        val phone = Scene(worker = true)
        assertEquals(Intent.Delegate("find me the best budget phone for my phone swarm"), Conductor.intent("find me the best budget phone for my phone swarm.", phone))
        assertEquals(Intent.Delegate("look for a cheap standing desk under 300 dollars"), Conductor.intent("can you look for a cheap standing desk under 300 dollars", phone))
        assertEquals(Intent.Delegate("recommend a good mechanical keyboard for coding"), Conductor.intent("recommend a good mechanical keyboard for coding", phone))
        // A question that needs today's facts is looked up as well; one the model knows is not.
        assertEquals(Intent.Delegate("what's the best budget phone right now"), Conductor.intent("what's the best budget phone right now", phone))
        assertEquals(Intent.Chat, Conductor.intent("what's the best way to boil an egg", phone))
        // Without the worker these stay with the model, as before.
        assertEquals(Intent.Chat, Conductor.intent("Find me the best budget phone for my phone swarm"))
        // Short finds and the phone's own things are not jobs.
        assertEquals(Intent.Chat, Conductor.intent("find my keys", phone))
        assertEquals(Intent.Chat, Conductor.intent("find me a video about cats", phone))
    }

    @Test
    fun afterAResultWithALinkItCanBeOpenedOrBought() {
        val linked = Scene(recent = true, link = true)
        listOf("open it", "open the link", "open that page", "pull it up", "pull up that link for me", "show me", "show me the page", "take me there", "go to that link")
            .forEach { assertEquals(it, Intent.OpenLink, Conductor.intent(it, linked)) }
        listOf("buy it", "buy it for me", "order it", "purchase that one", "go ahead and buy it", "get it for me", "add it to my cart")
            .forEach { assertEquals(it, Intent.Buy, Conductor.intent(it, linked)) }
        // With nothing to point at, the same words are ordinary talk.
        assertEquals(Intent.Chat, Conductor.intent("open it", Scene(recent = true)))
        assertEquals(Intent.Chat, Conductor.intent("buy it"))
        // A yes or no answers the question about buying.
        assertEquals(Intent.Yes, Conductor.intent("yes", Scene(buying = true)))
        assertEquals(Intent.No, Conductor.intent("no", Scene(buying = true)))
    }

    @Test
    fun aTaskVerbAtTheStartIsHandedOffAndPoliteWordsAreDropped() {
        assertEquals(Intent.Delegate("Research the best e-bikes under 2000 dollars"), Conductor.intent("Research the best e-bikes under 2000 dollars"))
        assertEquals(Intent.Delegate("look into why my Wi-Fi keeps dropping"), Conductor.intent("can you look into why my Wi-Fi keeps dropping?"))
        assertEquals(Intent.Delegate("write me a report on solar panels"), Conductor.intent("Hey Geegee, write me a report on solar panels"))
        assertEquals(Intent.Delegate("build an app that tracks my workouts"), Conductor.intent("I need you to build an app that tracks my workouts"))
        assertEquals(Intent.Delegate("plan my Saturday in Portland"), Conductor.intent("please plan my Saturday in Portland"))
        assertEquals(Intent.Delegate("make a spreadsheet of my monthly bills"), Conductor.intent("make a spreadsheet of my monthly bills"))
        assertEquals(Intent.Delegate("draft a cover letter for the warehouse job"), Conductor.intent("Okay, could you please draft a cover letter for the warehouse job"))
    }

    @Test
    fun questionsAndSmallTalkStayInTheConversation() {
        listOf(
            "what's a good app for notes", "how do I build a deck", "who wrote Dune", "tell me a joke",
            "what do you think about remote work", "why is the sky blue", "I had a rough day",
            "should I research this more", "is it worth building my own PC", "can you hear me", "could you repeat that",
        ).forEach { assertEquals(it, Intent.Chat, Conductor.intent(it)) }
    }

    @Test
    fun thingsThePhoneDoesItselfAreNotHandedOff() {
        listOf(
            "open Spotify", "set a timer for 5 minutes", "write a note that the shelves are 40 cm deep",
            "text Alex I'm running late", "make a playlist of 90s hip hop called Gym", "play Hey Jude",
            "create an alarm for 7", "write a text to mom", "make a call to Sam",
        ).forEach { assertEquals(it, Intent.Chat, Conductor.intent(it)) }
    }

    @Test
    fun aTaskWithNoSubjectIsLeftToTheConversation() {
        assertEquals(Intent.Chat, Conductor.intent("research"))
        assertEquals(Intent.Chat, Conductor.intent("build it"))
    }

    @Test
    fun theLastRequestCanBeSentToTheLaptopOrTakenBack() {
        listOf("do that on the laptop", "have the laptop do that", "hand that off", "send it to the laptop").forEach {
            assertEquals(it, Intent.Redo, Conductor.intent(it))
        }
        listOf("no, just answer it", "just tell me yourself", "don't send that to the laptop").forEach {
            assertEquals(it, Intent.JustAnswer, Conductor.intent(it, Scene(open = true, justStarted = true)))
            assertEquals(it, Intent.Chat, Conductor.intent(it, working))
        }
    }

    @Test
    fun praiseAndComplaintsRightAfterAResultAreFeedback() {
        val told = Scene(recent = true, justTold = true)
        assertEquals(Intent.Feedback(good = true), Conductor.intent("that was great", told))
        assertEquals(Intent.Feedback(good = true), Conductor.intent("good job", told))
        assertEquals(Intent.Feedback(good = false), Conductor.intent("that's not what I asked for", told))
        assertEquals(Intent.Feedback(good = false), Conductor.intent("that was wrong", told))
        assertEquals(Intent.Chat, Conductor.intent("that was great", Scene(recent = true)))
    }

    @Test
    fun aWaitingJobTakesAPlainYesOrNo() {
        val waiting = Scene(open = true, waiting = true)
        listOf("yes", "Yeah, go ahead", "do it", "sure", "approve").forEach { assertEquals(it, Intent.Yes, Conductor.intent(it, waiting)) }
        listOf("no", "nope", "don't", "never mind").forEach { assertEquals(it, Intent.No, Conductor.intent(it, waiting)) }
        // Anything else is not an answer: silence or a mishearing is a no later, never a yes now.
        assertEquals(Intent.Chat, Conductor.intent("yes I think the weather is nice", waiting))
        assertEquals(Intent.Chat, Conductor.intent("yes"))
    }

    @Test
    fun whatCfgTaughtBeatsTheDefaultButNeverANamedLaptop() {
        val toLaptop: (String) -> Boolean? = { if (Conductor.key(it) == "explain") true else null }
        assertEquals(Intent.Delegate("explain how tides work"), Conductor.intent("explain how tides work", learned = toLaptop))
        assertEquals(Intent.Chat, Conductor.intent("explain how tides work"))
        val toPhone: (String) -> Boolean? = { if (Conductor.key(it) == "plan") false else null }
        assertEquals(Intent.Chat, Conductor.intent("plan my Saturday in Portland", learned = toPhone))
        assertEquals(Intent.Delegate("plan my Saturday in Portland", named = true), Conductor.intent("have the laptop plan my Saturday in Portland", learned = toPhone))
    }

    @Test
    fun aPreferenceIsFiledUnderTheFirstWordOfTheRequestNeverAQuestionWord() {
        assertEquals("explain", Conductor.key("Can you explain how tides work?"))
        assertEquals("plan", Conductor.key("please plan my Saturday"))
        assertEquals(null, Conductor.key("how do I fix my bike"))
        assertEquals(null, Conductor.key("what is a heat pump"))
    }

    @Test
    fun aTitleIsShortAndStartsWithACapital() {
        assertEquals("Research the best e-bikes", Conductor.title("research the best e-bikes"))
        val long = Conductor.title("write me a report on the long and winding history of the Roman empire and its fall")
        assertTrue(long, long.length <= 49 && long.endsWith("…") && long.startsWith("Write me a report"))
    }

    private fun job(id: String, task: String, state: DotJob.State, started: Long, told: Boolean = false, text: String? = null, error: String? = null) =
        DotJob(id, task, state, startedAt = started, updatedAt = started, told = told, text = text, error = error)

    @Test
    fun theStatusLineSaysWhatIsRunningWaitingAndBack() {
        val now = 10_000_000L
        assertEquals("Nothing's running right now.", Conductor.status(emptyList(), now))
        assertEquals(
            "I'm working on one thing: research the best e-bikes, started 3 minutes ago.",
            Conductor.status(listOf(job("t1", "research the best e-bikes", DotJob.State.WORKING, now - 180_000)), now),
        )
        val mixed = Conductor.status(
            listOf(
                job("t3", "plan my Saturday", DotJob.State.WORKING, now - 30_000),
                job("t2", "compare two phones", DotJob.State.WORKING, now - 600_000),
                job("t4", "email my brother the summary", DotJob.State.WAITING_FOR_YES, now - 20_000),
                job("t1", "research the best e-bikes", DotJob.State.DONE, now - 900_000, text = "Done."),
                job("t0", "an old one", DotJob.State.DONE, now - 9_000_000, told = true, text = "Old."),
            ),
            now,
        )
        assertEquals(
            "I'm working on 2 things: plan my Saturday and compare two phones. " +
                "One is waiting for your yes: email my brother the summary. " +
                "One is done and you haven't heard it: research the best e-bikes.",
            mixed,
        )
    }

    @Test
    fun aLongResultIsSaidShortAndTheRestStaysOnScreen() {
        val long = "## E-bikes\n\n**The Aventon Level 2** is the best all-rounder under 2000 dollars. It has a torque sensor. " + "More detail here. ".repeat(40)
        val said = Conductor.done(job("t1", "research the best e-bikes", DotJob.State.DONE, 0, text = long))
        assertTrue(said, said.startsWith("Done: research the best e-bikes. The Aventon Level 2 is the best all-rounder under 2000 dollars."))
        assertTrue(said, said.endsWith("The rest is on screen."))
        assertTrue(said, said.length < 420)
        assertFalse(said, "#" in said || "*" in said)
    }

    @Test
    fun aShortResultIsSaidWhole() {
        val said = Conductor.done(job("t1", "find the capital of France", DotJob.State.DONE, 0, text = "Paris."))
        assertEquals("Done: find the capital of France. Paris.", said)
    }

    @Test
    fun aFailedJobSaysWhyInOneLine() {
        assertEquals(
            "That didn't work: research the best e-bikes. The laptop said: no worker could take it.",
            Conductor.done(job("t1", "research the best e-bikes", DotJob.State.FAILED, 0, error = "no worker could take it")),
        )
        assertEquals("That didn't work: research the best e-bikes.", Conductor.done(job("t1", "research the best e-bikes", DotJob.State.FAILED, 0)))
    }

    @Test
    fun textForSpeakingHasNoMarkup() {
        assertEquals(
            "Top picks. First, the Level 2. Second, the Ride1Up. See the guide.",
            Conductor.speakable("# Top picks\n\n1. **First**, the Level 2.\n2. Second, the `Ride1Up`.\n\nSee [the guide](https://example.com/x)."),
        )
    }

    @Test
    fun aJobNameThatWasCutShortIsNotFollowedByAFullStop() {
        val job = DotJob("p1", "find me the best budget phone for my phone swarm that unlocks", DotJob.State.DONE, text = "Get the Moto G Power.", startedAt = 0)
        assertEquals("Done: find me the best budget phone for my phone… Get the Moto G Power.", Conductor.done(job))
        assertEquals("It's not back yet: find me the best budget phone for my phone…", Conductor.done(job.copy(state = DotJob.State.WORKING)))
        // A name that fits keeps its full stop.
        assertEquals("Done: compare two phones. Get the Moto G Power.", Conductor.done(job.copy(task = "compare two phones")))
    }

    @Test
    fun theBrainIsSwappedByNamingItAsABrain() {
        // cfg, Dec 18: "connected and ready to go and I'll just swap through them".
        listOf("next brain", "use another brain", "switch to a different brain", "swap brains", "go to the next brain", "Try a different cloud brain.")
            .forEach { assertEquals(it, Intent.Brain(null), Conductor.intent(it)) }
        // A brain is a service; a model is one of that service's models.
        listOf("next model", "Next model.", "use another model", "try a different model", "swap models", "go to the next model")
            .forEach { assertEquals(it, Intent.NextModel, Conductor.intent(it)) }
        assertEquals(Intent.Brain("groq"), Conductor.intent("switch your brain to groq"))
        assertEquals(Intent.Brain("Gemini"), Conductor.intent("Hey Geegee, use Gemini as your brain."))
        assertEquals(Intent.Brain("deep seek"), Conductor.intent("change the model to deep seek"))
        assertEquals(Intent.Brain("claude"), Conductor.intent("switch to the claude model"))
        assertEquals(Intent.Brain("sonnet"), Conductor.intent("can you use the sonnet model"))
        assertEquals(Intent.Brain("automatic"), Conductor.intent("set the brain to automatic"))
        // His Claude plan, through the laptop, by what he calls it.
        assertEquals(Intent.Brain("my claude plan"), Conductor.intent("use my claude plan as your brain"))
        assertEquals(Intent.Brain("my subscription"), Conductor.intent("switch your brain to my subscription"))
        assertEquals(Intent.Brain("laptop"), Conductor.intent("switch to the laptop brain"))
        listOf("which brain are you using", "What model are you on right now?", "what's your model", "which cloud model is active")
            .forEach { assertEquals(it, Intent.WhichBrain, Conductor.intent(it)) }
    }

    @Test
    fun withoutTheWordBrainOrModelItIsNotABrainSwap() {
        // The Claude, DeepSeek and ChatGPT apps are on the phone: "switch to Claude" opens the app.
        listOf(
            "switch to Claude", "open DeepSeek", "use Chrome to find cheap phones", "next song", "what's the best phone model",
            "tell me about the next model of the Pixel", "what model is my phone",
        ).forEach { said ->
            val intent = Conductor.intent(said)
            assertTrue("$said -> $intent", intent !is Intent.Brain && intent != Intent.WhichBrain && intent != Intent.NextModel)
        }
    }
}
