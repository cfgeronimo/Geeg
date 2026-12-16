package app.geeg.mind

import app.geeg.tools.MemoryNotes
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MemoryTest {

    @Test
    fun rulesSortWhatCfgSays() {
        assertEquals(MemoryCategory.PREFERENCE, MemoryText.categorize("I love spicy ramen"))
        assertEquals(MemoryCategory.EVENT, MemoryText.categorize("my sister's birthday is March 3"))
        assertEquals(MemoryCategory.PERSON, MemoryText.categorize("Mike is my brother"))
        assertEquals(MemoryCategory.SCRIPT, MemoryText.categorize("termux script to back up photos: rsync -a ~/DCIM laptop:"))
        assertEquals(MemoryCategory.DOC, MemoryText.categorize("how to reset the router: hold the button 10 s"))
        assertEquals(MemoryCategory.FACT, MemoryText.categorize("I work nights at the warehouse"))
        assertEquals(MemoryCategory.NOTE, MemoryText.categorize("parking spot B12"))
    }

    @Test
    fun notesAreFiledAndForgottenTogether() {
        val notes = MemoryNotes()
        val memory = MemoryItems()
        val filed = FiledNotes(notes, memory)
        val id = filed.add("I love spicy ramen", 1)
        assertEquals(MemoryCategory.PREFERENCE, memory.all().single().category)
        assertTrue(filed.delete(id))
        assertTrue(memory.all().isEmpty())
    }

    @Test
    fun searchRanksAndCountsUse() {
        val memory = MemoryItems()
        memory.add(MemoryCategory.NOTE, "ramen place on 5th closes at 9", 1)
        memory.add(MemoryCategory.PREFERENCE, "I love spicy ramen", 2)
        val hits = memory.search("where should we get ramen tonight")
        assertEquals("I love spicy ramen", hits.first().text)
        memory.used(hits.map { it.id })
        assertEquals(1, memory.all().first { it.category == MemoryCategory.PREFERENCE }.uses)
    }

    @Test
    fun mindAnswersFromSortedMemory() {
        val memory = MemoryItems()
        memory.add(MemoryCategory.FACT, "I work nights", 1)
        memory.add(MemoryCategory.SCRIPT, "termux backup script", 2)
        val mind = Mind(MemoryProjects(), null, { 10L }, memory)
        assertEquals("Here's what I know: I work nights.", mind.handle("What do you know about me?"))
        assertEquals("Your scripts: termux backup script.", mind.handle("show my scripts"))
        assertEquals("Saved as a doc.", mind.handle("save that as a doc", lastAnswer = "Hold reset for 10 seconds."))
        assertEquals("Hold reset for 10 seconds.", memory.list(MemoryCategory.DOC).single().text)
        assertEquals(null, mind.handle("show my notes")) // left to the notes tool
        val context = mind.context(listOf(app.geeg.providers.ChatMessage(app.geeg.providers.ChatMessage.Role.USER, "do I work nights this week")))!!
        assertTrue(context, context.contains("(fact) I work nights"))
    }

    @Test
    fun coreMemoryIsAboutCfgAndAlwaysGiven() {
        val memory = MemoryItems()
        memory.add(MemoryCategory.NOTE, "parking spot B12", 1)
        memory.add(MemoryCategory.PREFERENCE, "I love spicy ramen", 2)
        memory.add(MemoryCategory.FACT, "I work nights", 3)
        assertEquals(listOf("I work nights", "I love spicy ramen"), memory.core().map { it.text })
        val mind = Mind(MemoryProjects(), null, { 10L }, memory)
        val context = mind.context(listOf(app.geeg.providers.ChatMessage(app.geeg.providers.ChatMessage.Role.USER, "hey")))!!
        assertTrue(context, context.contains("About cfg: I work nights; I love spicy ramen"))
    }

    @Test
    fun instructionsAndLongTextsAreNeverAlwaysOn() {
        val memory = MemoryItems()
        memory.add(MemoryCategory.FACT, "After Task: Here is a workflow for thinking and memory storage after every task", 1)
        memory.add(MemoryCategory.PREFERENCE, "x".repeat(300), 2)
        memory.add(MemoryCategory.FACT, "I work nights", 3)
        assertEquals(listOf("I work nights"), memory.core().map { it.text })
        // Still there to be found when cfg asks.
        assertEquals(1, memory.search("workflow for thinking", 3).size)
    }

    @Test
    fun theStarterPackParsesAndAnswersWhoGeegIs() {
        val pack = Seed.parse(java.io.File("src/live/assets/mind/seed_v1.tsv").readText())
        assertTrue(pack.size >= 25)
        assertTrue(pack.any { it.first == MemoryCategory.SELF } && pack.any { it.first == MemoryCategory.DOC })
        assertEquals(emptyList<Pair<MemoryCategory, String>>(), Seed.parse("# comment\nNOPE\tx\nFACT\t\n"))

        val memory = MemoryItems()
        pack.forEach { (c, t) -> memory.add(c, t, 1) }
        val mind = Mind(MemoryProjects(), null, { 10L }, memory)
        assertTrue(mind.handle("who are you")!!.startsWith("I'm Geeg"))
        val context = mind.context(listOf(app.geeg.providers.ChatMessage(app.geeg.providers.ChatMessage.Role.USER, "how do I learn something new fast")))!!
        assertTrue(context, context.contains("(doc) Learning something new"))
        assertTrue(context, context.contains("About cfg:"))
    }

    @Test
    fun packTwoAndThePlaybookCoverThinking() {
        val pack = Seed.parse(java.io.File("src/live/assets/mind/seed_v2.tsv").readText())
        assertEquals(7, pack.size)
        assertTrue(pack.all { it.first == MemoryCategory.DOC })
        assertTrue(Playbook.sectionFor("what's 15 percent of 80")!!.startsWith("Numbers"))
        assertTrue(Playbook.sectionFor("why is the sky blue")!!.startsWith("Why/how"))
        assertTrue(Playbook.sectionFor("research the best NAS for media")!!.startsWith("Research"))
        assertTrue(Playbook.sectionFor("compare the pixel and the oneplus")!!.startsWith("Comparing"))
    }

    @Test
    fun projectFilesAndLinksForTheChat() {
        val mind = Mind(MemoryProjects(), null, { 1L }, MemoryItems(), files = { listOf("plan v2.pdf", "photo.jpg") })
        mind.handle("start a project called garage shelves")
        assertEquals(
            "Garage shelves has 2 files: [plan v2.pdf](geeg://file/1/plan%20v2.pdf), [photo.jpg](geeg://file/1/photo.jpg).",
            mind.handle("show the files for garage shelves"),
        )
        assertTrue(mind.handle("open garage shelves files")!!.startsWith("Garage shelves has 2 files"))
        assertEquals("[Open Garage shelves](geeg://project/1)", mind.linkFor("Back on Garage shelves."))
        assertEquals(null, mind.linkFor("It's sunny."))
    }

    @Test
    fun aNewerMatchComesBeforeAnOlderMoreUsedOne() {
        val store = MemoryItems()
        val old = store.add(MemoryCategory.FACT, "my favourite coffee place is Alpha Roasters", 1_000)
        store.used(listOf(old)); store.used(listOf(old)); store.used(listOf(old))
        store.add(MemoryCategory.FACT, "my favourite coffee place is Bravo Beans", 2_000)
        assertEquals("my favourite coffee place is Bravo Beans", store.search("what is my favourite coffee place", 1).single().text)
    }

    @Test
    fun anEditGetsANewDateAndTheSourceIsKept() {
        val memory = MemoryItems()
        var clock = 100L
        memory.now = { clock }
        val a = memory.add(MemoryCategory.FACT, "my favourite coffee place is Alpha", 10)
        memory.add(MemoryCategory.FACT, "my favourite coffee place might be Beta", 20)
        assertEquals(10L, memory.all().first { it.id == a }.updated)
        // cfg corrects the older item: it keeps its first date, gets a new edit date and now ranks first.
        clock = 500L
        memory.update(a, MemoryCategory.FACT, "my favourite coffee place is Gamma")
        val edited = memory.all().first { it.id == a }
        assertEquals(10L, edited.at)
        assertEquals(500L, edited.updated)
        assertEquals("my favourite coffee place is Gamma", memory.search("favourite coffee place", 1).single().text)

        val lesson = memory.addFrom(MemoryItem.SOURCE_GEEG, MemoryCategory.LESSON, "weather lookups fail offline; say so early", 30)
        assertFalse(memory.all().first { it.id == lesson }.fromCfg)
        assertTrue(edited.fromCfg)
        // The model is told which is which.
        val mind = Mind(MemoryProjects(), null, { 10L }, memory)
        val context = mind.context(listOf(app.geeg.providers.ChatMessage(app.geeg.providers.ChatMessage.Role.USER, "weather lookups and my favourite coffee place")))!!
        assertTrue(context, context.contains("What cfg told you before: (fact) my favourite coffee place is Gamma"))
        assertTrue(context, context.contains("What you noted yourself (less sure than cfg's own words): (lesson) weather lookups fail offline"))
    }

    @Test
    fun theLaptopsUseCountsAreAdded() {
        val memory = MemoryItems()
        val id = memory.add(MemoryCategory.LESSON, "say so early", 1)
        memory.addUses(mapOf(id to 3, 999L to 2))
        assertEquals(3, memory.all().single().uses)
    }
}
