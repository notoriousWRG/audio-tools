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
import androidx.compose.ui.graphics.ColorFilter
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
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

/** One colour set. Everything in the UI reads these through [Theme.cur], so switching recomposes the whole app. */
class Palette(
    val id: String, val label: String,
    val accent: Color, val mid: Color, val end: Color,      // gradient headings run accent -> mid -> end
    val heart: Color, val bg: Color, val dim: Color, val faint: Color,
    val panel: Color,       // menus / dialogs
    val tabOff: Color,      // inactive page names
    val mini: Color,        // mini player bar
    val track: Color,       // empty part of the seek bar
)

object Palettes {
    // Aurora borealis (default): green, teal and violet over a deep midnight sky.
    val aurora = Palette("aurora", "aurora", Color(0xFF3EF2A6), Color(0xFF22D3EE), Color(0xFF9B8CFF),
        Color(0xFFFF7AC0), Color(0xFF060A12), Color(0xFF8E9AAA), Color(0xFF14202B),
        Color(0xFF101A26), Color(0xFF4F5B6B), Color(0xFF141414), Color(0xFF3A3A3A))
    val ember = Palette("ember", "ember", Color(0xFFFFB347), Color(0xFFFF7A59), Color(0xFFFF5C8A),
        Color(0xFFFF7AC0), Color(0xFF0E0806), Color(0xFFA89888), Color(0xFF25170F),
        Color(0xFF211410), Color(0xFF6B5446), Color(0xFF1A1210), Color(0xFF47382E))
    val dusk = Palette("dusk", "dusk", Color(0xFF7DD3FC), Color(0xFFA5B4FC), Color(0xFFE0AAFF),
        Color(0xFFFF8AD0), Color(0xFF070816), Color(0xFF9AA0C0), Color(0xFF171A33),
        Color(0xFF14172E), Color(0xFF555B80), Color(0xFF12142A), Color(0xFF3A3F66))
    val moss = Palette("moss", "moss", Color(0xFFA3E635), Color(0xFF4ADE80), Color(0xFF2DD4BF),
        Color(0xFFFF8A9A), Color(0xFF050C07), Color(0xFF93A593), Color(0xFF13230F),
        Color(0xFF10200E), Color(0xFF4F6A4A), Color(0xFF0F1A0E), Color(0xFF34503A))
    // Pure black, white text, yellow and cyan: for bright light or tired eyes.
    val contrast = Palette("contrast", "high contrast", Color(0xFFFFFF00), Color(0xFFFFFFFF), Color(0xFF00FFFF),
        Color(0xFFFF80C0), Color(0xFF000000), Color(0xFFD4D4D4), Color(0xFF2A2A2A),
        Color(0xFF1C1C1C), Color(0xFFA0A0A0), Color(0xFF1C1C1C), Color(0xFF707070))
    val all = listOf(aurora, ember, dusk, moss, contrast)
    fun byId(id: String?) = all.firstOrNull { it.id == id } ?: aurora
}

object Theme {
    var cur by mutableStateOf(Palettes.aurora)
}

val Accent get() = Theme.cur.accent
val Heart get() = Theme.cur.heart
val Bg get() = Theme.cur.bg
val Dim get() = Theme.cur.dim
val Faint get() = Theme.cur.faint
val AuroraBrush get() = Theme.cur.let { Brush.horizontalGradient(listOf(it.accent, it.mid, it.end)) }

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
            if (showArtist) BasicText(t.shownArtist, style = TextStyle(Dim, 12.sp), maxLines = 1, overflow = TextOverflow.Ellipsis)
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
    // produceState keeps its old value when the key changes, so every key change must set the value itself;
    // otherwise a screen that stays up across songs (now playing) kept showing the previous song's art
    val bmp by produceState<androidx.compose.ui.graphics.ImageBitmap?>(uri?.let { Art.peek(it, target) }, uri, target) {
        value = if (uri == null) null else Art.peek(uri, target) ?: withContext(Dispatchers.IO) { Art.load(ctx, uri, target) }
    }
    val b = bmp
    if (b != null) {
        Image(b, null, modifier, contentScale = ContentScale.Crop)
    } else {
        Box(modifier.background(Faint), contentAlignment = Alignment.Center) {
            BasicText("♪", style = TextStyle(Dim, 28.sp))
        }
    }
}

enum class Ic(val res: Int, val label: String) {
    Play(R.drawable.ic_play, "Play"), Pause(R.drawable.ic_pause, "Pause"),
    Next(R.drawable.ic_next, "Next"), Prev(R.drawable.ic_prev, "Previous"),
}

/** One of the runic vector icons (res/drawable/ic_*.xml, generated by design/icons.py), tinted. */
@Composable
fun RuneIcon(res: Int, tint: Color, size: Dp, modifier: Modifier = Modifier) {
    Image(painterResource(res), null, modifier.size(size), colorFilter = ColorFilter.tint(tint))
}

/** Transport button: icon in a 48dp+ touch box; the big play button gets a chamfered (octagon) ring. */
@Composable
fun IconBtn(kind: Ic, box: Dp, ring: Boolean = false, tint: Color = Color.White, onClick: () -> Unit) {
    Box(
        Modifier.size(box).clickable { onClick() }.semantics { contentDescription = kind.label; role = Role.Button },
        contentAlignment = Alignment.Center,
    ) {
        if (ring) Canvas(Modifier.fillMaxSize().padding(2.dp)) {
            val w = size.width
            val c = w * 0.29f                              // corner cut
            val p = Path().apply {
                moveTo(c, 0f); lineTo(w - c, 0f); lineTo(w, c); lineTo(w, w - c); lineTo(w - c, w)
                lineTo(c, w); lineTo(0f, w - c); lineTo(0f, c); close()
            }
            drawPath(p, tint, style = Stroke(2.dp.toPx(), join = StrokeJoin.Miter))
        }
        RuneIcon(kind.res, tint, if (ring) box * 0.42f else box * 0.5f)
    }
}

/** Option-bar icon (shuffle, repeat, heart, queue): dim when off, aurora when on, with a small diamond mark under
 *  it when on so the state does not rest on colour alone. Touch box is 48dp high. */
@Composable
fun OptIcon(res: Int, desc: String, on: Boolean, tint: Color = if (on) Accent else Dim, modifier: Modifier = Modifier, onClick: () -> Unit) {
    Column(
        modifier.heightIn(min = 48.dp).widthIn(min = 52.dp).clickable { onClick() }
            .semantics { contentDescription = desc; role = Role.Button; selected = on },
        horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center,
    ) {
        RuneIcon(res, tint, 26.dp)
        Canvas(Modifier.padding(top = 3.dp).size(6.dp)) {
            if (on) drawPath(Path().apply {
                moveTo(size.width / 2, 0f); lineTo(size.width, size.height / 2); lineTo(size.width / 2, size.height); lineTo(0f, size.height / 2); close()
            }, tint)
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
        Modifier.fillMaxWidth().height(52.dp).background(Theme.cur.mini),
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
        Box(Modifier.fillMaxWidth().height(3.dp).background(Theme.cur.track))
        Box(Modifier.fillMaxWidth(frac).height(3.dp).background(Accent))
    }
}
