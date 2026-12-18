package app.geeg.agent

import org.junit.Assert.assertEquals
import org.junit.Test

class PagesTest {

    @Test
    fun theReadersTextKeepsTheWordsAndDropsLinkTargetsAndImages() {
        val reader = """
            Title: Bowline

            URL Source: https://en.wikipedia.org/wiki/Bowline

            Markdown Content:
            The **bowline** is an [ancient knot](https://en.wikipedia.org/wiki/Knot "Knot") used to form a loop.
            ![a rope](https://upload.example.org/rope.jpg)

            It is easy to untie.
        """.trimIndent()
        assertEquals("The **bowline** is an ancient knot used to form a loop.\n\nIt is easy to untie.", Pages.fromReader(reader))
    }

    @Test
    fun aPagesOwnHtmlLosesItsScriptsStylesAndTags() {
        val html = """<html><head><title>x</title><style>p{color:red}</style></head><body><nav>Home | Shop</nav>
            <h1>Moto G Power</h1><p>8&nbsp;GB of memory &amp; a big battery.</p><script>track()</script><p>199 dollars.</p></body></html>"""
        assertEquals("Moto G Power\n8 GB of memory & a big battery.\n199 dollars.", Pages.fromHtml(html))
    }
}
