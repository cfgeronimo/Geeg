package app.geeg.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

/** The app's colours. Geeg is dark only. */
object GeegColors {
    val Background = Color(0xFF1F1E1D)
    val Surface = Color(0xFF262624)
    val Raised = Color(0xFF30302E)
    val Text = Color(0xFFF5F4EF)
    val MutedText = Color(0xFFA6A39A)
    val Clay = Color(0xFFD97757)
    val Hairline = Color(0xFF3D3C39)
    val Error = Color(0xFFF0958A)
}

/** Serif styles for the assistant's words; controls use the sans styles of the Material theme. */
object GeegText {
    val Assistant = TextStyle(
        fontFamily = FontFamily.Serif,
        fontSize = 17.sp,
        lineHeight = 26.sp,
    )
    val Greeting = TextStyle(
        fontFamily = FontFamily.Serif,
        fontWeight = FontWeight.Normal,
        fontSize = 28.sp,
        lineHeight = 36.sp,
    )
}

private val Colors = darkColorScheme(
    primary = GeegColors.Clay,
    onPrimary = GeegColors.Background,
    secondary = GeegColors.Clay,
    onSecondary = GeegColors.Background,
    background = GeegColors.Background,
    onBackground = GeegColors.Text,
    surface = GeegColors.Surface,
    onSurface = GeegColors.Text,
    surfaceVariant = GeegColors.Raised,
    onSurfaceVariant = GeegColors.MutedText,
    surfaceContainerLowest = GeegColors.Background,
    surfaceContainerLow = GeegColors.Surface,
    surfaceContainer = GeegColors.Raised,
    surfaceContainerHigh = GeegColors.Raised,
    surfaceContainerHighest = GeegColors.Raised,
    outline = GeegColors.MutedText,
    outlineVariant = GeegColors.Hairline,
    error = GeegColors.Error,
    onError = GeegColors.Background,
)

@Composable
fun GeegTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = Colors, typography = Typography(), content = content)
}
