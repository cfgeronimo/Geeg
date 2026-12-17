package app.geeg.tools

import kotlin.math.pow
import kotlin.math.sqrt

/**
 * Exact maths in code, never in the model: + - * / ^ %, brackets, and spoken words ("5 plus 3",
 * "20 percent of 80", "square root of 16", "3 squared"). Unit conversion for common units.
 */
object Calculator {

    fun eval(spoken: String): Double? = runCatching { Parser(normalise(spoken)).parse() }.getOrNull()?.takeIf { it.isFinite() }

    fun format(x: Double): String =
        if (x == Math.rint(x) && kotlin.math.abs(x) < 1e15) x.toLong().toString()
        else "%.6f".format(java.util.Locale.ROOT, x).trimEnd('0').trimEnd('.')

    internal fun normalise(s: String): String {
        var t = s.lowercase()
            .replace(Regex("""(\d),(\d{3})"""), "$1$2")
            .replace("×", "*").replace("÷", "/")
            .replace(Regex("""(\d)\s*x\s*(\d)"""), "$1*$2")
        t = t.replace(Regex("""square root of\s*([\d.]+)"""), "sqrt($1)")
            .replace(Regex("""([\d.]+)\s*percent of\s*([\d.]+)"""), "($1/100*$2)")
            .replace(Regex("""([\d.]+)\s*% of\s*([\d.]+)"""), "($1/100*$2)")
            .replace(Regex("""([\d.]+)\s*squared"""), "($1^2)")
            .replace(Regex("""([\d.]+)\s*cubed"""), "($1^3)")
            .replace("divided by", "/").replace("multiplied by", "*").replace("times", "*")
            .replace("plus", "+").replace("minus", "-").replace("to the power of", "^")
            .replace(Regex("""\b(what is|whats|what's|calculate|compute|equals|is)\b"""), "")
            .replace("?", "")
        return t.trim()
    }

    private class Parser(val s: String) {
        var i = 0
        fun parse(): Double {
            val v = expr()
            skip()
            require(i == s.length) { "junk at $i" }
            return v
        }
        fun skip() { while (i < s.length && s[i] == ' ') i++ }
        fun eat(c: Char): Boolean { skip(); if (i < s.length && s[i] == c) { i++; return true }; return false }
        fun expr(): Double {
            var v = term()
            while (true) v = when { eat('+') -> v + term(); eat('-') -> v - term(); else -> return v }
        }
        fun term(): Double {
            var v = power()
            while (true) v = when { eat('*') -> v * power(); eat('/') -> v / power(); eat('%') -> v % power(); else -> return v }
        }
        fun power(): Double {
            val b = unary()
            return if (eat('^')) b.pow(power()) else b
        }
        fun unary(): Double = if (eat('-')) -unary() else if (eat('+')) unary() else atom()
        fun atom(): Double {
            skip()
            if (s.startsWith("sqrt", i)) { i += 4; require(eat('(')); val v = expr(); require(eat(')')); return sqrt(v) }
            if (eat('(')) { val v = expr(); require(eat(')')); return v }
            val st = i
            while (i < s.length && (s[i].isDigit() || s[i] == '.')) i++
            require(i > st) { "number expected at $st" }
            return s.substring(st, i).toDouble()
        }
    }

    // --- units ---

    private val length = mapOf("m" to 1.0, "meter" to 1.0, "meters" to 1.0, "km" to 1000.0, "kilometers" to 1000.0, "cm" to 0.01,
        "mm" to 0.001, "mi" to 1609.344, "mile" to 1609.344, "miles" to 1609.344, "ft" to 0.3048, "foot" to 0.3048, "feet" to 0.3048,
        "in" to 0.0254, "inch" to 0.0254, "inches" to 0.0254, "yd" to 0.9144, "yard" to 0.9144, "yards" to 0.9144)
    private val mass = mapOf("kg" to 1.0, "kilo" to 1.0, "kilos" to 1.0, "kilograms" to 1.0, "g" to 0.001, "grams" to 0.001,
        "lb" to 0.45359237, "lbs" to 0.45359237, "pound" to 0.45359237, "pounds" to 0.45359237, "oz" to 0.028349523125, "ounces" to 0.028349523125)
    private val volume = mapOf("l" to 1.0, "liter" to 1.0, "liters" to 1.0, "litre" to 1.0, "litres" to 1.0, "ml" to 0.001,
        "gal" to 3.785411784, "gallon" to 3.785411784, "gallons" to 3.785411784, "cup" to 0.2365882365, "cups" to 0.2365882365,
        "floz" to 0.0295735295625)
    private val speed = mapOf("mph" to 0.44704, "kph" to 0.2777777778, "kmh" to 0.2777777778, "mps" to 1.0)
    private val tables = listOf(length, mass, volume, speed)
    private val temps = setOf("c", "f", "k", "°c", "°f", "celsius", "fahrenheit", "kelvin")

    fun convert(value: Double, from: String, to: String): Double? {
        val f = from.lowercase().trim()
        val t = to.lowercase().trim()
        if (f in temps && t in temps) {
            val c = when (f.trimStart('°').first()) { 'c' -> value; 'f' -> (value - 32) * 5 / 9; else -> value - 273.15 }
            return when (t.trimStart('°').first()) { 'c' -> c; 'f' -> c * 9 / 5 + 32; else -> c + 273.15 }
        }
        val table = tables.firstOrNull { f in it && t in it } ?: return null
        return value * table.getValue(f) / table.getValue(t)
    }
}
