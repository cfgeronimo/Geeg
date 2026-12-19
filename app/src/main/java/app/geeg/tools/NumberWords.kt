package app.geeg.tools

/**
 * Speech recognisers often write a time or a length in words ("wake me up at six thirty"). This writes those
 * number words as digits ("6:30") so the alarm and timer rules can read them exactly as they read typed digits:
 * a bare hour, am/pm and the units mean the same as before. Only the time rules see the result, so an ordinary
 * sentence with a number word in it ("play one more song") is left as it was.
 */
object NumberWords {
    private val SMALL = listOf(
        "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
        "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
    )
    private val TENS = mapOf("twenty" to 20, "thirty" to 30, "forty" to 40, "fifty" to 50, "sixty" to 60, "seventy" to 70, "eighty" to 80, "ninety" to 90)
    private val UNIT = Regex("""^(seconds?|secs?|minutes?|mins?|hours?|hrs?)$""")

    private val HALF_OF = Regex("""\bhalf (an hour|a minute)\b""", RegexOption.IGNORE_CASE)
    private val QUARTER_HOUR = Regex("""\b(?:a )?quarter (?:of an )?hour\b""", RegexOption.IGNORE_CASE)
    private val AND_A_HALF = Regex("""\b(\d+)(?: and a half (hours?|hrs?|minutes?|mins?)| (hours?|hrs?|minutes?|mins?) and a half)\b""", RegexOption.IGNORE_CASE)

    /**
     * "six thirty" -> "6:30", "six oh five" -> "6:05", "quarter past eight" -> "8:15", "half past six" -> "6:30",
     * "quarter to nine" -> "8:45", "twenty five minutes" -> "25 minutes", "an hour" -> "1 hour".
     * Halves and quarters of a length become whole numbers in the next unit down, as a timer counts in whole
     * seconds: "half an hour" -> "30 minutes", "2 and a half minutes" -> "150 seconds", "an hour and a half" -> "90 minutes".
     * Other words are kept as they are.
     */
    fun digits(text: String): String {
        val parts = text
            .replace(HALF_OF) { if (it.groupValues[1].lowercase() == "an hour") "30 minutes" else "30 seconds" }
            .replace(QUARTER_HOUR, "15 minutes")
        return numbers(parts).replace(AND_A_HALF) {
            val unit = it.groupValues[2].ifEmpty { it.groupValues[3] }.lowercase()
            val n = it.groupValues[1].toLong() * 60 + 30
            if (unit.startsWith("h")) "$n minutes" else "$n seconds"
        }
    }

    private fun numbers(text: String): String {
        // "twenty-five" is written both ways
        val words = text.replace(Regex("""(?<=[a-z])-(?=[a-z])""", RegexOption.IGNORE_CASE), " ").split(' ')
        val low = words.map { it.lowercase() }
        val out = ArrayList<String>()
        var i = 0
        while (i < words.size) {
            // "a quarter past eight": the "a" goes with the quarter
            val q = if (low[i] == "a" && low.getOrNull(i + 1) == "quarter") i + 1 else i
            val clock = quarter(low, q)
            if (clock != null) {
                out += clock.first
                i = clock.second
                continue
            }
            // "an hour", "a minute"
            if ((low[i] == "a" || low[i] == "an") && low.getOrNull(i + 1)?.let(UNIT::matches) == true) {
                out += "1"
                i++
                continue
            }
            val n = number(low, i)
            if (n == null) {
                out += words[i]
                i++
                continue
            }
            var next = n.second
            var said = n.first.toString()
            if (n.first in 0..23) {
                val oh = low.getOrNull(next)
                val minute = number(low, next)
                if ((oh == "oh" || oh == "o") && number(low, next + 1)?.first in 1..9) {
                    // "six oh five"
                    val m = number(low, next + 1)!!
                    said = "${n.first}:0${m.first}"
                    next = m.second
                } else if (minute != null && minute.first in 10..59) {
                    // "six thirty", "ten fifteen", "six forty five"
                    said = "${n.first}:${minute.first}"
                    next = minute.second
                }
            }
            out += said
            i = next
        }
        return out.joinToString(" ")
    }

    /** "quarter past eight" / "half past six" / "quarter to nine" from word [i]: the clock time and the word after it. */
    private fun quarter(low: List<String>, i: Int): Pair<String, Int>? {
        val part = low.getOrNull(i)
        if (part != "quarter" && part != "half") return null
        val h = number(low, i + 2) ?: return null
        if (h.first !in 0..23) return null
        // a quarter to one is 12:45 (with or without am/pm, as "12:45" is)
        val before = when (h.first) { 0 -> 23; 1 -> 12; else -> h.first - 1 }
        return when (low.getOrNull(i + 1)) {
            "past", "after" -> "${h.first}:${if (part == "quarter") 15 else 30}" to h.second
            // "half to" isn't said
            "to", "till" -> if (part == "quarter") "$before:45" to h.second else null
            else -> null
        }
    }

    /** The number spelled from word [i] ("seven", "twenty", "twenty five") and the word after it, or null. */
    private fun number(low: List<String>, i: Int): Pair<Int, Int>? {
        val w = low.getOrNull(i) ?: return null
        val small = SMALL.indexOf(w)
        if (small >= 0) return small to i + 1
        val tens = TENS[w] ?: return null
        val unit = SMALL.indexOf(low.getOrNull(i + 1) ?: "")
        return if (unit in 1..9) tens + unit to i + 2 else tens to i + 1
    }
}
