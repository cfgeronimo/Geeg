package app.geeg.ui.dot

import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.Dp
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.sin

/** The colours of the conductor's screen: black, with one accent that is Geegee's own. */
object DotColors {
    val Background = Color(0xFF000000)
    val Bubble = Color(0xFF212121)
    val Raised = Color(0xFF1C1C1E)
    val Card = Color(0xFF141416)
    val Text = Color(0xFFECECEC)
    val Muted = Color(0xFF8E8E93)
    val Hairline = Color(0xFF2C2C2E)
    val Danger = Color(0xFFFF453A)
    val Amber = Color(0xFFFFCC37)
    val Ink = Color(0xFF0B0B0C)

    /** The accents cfg can give Geegee; the first is where it starts. */
    val Accents = listOf(
        Color(0xFF00AEFF), Color(0xFF15B79E), Color(0xFFF672AB), Color(0xFFD96BDB), Color(0xFFB8D646), Color(0xFFD97757),
    )
    val AccentNames = listOf("Blue", "Teal", "Pink", "Magenta", "Lime", "Clay")

    fun accent(index: Int): Color = Accents[index.mod(Accents.size)]

    /** Text that reads on [accent]: white, or ink on the light ones. */
    fun onAccent(accent: Color): Color {
        val luminance = 0.299f * accent.red + 0.587f * accent.green + 0.114f * accent.blue
        return if (luminance > 0.7f) Ink else Color.White
    }
}

/**
 * Geegee itself: a round face in its accent colour that is never quite still. It breathes when
 * idle, leans in while listening, looks about while thinking, bounces with its own voice, and
 * carries one small moon for each job the laptop is working on. The eyes blink on their own.
 */
@Composable
fun DotAvatar(mood: DotThread.Mood, accent: Color, size: Dp, modifier: Modifier = Modifier, jobs: Int = 0) {
    val clock = rememberInfiniteTransition(label = "dot")
    // One slow turn every eight seconds drives the breathing, the glance and the moons; a quick one the voice.
    val slow by clock.animateFloat(0f, 1f, infiniteRepeatable(tween(8_000, easing = LinearEasing)), label = "slow")
    val quick by clock.animateFloat(0f, 1f, infiniteRepeatable(tween(520, easing = LinearEasing), RepeatMode.Restart), label = "quick")
    val blink by clock.animateFloat(0f, 1f, infiniteRepeatable(tween(4_300, easing = LinearEasing)), label = "blink")
    val lean by animateFloatAsState(if (mood == DotThread.Mood.LISTENING) 1f else 0f, spring(dampingRatio = 0.5f, stiffness = 180f), label = "lean")
    val talk by animateFloatAsState(if (mood == DotThread.Mood.SPEAKING) 1f else 0f, tween(180), label = "talk")
    val think by animateFloatAsState(if (mood == DotThread.Mood.THINKING) 1f else 0f, tween(260), label = "think")
    val tint by animateFloatAsState(
        when (mood) {
            DotThread.Mood.ASKING -> 1f
            DotThread.Mood.TROUBLE -> -1f
            else -> 0f
        },
        tween(300), label = "tint",
    )
    val body = when {
        tint > 0f -> lerp(accent, DotColors.Amber, tint)
        tint < 0f -> lerp(accent, DotColors.Danger, -tint)
        else -> accent
    }
    val label = when (mood) {
        DotThread.Mood.IDLE -> "Geegee"
        DotThread.Mood.LISTENING -> "Geegee, listening"
        DotThread.Mood.THINKING -> "Geegee, thinking"
        DotThread.Mood.SPEAKING -> "Geegee, speaking"
        DotThread.Mood.WORKING -> "Geegee, working"
        DotThread.Mood.ASKING -> "Geegee, waiting for your yes"
        DotThread.Mood.TROUBLE -> "Geegee, something went wrong"
    }
    Canvas(modifier.size(size).semantics { contentDescription = label }) {
        val breathe = sin(slow * 2 * PI.toFloat() * 2f)          // two breaths per turn
        val bounce = sin(quick * 2 * PI.toFloat())
        val r = this.size.minDimension * 0.36f
        val centre = Offset(this.size.width / 2f, this.size.height / 2f + breathe * r * 0.03f)
        val squashY = 1f + talk * bounce * 0.07f + lean * 0.04f
        val squashX = 1f - talk * bounce * 0.05f + lean * 0.04f

        moons(jobs.coerceIn(0, 4), slow, centre, r, body)
        scale(squashX, squashY, centre) {
            // A soft light from the upper left makes the flat circle a ball.
            drawCircle(
                Brush.radialGradient(
                    listOf(lerp(body, Color.White, 0.42f), body, lerp(body, Color.Black, 0.22f)),
                    center = centre + Offset(-r * 0.35f, -r * 0.4f),
                    radius = r * 1.7f,
                ),
                r, centre,
            )
            eyes(centre, r, blink, think, slow, lean)
        }
        if (mood == DotThread.Mood.ASKING) {
            drawCircle(DotColors.Amber, r * 1.22f, centre, style = Stroke(r * 0.07f), alpha = 0.55f + 0.35f * breathe)
        }
    }
}

private fun DrawScope.eyes(centre: Offset, r: Float, blink: Float, think: Float, slow: Float, lean: Float) {
    // Closed for a moment near the end of each blink cycle.
    val open = if (blink > 0.955f) (1f - (1f - kotlin.math.abs(blink - 0.9775f) / 0.0225f)).coerceIn(0.08f, 1f) else 1f
    // Thinking: the eyes drift up and from side to side.
    val glanceX = think * sin(slow * 2 * PI.toFloat() * 3f) * r * 0.16f
    val glanceY = -think * r * 0.12f - lean * r * 0.03f
    val w = r * 0.13f * (1f + lean * 0.12f)
    val h = r * 0.22f * (1f + lean * 0.12f) * open
    for (side in listOf(-1f, 1f)) {
        val at = Offset(centre.x + side * r * 0.3f + glanceX, centre.y - r * 0.08f + glanceY)
        drawOval(DotColors.Ink, Offset(at.x - w, at.y - h), Size(w * 2, h * 2))
    }
}

/** One small moon per laptop job, going round slowly. */
private fun DrawScope.moons(count: Int, slow: Float, centre: Offset, r: Float, colour: Color) {
    if (count == 0) return
    val orbit = r * 1.28f
    repeat(count) { i ->
        val angle = slow * 2 * PI.toFloat() + i * (2 * PI.toFloat() / count)
        drawCircle(lerp(colour, Color.White, 0.35f), r * 0.1f, Offset(centre.x + cos(angle) * orbit, centre.y + sin(angle) * orbit * 0.92f))
    }
}
