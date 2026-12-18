package app.geeg.tools

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.double
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.net.URLDecoder
import java.net.URLEncoder

/** DuckDuckGo's plain HTML results page, read without a browser. No key, no account. */
object WebSearch {
    data class Hit(val title: String, val url: String, val snippet: String)

    /**
     * DuckDuckGo's "lite" page. Its "html" page answers a program with a bot check since Dec 2026
     * (HTTP 202 and no results), which left every search empty.
     */
    fun url(query: String) = "https://lite.duckduckgo.com/lite/?q=" + URLEncoder.encode(query, "UTF-8")

    // The "html" page's layout, still read in case it is what comes back.
    private val link = Regex("""<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>""", RegexOption.DOT_MATCHES_ALL)
    private val snippet = Regex("""class="result__snippet"[^>]*>(.*?)</a>""", RegexOption.DOT_MATCHES_ALL)

    // The "lite" page: <a href="…" class='result-link'>title</a>, then <td class='result-snippet'>…</td>.
    private val liteLink = Regex("""<a[^>]+href="([^"]+)"[^>]*class=['"]result-link['"][^>]*>(.*?)</a>""", RegexOption.DOT_MATCHES_ALL)
    private val liteSnippet = Regex("""class=['"]result-snippet['"][^>]*>(.*?)</td>""", RegexOption.DOT_MATCHES_ALL)

    fun parse(html: String, limit: Int = 3): List<Hit> =
        hits(html, link, snippet, limit).ifEmpty { hits(html, liteLink, liteSnippet, limit) }

    private fun hits(html: String, link: Regex, snippet: Regex, limit: Int): List<Hit> {
        val links = link.findAll(html).toList()
        return links.mapIndexedNotNull { i, m ->
            val url = realUrl(unescape(m.groupValues[1])) ?: return@mapIndexedNotNull null
            // Ads ("y.js") and the search page's own links ("more info" under an ad) are not results.
            if (OWN.containsMatchIn(url)) return@mapIndexedNotNull null
            val blockEnd = links.getOrNull(i + 1)?.range?.first ?: html.length
            val snip = snippet.find(html.substring(m.range.last + 1, blockEnd))?.groupValues?.get(1).orEmpty()
            Hit(text(m.groupValues[2]), url, text(snip))
        }.distinctBy { it.url }.take(limit)
    }

    private val OWN = Regex("""^https?://(?:[\w-]+\.)?duckduckgo\.com/""")

    /** DuckDuckGo wraps links as //duckduckgo.com/l/?uddg=<real url>. */
    private fun realUrl(href: String): String? {
        val u = Regex("""[?&]uddg=([^&]+)""").find(href)?.groupValues?.get(1)?.let { URLDecoder.decode(it, "UTF-8") }
            ?: href.let { if (it.startsWith("//")) "https:$it" else it }
        return u.takeIf { it.startsWith("https://") || it.startsWith("http://") }
    }

    fun text(html: String) = unescape(html.replace(Regex("""<[^>]+>"""), "")).replace(Regex("""\s+"""), " ").trim()

    fun unescape(s: String) = s.replace("&amp;", "&").replace("&quot;", "\"").replace("&#x27;", "'").replace("&#39;", "'")
        .replace("&lt;", "<").replace("&gt;", ">").replace("&nbsp;", " ")
}

/** Open-Meteo: free, no key. Geocoding for a named place, then the forecast. */
object Weather {
    data class Now(val tempF: Int, val code: Int, val highF: Int, val lowF: Int, val rainChance: Int, val tomorrowHighF: Int?, val tomorrowLowF: Int?, val tomorrowCode: Int?)

    fun geocodeUrl(name: String) = "https://geocoding-api.open-meteo.com/v1/search?count=1&name=" + URLEncoder.encode(name, "UTF-8")

    fun forecastUrl(p: Place) = "https://api.open-meteo.com/v1/forecast?latitude=${p.lat}&longitude=${p.lon}" +
        "&current=temperature_2m,weather_code&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code" +
        "&temperature_unit=fahrenheit&timezone=auto&forecast_days=2"

    fun parsePlace(json: String): Place? = runCatching {
        val r = Json.parseToJsonElement(json).jsonObject["results"]!!.jsonArray[0].jsonObject
        Place(r["name"]!!.jsonPrimitive.content, r["latitude"]!!.jsonPrimitive.double, r["longitude"]!!.jsonPrimitive.double)
    }.getOrNull()

    fun parse(json: String): Now? = runCatching {
        val o = Json.parseToJsonElement(json).jsonObject
        val cur = o["current"]!!.jsonObject
        val d = o["daily"]!!.jsonObject
        fun arr(k: String) = d[k] as JsonArray
        fun at(k: String, i: Int) = arr(k).getOrNull(i)?.jsonPrimitive?.content?.toDoubleOrNull()
        Now(
            tempF = Math.round(cur["temperature_2m"]!!.jsonPrimitive.double).toInt(),
            code = cur["weather_code"]!!.jsonPrimitive.int,
            highF = Math.round(at("temperature_2m_max", 0)!!).toInt(),
            lowF = Math.round(at("temperature_2m_min", 0)!!).toInt(),
            rainChance = at("precipitation_probability_max", 0)?.toInt() ?: 0,
            tomorrowHighF = at("temperature_2m_max", 1)?.let { Math.round(it).toInt() },
            tomorrowLowF = at("temperature_2m_min", 1)?.let { Math.round(it).toInt() },
            tomorrowCode = at("weather_code", 1)?.toInt(),
        )
    }.getOrNull()

    /** WMO weather codes in plain words. */
    fun words(code: Int): String = when (code) {
        0 -> "clear"
        1, 2 -> "partly cloudy"
        3 -> "cloudy"
        45, 48 -> "foggy"
        in 51..57 -> "drizzly"
        in 61..67, in 80..82 -> "rainy"
        in 71..77, 85, 86 -> "snowy"
        in 95..99 -> "stormy"
        else -> "mixed"
    }
}

/** Matches a spoken name to contacts: exact, first name, then close spelling. Never guesses between two. */
object ContactMatcher {
    fun find(spoken: String, contacts: List<Contact>, nicknames: Map<String, String> = emptyMap()): List<Contact> {
        val q = AppMatcher.norm(spoken)
        nicknames[q]?.let { real -> contacts.filter { AppMatcher.norm(it.name) == AppMatcher.norm(real) }.takeIf { it.isNotEmpty() }?.let { return it } }
        contacts.filter { AppMatcher.norm(it.name) == q }.takeIf { it.isNotEmpty() }?.let { return it }
        contacts.filter { AppMatcher.norm(it.name).split(' ').first() == q }.takeIf { it.isNotEmpty() }?.let { return it }
        contacts.filter { c -> q.split(' ').all { it in AppMatcher.norm(c.name) } }.takeIf { it.isNotEmpty() }?.let { return it }
        val best = contacts.map { it to AppMatcher.distance(AppMatcher.norm(it.name), q) }.minByOrNull { it.second } ?: return emptyList()
        return if (best.second <= maxOf(1, q.length / 4)) listOf(best.first) else emptyList()
    }
}
