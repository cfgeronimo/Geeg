package app.geeg.tools

import java.time.Clock
import java.time.LocalDate
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit
import java.util.Locale

/**
 * Things code does exactly so the phone model never reasons them out: date arithmetic, counting
 * letters and words, and a check of the sums in a written answer. Remove: delete this file, its
 * two tools in [wave1Tools], its rules in [ToolRules] and the [SelfCheck] line in AppContainer.
 */
class DateMath(private val clock: Clock) : Tool {
    override val name = "time.date_math"
    override val group = ToolGroup.TIME_MATH
    override val description = "The date a number of days, weeks, months or years before or after a date, or the weekday of a date."
    override val params = listOf(
        Param("date", Param.Type.TEXT, "the starting date, or today"),
        Param("amount", Param.Type.NUMBER, "how many; negative for before", required = false),
        Param("unit", Param.Type.TEXT, "days, weeks, months or years", required = false),
    )

    override suspend fun run(args: Map<String, String>): ToolResult {
        val today = LocalDate.now(clock)
        val from = args.getValue("date").trim().lowercase().let { if (it in NOW) today else Dates.parse(it, today) }
            ?: return ToolResult.failed("I couldn't read that date.")
        val amount = args["amount"]?.toDoubleOrNull()?.toLong() ?: 0L
        val unit = when (args["unit"].orEmpty().lowercase().trimEnd('s')) {
            "week" -> ChronoUnit.WEEKS
            "month" -> ChronoUnit.MONTHS
            "year" -> ChronoUnit.YEARS
            else -> ChronoUnit.DAYS
        }
        val day = from.plus(amount, unit)
        return ToolResult.done("That's ${day.format(SPOKEN)}.")
    }

    companion object {
        val NOW = setOf("today", "now", "")
        private val SPOKEN = DateTimeFormatter.ofPattern("EEEE, MMMM d, yyyy", Locale.US)
    }
}

object TextCount : Tool {
    override val name = "text.count"
    override val group = ToolGroup.TIME_MATH
    override val description = "Counts the letters or words in a text, or how often one letter is in it."
    override val params = listOf(
        Param("text", Param.Type.TEXT, "the word or text"),
        Param("what", Param.Type.TEXT, "letters, words, or the one letter to count"),
    )

    override suspend fun run(args: Map<String, String>): ToolResult {
        val text = args.getValue("text").trim().trim('"', '\'', '“', '”')
        val what = args.getValue("what").trim().lowercase()
        if (text.isEmpty()) return ToolResult.failed("There's nothing to count.")
        return ToolResult.done(
            when {
                what.startsWith("word") -> plural(text.split(Regex("""\s+""")).count { it.any(Char::isLetterOrDigit) }, "word")
                what.startsWith("letter") || what.startsWith("char") -> plural(text.count(Char::isLetterOrDigit), "letter")
                what.length == 1 -> {
                    val n = text.count { it.equals(what[0], ignoreCase = true) }
                    "\"$text\" has $n ${what.uppercase()}${if (n == 1) "" else "s"}."
                }
                else -> return ToolResult.failed("I can count letters, words, or one letter.")
            },
        )
    }

    private fun plural(n: Int, word: String) = "$n $word${if (n == 1) "" else "s"}."
}

/**
 * A short self-check before cfg reads an answer: every sum the model wrote ("12 x 7 = 74",
 * "15% of 80 is 14") is worked out again by [Calculator], and a wrong result is replaced.
 * Nothing else in the answer is touched.
 */
object SelfCheck {
    private const val NUM = """\d+(?:,\d{3})*(?:\.\d+)?"""
    private val SUM = Regex("""($NUM)\s*([+\-*/x×÷])\s*($NUM)\s*(=|equals|is)\s*\$?($NUM)""")
    private val PERCENT = Regex("""($NUM)\s*(?:%|percent) of \$?($NUM)\s*(=|equals|is)\s*\$?($NUM)""", RegexOption.IGNORE_CASE)

    /** [answer] with wrong results corrected, and how many were. */
    fun fix(answer: String): Pair<String, Int> {
        var fixed = 0
        fun check(m: MatchResult, expression: String, said: String): String {
            val right = Calculator.eval(expression) ?: return m.value
            val heard = said.replace(",", "").toDoubleOrNull() ?: return m.value
            // The model may round: two decimals of slack, or to the nearest whole number.
            if (kotlin.math.abs(right - heard) <= 0.011 || Math.round(right).toDouble() == heard || Math.round(right * 10) / 10.0 == heard) return m.value
            fixed++
            return m.value.dropLast(said.length) + Calculator.format(Math.round(right * 100) / 100.0)
        }
        val sums = SUM.replace(answer) { m ->
            val (a, op, b, _, said) = m.destructured
            // A date or a range ("12-16") is not a sum.
            if (op == "-" && !m.value.contains(" ")) m.value
            else check(m, "${a.replace(",", "")} ${op.replace("x", "*").replace("×", "*").replace("÷", "/")} ${b.replace(",", "")}", said)
        }
        val all = PERCENT.replace(sums) { m ->
            val (p, of, _, said) = m.destructured
            check(m, "${p.replace(",", "")} / 100 * ${of.replace(",", "")}", said)
        }
        return all to fixed
    }
}
