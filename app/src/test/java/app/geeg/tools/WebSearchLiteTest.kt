package app.geeg.tools

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Dec 18: DuckDuckGo's "html" page answers a program with a bot check (HTTP 202, no results), so
 * every web search came back empty. Its "lite" page still answers; its results are laid out differently.
 */
class WebSearchLiteTest {

    private val lite = """
        <table>
          <tr><td valign="top">1.&nbsp;</td>
            <td><a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.animatedknots.com%2Fbowline%2Dknot&amp;rut=43f3" class='result-link'>Bowline Knot | How to tie a Bowline Knot</a></td></tr>
          <tr><td>&nbsp;&nbsp;&nbsp;</td>
            <td class='result-snippet'>
              Learn <b>how</b> <b>to</b> <b>tie</b> a <b>bowline</b> using step-by-step animations. It can be untied easily in a rope&#x27;s end.
            </td></tr>
          <tr><td>&nbsp;&nbsp;&nbsp;</td><td><span class='link-text'>www.animatedknots.com/bowline-knot</span></td></tr>
          <tr><td valign="top">2.&nbsp;</td>
            <td><a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fen.wikipedia.org%2Fwiki%2FBowline&amp;rut=99aa" class='result-link'>Bowline - Wikipedia</a></td></tr>
          <tr><td>&nbsp;&nbsp;&nbsp;</td>
            <td class='result-snippet'>The bowline is an ancient and simple knot used to form a fixed loop.</td></tr>
        </table>
    """.trimIndent()

    @Test
    fun theSearchAsksThePageThatStillAnswers() {
        assertEquals("https://lite.duckduckgo.com/lite/?q=bowline+knot", WebSearch.url("bowline knot"))
    }

    @Test
    fun theLitePagesResultsAreRead() {
        val hits = WebSearch.parse(lite)
        assertEquals(2, hits.size)
        assertEquals(
            WebSearch.Hit(
                "Bowline Knot | How to tie a Bowline Knot",
                "https://www.animatedknots.com/bowline-knot",
                "Learn how to tie a bowline using step-by-step animations. It can be untied easily in a rope's end.",
            ),
            hits[0],
        )
        assertEquals("https://en.wikipedia.org/wiki/Bowline", hits[1].url)
        assertEquals(1, WebSearch.parse(lite, limit = 1).size)
    }

    @Test
    fun theSearchPagesOwnLinksAndAdsAreNotResults() {
        // N30, Dec 18: a research job listed "more info — duckduckgo.com/duckduckgo-help-pages/…ads-by-microsoft…" as its first source.
        val html = """<a rel="nofollow" href="https://duckduckgo.com/duckduckgo-help-pages/company/ads-by-microsoft-on-duckduckgo-private-search/" class='result-link'>more info</a>
            <a rel="nofollow" href="//duckduckgo.com/y.js?ad_domain=shop.example.com&amp;u3=x" class='result-link'>Buy phones cheap</a>
            <a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.wired.com%2Fstory%2Fbest-cheap-phones%2F&amp;rut=1" class='result-link'>7 Best Cheap Phones</a>"""
        assertEquals(listOf("https://www.wired.com/story/best-cheap-phones/"), WebSearch.parse(html, limit = 5).map { it.url })
    }

    @Test
    fun theOlderPagesResultsAreStillRead() {
        val html = """<a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa">Example A</a>
            <a class="result__snippet" href="x">Snippet A</a>"""
        assertEquals(listOf(WebSearch.Hit("Example A", "https://example.com/a", "Snippet A")), WebSearch.parse(html))
        assertTrue(WebSearch.parse("<html>Unfortunately, bots use DuckDuckGo too.</html>").isEmpty())
    }
}
