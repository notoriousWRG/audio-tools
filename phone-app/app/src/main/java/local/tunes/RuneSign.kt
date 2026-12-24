package local.tunes

import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathMeasure
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/**
 * The loading and error sign (#111 on the web, `RL` in library.html), same wording rules (DESIGN.md): lower case, present tense,
 * what is happening; an error says what failed and the reason, never a code in the headline. The rune traces itself slowly
 * (Tok.MOTION_SLOW_MS); with system animations off it is drawn whole and still.
 */
@Composable
private fun RuneGlyph(size: Dp, animate: Boolean, struck: Boolean) {
    val reduce = rememberReduceMotion()
    val t = if (animate && !reduce) {
        rememberInfiniteTransition(label = "rune").animateFloat(
            0f, 1f, infiniteRepeatable(tween(Tok.MOTION_SLOW_MS, easing = LinearEasing), RepeatMode.Restart), label = "trace",
        ).value
    } else 1f
    val brush = AuroraBrush
    val dim = Dim
    Canvas(Modifier.size(size)) {
        val k = this.size.width / 96f
        fun poly(vararg p: Float) = Path().apply {
            moveTo(p[0] * k, p[1] * k); for (i in 2 until p.size step 2) lineTo(p[i] * k, p[i + 1] * k)
        }
        val st = Stroke(9f * k, cap = StrokeCap.Butt, join = StrokeJoin.Miter)
        // the logo's three strokes (design/icons.py LOGO_*), drawn one after another as t runs 0..1
        val parts = listOf(poly(35f, 16f, 35f, 78f), poly(35f, 20f, 63f, 36f, 35f, 52f), poly(35f, 52f, 63f, 78f))
        val lens = parts.map { PathMeasure().apply { setPath(it, false) }.length }
        var left = t * lens.sum()
        for ((i, p) in parts.withIndex()) {
            val take = left.coerceIn(0f, lens[i]); left -= take
            if (take <= 0f) continue
            val seg = Path()
            PathMeasure().apply { setPath(p, false) }.getSegment(0f, take, seg, true)
            drawPath(seg, brush, style = st)
        }
        if (struck) drawLine(dim, Offset(14f * k, 84f * k), Offset(82f * k, 12f * k), strokeWidth = 7f * k)
    }
}

/** A pane that is waiting. [n] of [of] shows "12 of 40" and a thin bar when the amount is known. */
@Composable
fun RuneBusy(message: String, n: Int? = null, of: Int? = null, modifier: Modifier = Modifier.fillMaxSize()) {
    Column(
        modifier.padding(Tok.S3.dp).semantics { liveRegion = LiveRegionMode.Polite },
        horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center,
    ) {
        RuneGlyph(48.dp, animate = true, struck = false)
        Spacer(Modifier.height(Tok.S2.dp))
        BasicText(message, style = TextStyle(androidx.compose.ui.graphics.Color.White, 15.sp, fontWeight = FontWeight.Light))
        if (n != null && of != null && of > 0) {
            BasicText("$n of $of", Modifier.padding(top = Tok.S1.dp), style = TextStyle(Dim, 13.sp))
            Box(Modifier.padding(top = Tok.S2.dp).fillMaxWidth(0.6f).height(3.dp).background(Theme.cur.track)) {
                Box(Modifier.fillMaxWidth((n.toFloat() / of).coerceIn(0f, 1f)).height(3.dp).background(AuroraBrush))
            }
        }
    }
}

/** A pane that failed: what could not be done, the reason in muted text, and **try again** when it can be retried. */
@Composable
fun RuneErr(message: String, hint: String? = null, onRetry: (() -> Unit)? = null, modifier: Modifier = Modifier.fillMaxSize()) {
    Column(
        modifier.padding(Tok.S3.dp).semantics { liveRegion = LiveRegionMode.Assertive },
        horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center,
    ) {
        RuneGlyph(48.dp, animate = false, struck = true)
        Spacer(Modifier.height(Tok.S2.dp))
        BasicText(message, style = TextStyle(androidx.compose.ui.graphics.Color.White, 15.sp, fontWeight = FontWeight.Light))
        if (hint != null) BasicText(hint, Modifier.padding(top = Tok.S1.dp), style = TextStyle(Dim, 13.sp))
        if (onRetry != null) BasicText(
            "try again",
            Modifier.padding(top = Tok.S3.dp).heightIn(min = 48.dp).widthIn(min = 48.dp).clickable(role = Role.Button) { onRetry() }
                .padding(horizontal = Tok.S3.dp, vertical = Tok.S3.dp),
            style = TextStyle(Accent, 17.sp),
        )
    }
}

/** A pane with nothing in it: why, and what to do next, in muted text, no decoration. Empty is not an error. */
@Composable
fun EmptyNote(text: String, modifier: Modifier = Modifier) {
    BasicText(text, modifier.fillMaxWidth().padding(Tok.S3.dp), style = TextStyle(Dim, 15.sp, fontWeight = FontWeight.Light))
}
