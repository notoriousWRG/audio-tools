package local.tunes

import android.content.Context
import android.net.Uri
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectVerticalDragGestures
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.Canvas
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

// Aurora borealis: green, teal and violet over a deep midnight sky.
val Accent = Color(0xFF3EF2A6)
val AuroraTeal = Color(0xFF22D3EE)
val AuroraViolet = Color(0xFF9B8CFF)
val Heart = Color(0xFFFF7AC0)
val Bg = Color(0xFF060A12)
val Dim = Color(0xFF8E9AAA)
val Faint = Color(0xFF14202B)
val AuroraBrush = Brush.horizontalGradient(listOf(Accent, AuroraTeal, AuroraViolet))

/** Headings use res/font/head.ttf when it exists (drop a font file there and rebuild), else the system font. */
var HeadFamily: FontFamily = FontFamily.Default

fun letterOf(s: String): Char {
    val c = s.firstOrNull { it.isLetterOrDigit() }?.uppercaseChar() ?: return '#'
    return if (c.isLetter()) c else '#'
}

/** Slim A-Z strip on the right edge: tap or drag to jump. */
@Composable
fun LetterStrip(letters: List<Char>, modifier: Modifier = Modifier, onPick: (Char) -> Unit) {
    if (letters.size < 2) return
    var h by remember { mutableStateOf(1) }
    fun pick(y: Float) = onPick(letters[((y / h) * letters.size).toInt().coerceIn(0, letters.size - 1)])
    Column(
        modifier.fillMaxHeight().width(22.dp).onSizeChanged { h = it.height.coerceAtLeast(1) }
            .pointerInput(letters) { detectTapGestures { pick(it.y) } }
            .pointerInput(letters) { detectVerticalDragGestures(onDragStart = { pick(it.y) }) { c, _ -> pick(c.position.y) } },
        verticalArrangement = Arrangement.SpaceEvenly, horizontalAlignment = Alignment.CenterHorizontally,
    ) { for (c in letters) BasicText(c.toString(), style = TextStyle(Accent, 10.sp)) }
}

@Composable
fun SearchBox(value: String, onChange: (String) -> Unit) {
    val focus = LocalFocusManager.current
    Row(
        Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp).heightIn(min = 44.dp)
            .background(Faint).padding(start = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.weight(1f)) {
            if (value.isEmpty()) BasicText("search", style = TextStyle(Dim, 15.sp), maxLines = 1)
            BasicTextField(
                value, onChange, Modifier.fillMaxWidth(), singleLine = true,
                textStyle = TextStyle(Color.White, 16.sp), cursorBrush = SolidColor(Accent),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                keyboardActions = KeyboardActions(onDone = { focus.clearFocus() }),
            )
        }
        if (value.isNotEmpty()) BasicText("✕", Modifier.clickable { onChange("") }.padding(12.dp), style = TextStyle(Dim, 16.sp))
    }
}

