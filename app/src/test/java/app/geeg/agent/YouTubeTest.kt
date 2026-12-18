package app.geeg.agent

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** cfg, Dec 18: "look up this video on YouTube" should find the best one and play it. */
class YouTubeTest {

    private fun video(id: String, title: String, channel: String, views: String?, length: String?, age: String? = "2 years ago", verified: Boolean = false) =
        """{"videoRenderer":{"videoId":"$id","title":{"runs":[{"text":"$title"}]},"ownerText":{"runs":[{"text":"$channel"}]}""" +
            (views?.let { ""","viewCountText":{"simpleText":"$it"}""" } ?: "") +
            (length?.let { ""","lengthText":{"simpleText":"$it"}""" } ?: "") +
            (age?.let { ""","publishedTimeText":{"simpleText":"$it"}""" } ?: "") +
            (if (verified) ""","ownerBadges":[{"metadataBadgeRenderer":{"style":"BADGE_STYLE_TYPE_VERIFIED"}}]""" else "") + "}}"

    private fun page(vararg items: String) =
        """<html><script nonce="x">var ytInitialData = {"contents":{"twoColumnSearchResultsRenderer":{"primaryContents":{"sectionListRenderer":{"contents":[{"itemSectionRenderer":{"contents":[""" +
            items.joinToString(",") + """]}}]}}}}};</script></html>"""

    @Test
    fun theResultsPageGivesEachVideoWithItsNumbers() {
        val html = page(
            video("Q9NqGd7464U", "How to Tie the Most Useful Knot in the World (Bowline)", "NightHawkInLight", "15,279,731 views", "1:18", "15 years ago"),
            video("abc123DEF45", "Bowline in 10 seconds", "Knot Master", "1.2M views", "0:14"),
            video("live0000001", "Knots LIVE", "Sailing TV", "312 watching", null, null),
        )
        val videos = YouTubeResults.parse(html)
        assertEquals(3, videos.size)
        assertEquals(YouTubeVideo("Q9NqGd7464U", "How to Tie the Most Useful Knot in the World (Bowline)", "NightHawkInLight", 15_279_731, 78, "15 years ago", false), videos[0])
        assertEquals(1_200_000L, videos[1].views)
        assertEquals(14, videos[1].seconds)
        assertNull(videos[2].seconds)
    }

    @Test
    fun aPageWithoutResultsGivesNone() {
        assertTrue(YouTubeResults.parse("<html>Before you continue to YouTube</html>").isEmpty())
        assertTrue(YouTubeResults.parse("var ytInitialData = {broken").isEmpty())
    }

    @Test
    fun theBestVideoIsOnTopicWellWatchedAndNotAShortOrALiveStream() {
        val videos = YouTubeResults.parse(
            page(
                video("short000001", "bowline knot #shorts", "Clips", "9,000,000 views", "0:21"),
                video("live0000001", "How to tie a bowline knot LIVE", "Sailing TV", "312 watching", null, null),
                video("offtopic001", "Ten knots you will never need", "Rope Guy", "5,000,000 views", "12:40"),
                video("good0000001", "How to Tie a Bowline Knot", "The Bear Essentials", "813,110 views", "3:40", verified = true),
                video("good0000002", "How to tie a bowline knot quickly", "Small Channel", "1,204 views", "2:10"),
            ),
        )
        assertEquals("good0000001", YouTubePick.best("how to tie a bowline knot", videos)?.id)
    }

    @Test
    fun whenNothingElseIsThereTheFirstResultIsTaken() {
        val videos = YouTubeResults.parse(page(video("only0000001", "Something else entirely", "Someone", "12 views", "0:30")))
        assertEquals("only0000001", YouTubePick.best("how to tie a bowline knot", videos)?.id)
        assertNull(YouTubePick.best("anything", emptyList()))
    }

    @Test
    fun whatToFindIsReadFromTheRequest() {
        mapOf(
            "look up how to tie a bowline on youtube" to "how to tie a bowline",
            "Look up \"lofi hip hop radio\" on YouTube." to "lofi hip hop radio",
            "play the new MKBHD video on youtube" to "the new MKBHD video",
            "youtube how to change a tire" to "how to change a tire",
            "search youtube for sourdough starter" to "sourdough starter",
            "find me a video about fixing a leaky tap" to "fixing a leaky tap",
            "pull up that video of the cat playing piano" to "the cat playing piano",
            "i want to watch a video on rust lifetimes" to "rust lifetimes",
            "open youtube and search for lofi beats" to "lofi beats",
            "go on YouTube and look up how to fix a flat" to "how to fix a flat",
            "open yt and play the new MKBHD video" to "the new MKBHD video",
        ).forEach { (said, query) -> assertEquals(said, query, YouTubeAsk.query(said)) }
        // Films and shows belong to the media server; plain questions to the model.
        listOf("play a movie", "put on the next episode", "what is youtube", "open youtube", "play some music").forEach { assertNull(it, YouTubeAsk.query(it)) }
    }
}