@Composable
fun Heading(text: String, sub: String? = null) {
    Column(Modifier.padding(start = 12.dp, end = 12.dp, top = 6.dp, bottom = 4.dp)) {
        BasicText(
            text.lowercase(), style = TextStyle(brush = AuroraBrush, fontSize = 30.sp, fontWeight = FontWeight.Light, fontFamily = HeadFamily),
            maxLines = 1, overflow = TextOverflow.Ellipsis,
        )
        if (sub != null) BasicText(sub, style = TextStyle(Dim, 13.sp), maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
fun Message(title: String, body: String, onClick: (() -> Unit)? = null) {
    Column(
        Modifier.fillMaxSize()
            .then(if (onClick != null) Modifier.clickable { onClick() } else Modifier)
            .padding(12.dp)
    ) {
        BasicText(title, style = TextStyle(brush = AuroraBrush, fontSize = 34.sp, fontWeight = FontWeight.Light, fontFamily = HeadFamily))
        BasicText(body, style = TextStyle(Color.White, 15.sp))
    }
}

@Composable
@OptIn(ExperimentalFoundationApi::class)
fun PlainRow(
    text: String, sub: String? = null, trailing: String? = null, color: Color = Color.White,
    onLong: (() -> Unit)? = null, onClick: (() -> Unit)? = null,
) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 48.dp)
            .then(if (onClick != null) Modifier.combinedClickable(onClick = onClick, onLongClick = onLong) else Modifier)
            .padding(horizontal = 12.dp, vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            BasicText(text, style = TextStyle(color, 17.sp), maxLines = 2, overflow = TextOverflow.Ellipsis)
            if (sub != null) BasicText(sub, style = TextStyle(Dim, 12.sp), maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        if (trailing != null) BasicText(trailing, Modifier.padding(start = 8.dp), style = TextStyle(Dim, 13.sp))
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
fun TrackRow(
    t: Track, showArtist: Boolean, hearted: Boolean, lead: String? = null,
    onClick: () -> Unit, onLong: () -> Unit,
) {
    val playing = Playback.item?.mediaId == t.path
    Row(
        Modifier.fillMaxWidth().heightIn(min = 48.dp)
            .combinedClickable(onClick = onClick, onLongClick = onLong)
            .padding(horizontal = 12.dp, vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (lead != null) BasicText(lead, Modifier.width(26.dp), style = TextStyle(Dim, 14.sp))
        Column(Modifier.weight(1f)) {
            BasicText(
                t.title, style = TextStyle(if (playing) Accent else Color.White, 17.sp),
                maxLines = 2, overflow = TextOverflow.Ellipsis,
            )
            if (showArtist) BasicText(t.artist, style = TextStyle(Dim, 12.sp), maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        if (hearted) BasicText("♥\uFE0E", Modifier.padding(start = 6.dp), style = TextStyle(Heart, 14.sp))
    }
}

@Composable
fun ActionRow(vararg actions: Pair<String, () -> Unit>) {
    Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp)) {
        for ((label, f) in actions) {
            BasicText(
                label.lowercase(),
                Modifier.clickable { f() }.heightIn(min = 44.dp).padding(end = 18.dp)
                    .wrapContentHeight(Alignment.CenterVertically),
                style = TextStyle(Accent, 16.sp),
            )
        }
    }
}

@Composable
fun CoverArt(uri: Uri?, modifier: Modifier, target: Int = 240) {
    val ctx = LocalContext.current
    val bmp by produceState(uri?.let { Art.peek(it, target) }, uri) {
        if (uri != null && value == null) value = withContext(Dispatchers.IO) { Art.load(ctx, uri, target) }
        if (uri == null) value = null
    }
    val b = bmp
    if (b != null) {
        Image(b, null, modifier, contentScale = ContentScale.Crop)
    } else {
        Box(modifier.background(Faint), contentAlignment = Alignment.Center) {
            BasicText("♪", style = TextStyle(Color(0xFF555555), 28.sp))
        }
    }
}

enum class Ic { Play, Pause, Next, Prev }

@Composable
fun IconBtn(kind: Ic, box: Dp, ring: Boolean = false, tint: Color = Color.White, onClick: () -> Unit) {
    Box(Modifier.size(box).clickable { onClick() }, contentAlignment = Alignment.Center) {
        Canvas(Modifier.fillMaxSize().padding(if (ring) 2.dp else 10.dp)) {
            val w = size.width
            val h = size.height
            if (ring) drawCircle(tint, radius = w / 2 - 1.dp.toPx(), style = Stroke(2.dp.toPx()))
            val p = Path()
            val s = if (ring) 0.55f else 1f          // glyph scale inside the ring
            val ox = w * (1 - s) / 2
            val oy = h * (1 - s) / 2
            fun x(f: Float) = ox + w * s * f
            fun y(f: Float) = oy + h * s * f
            when (kind) {
                Ic.Play -> {
                    p.moveTo(x(.25f), y(.1f)); p.lineTo(x(.25f), y(.9f)); p.lineTo(x(.9f), y(.5f)); p.close()
                    drawPath(p, tint)
                }
                Ic.Pause -> {
                    drawRect(tint, Offset(x(.2f), y(.1f)), androidx.compose.ui.geometry.Size(w * s * .22f, h * s * .8f))
                    drawRect(tint, Offset(x(.58f), y(.1f)), androidx.compose.ui.geometry.Size(w * s * .22f, h * s * .8f))
                }
                Ic.Next -> {
                    p.moveTo(x(.1f), y(.15f)); p.lineTo(x(.1f), y(.85f)); p.lineTo(x(.68f), y(.5f)); p.close()
                    drawPath(p, tint)
                    drawRect(tint, Offset(x(.74f), y(.15f)), androidx.compose.ui.geometry.Size(w * s * .14f, h * s * .7f))
                }
                Ic.Prev -> {
                    p.moveTo(x(.9f), y(.15f)); p.lineTo(x(.9f), y(.85f)); p.lineTo(x(.32f), y(.5f)); p.close()
                    drawPath(p, tint)
                    drawRect(tint, Offset(x(.12f), y(.15f)), androidx.compose.ui.geometry.Size(w * s * .14f, h * s * .7f))
                }
            }
        }
    }
}

fun songsLabel(n: Int) = if (n == 1) "1 song" else "$n songs"

fun fmtTime(ms: Long): String {
    val s = (ms / 1000).coerceAtLeast(0)
    return "%d:%02d".format(s / 60, s % 60)
}

@Composable
fun MiniPlayer(app: AppState) {
    val item = Playback.item ?: return
    val md = item.mediaMetadata
    Row(
        Modifier.fillMaxWidth().height(52.dp).background(Color(0xFF141414)),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Row(
            Modifier.weight(1f).fillMaxHeight().clickable { app.showNow = true },
            verticalAlignment = Alignment.CenterVertically,
        ) {
            CoverArt(md.artworkUri, Modifier.size(52.dp), 120)
            Column(Modifier.padding(start = 8.dp)) {
                BasicText(md.title?.toString() ?: "", style = TextStyle(Color.White, 14.sp), maxLines = 1, overflow = TextOverflow.Ellipsis)
                BasicText(md.artist?.toString() ?: "", style = TextStyle(Dim, 11.sp), maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
        IconBtn(if (Playback.isPlaying) Ic.Pause else Ic.Play, 48.dp) { Playback.toggle() }
        IconBtn(Ic.Next, 48.dp) { Playback.next() }
    }
}

@Composable
fun SeekBar(pos: Long, dur: Long, onSeek: (Long) -> Unit) {
    var drag by remember { mutableStateOf<Float?>(null) }
    val frac = drag ?: if (dur > 0) (pos / dur.toFloat()).coerceIn(0f, 1f) else 0f
    Box(
        Modifier.fillMaxWidth().height(32.dp)
            .pointerInputSeek(dur, onSeek, { drag }, { drag = it }),
        contentAlignment = Alignment.CenterStart,
    ) {
        Box(Modifier.fillMaxWidth().height(3.dp).background(Color(0xFF3A3A3A)))
        Box(Modifier.fillMaxWidth(frac).height(3.dp).background(Accent))
    }
}
