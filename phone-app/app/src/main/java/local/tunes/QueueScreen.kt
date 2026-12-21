package local.tunes

import android.provider.Settings
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.tween
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectDragGesturesAfterLongPress
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.scrollBy
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.zIndex
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlin.math.abs

/** True when the user turned system animations off (Developer options / "remove animations"): use static fallbacks. */
@Composable
fun rememberReduceMotion(): Boolean {
    val ctx = LocalContext.current
    return remember {
        runCatching { Settings.Global.getFloat(ctx.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) == 0f }.getOrDefault(false)
    }
}

/**
 * The editable play queue (now playing > queue). Gestures: swipe a row sideways to remove it (with undo),
 * press and hold a row or drag its grip to reorder. Alternatives for no-gesture use: tap the grip for
 * up / down / remove buttons, and TalkBack custom actions on every row. The playing row stays first and fixed.
 */
@Composable
fun QueueScreen(onBack: () -> Unit) {
    val reduce = rememberReduceMotion()
    val haptic = LocalHapticFeedback.current
    val scope = rememberCoroutineScope()
    val density = LocalDensity.current
    // Now playing first, then what comes next; songs earlier in the play order are not shown
    val base = remember(Playback.queueVersion, Playback.shuffle, Playback.index) {
        val all = Playback.queue()
        val order = QueueEdit.visible(all.map { it.index }, Playback.index)
        val byIdx = all.associateBy { it.index }
        order.mapNotNull { byIdx[it] }
    }
    var view by remember(base) { mutableStateOf(base) }   // base, plus a drop applied before the player confirms it
    val st = rememberLazyListState()
    var sel by remember { mutableStateOf<Int?>(null) }    // row whose up / down / remove buttons are open
    var undo by remember { mutableStateOf<Playback.Removed?>(null) }
    var dragFrom by remember { mutableIntStateOf(-1) }
    var dragDy by remember { mutableFloatStateOf(0f) }
    var dropK by remember { mutableIntStateOf(-1) }
    var quietUntil by remember { mutableLongStateOf(0L) }   // a held row that is let go without moving must not count as a tap

    fun removeAt(k: Int) {
        val e = view.getOrNull(k) ?: return
        undo = if (k >= 1) Playback.Removed(e.index, e.item, view[k - 1].index) else null   // the playing row has nothing to be put back after
        sel = null
        Playback.remove(e.index)
    }
    fun moveRow(k: Int, to: Int) {
        val target = QueueEdit.moveTarget(view.map { it.index }, k, to) ?: return
        Playback.move(view[k].index, target)
        view = QueueEdit.reordered(view, k, to)
        if (sel != null) sel = to
    }
    fun updateDrop() {
        val info = st.layoutInfo.visibleItemsInfo
        val me = info.firstOrNull { it.index == dragFrom } ?: return
        val c = me.offset + me.size / 2f + dragDy
        val hit = info.firstOrNull { c >= it.offset && c < it.offset + it.size }?.index
            ?: if (c < info.first().offset) info.first().index else info.last().index
        dropK = hit.coerceIn(1, (view.size - 1).coerceAtLeast(1))
    }
    fun endDrag(commit: Boolean) {
        val from = dragFrom; val to = dropK
        quietUntil = System.currentTimeMillis() + 500
        dragFrom = -1; dragDy = 0f; dropK = -1
        if (commit && from >= 1 && to >= 1 && to != from) moveRow(from, to)
    }

    // the undo bar goes away by itself; TalkBack announces it (live region) and users get a generous 8 s
    LaunchedEffect(undo) { if (undo != null) { delay(8000); undo = null } }
    // scroll the list while a row is held near the top or bottom edge
    LaunchedEffect(dragFrom >= 0) {
        if (dragFrom < 0) return@LaunchedEffect
        val edge = with(density) { 56.dp.toPx() }
        while (true) {
            delay(16)
            val info = st.layoutInfo
            val me = info.visibleItemsInfo.firstOrNull { it.index == dragFrom } ?: continue
            val c = me.offset + me.size / 2f + dragDy
            val speed = when {
                c < info.viewportStartOffset + edge -> -(info.viewportStartOffset + edge - c) / edge * 22f
                c > info.viewportEndOffset - edge -> (c - (info.viewportEndOffset - edge)) / edge * 22f
                else -> 0f
            }
            if (speed != 0f) { dragDy += st.scrollBy(speed); updateDrop() }
        }
    }

    Column(Modifier.fillMaxSize()) {
        Heading("queue", if (view.size > 1) "${songsLabel(view.size)} · swipe or hold" else songsLabel(view.size))
        LazyColumn(Modifier.weight(1f), state = st) {
            itemsIndexed(view) { k, e ->
                val m = e.item
                val up = if (QueueEdit.canMove(k, k - 1, view.size)) ({ moveRow(k, k - 1) }) else null
                val down = if (QueueEdit.canMove(k, k + 1, view.size)) ({ moveRow(k, k + 1) }) else null
                QueueRow(
                    title = m.mediaMetadata.title?.toString() ?: "", artist = m.mediaMetadata.artist?.toString(),
                    key = e.index to m.mediaId, playing = e.index == Playback.index,
                    lifted = dragFrom == k, dragDy = { dragDy }, anyDrag = dragFrom >= 0,
                    mark = if (dropK == k && dragFrom >= 0 && dragFrom != k) (if (dragFrom < k) 1 else -1) else 0,
                    canSwipe = QueueEdit.canSwipe(k, view.size), canMove = k >= 1,
                    reduce = reduce, onJump = { if (dragFrom < 0 && System.currentTimeMillis() > quietUntil) Playback.jumpTo(e.index) },
                    onRemove = { removeAt(k) }, onUp = up, onDown = down,
                    onToggleEdit = { sel = if (sel == k) null else k },
                    onLift = { dragFrom = k; dragDy = 0f; dropK = k; haptic.performHapticFeedback(HapticFeedbackType.LongPress); updateDrop() },
                    onDrag = { dy -> dragDy += dy; updateDrop() },
                    onDrop = { endDrag(true) }, onCancel = { endDrag(false) },
                )
                if (sel == k) {
                    Row(Modifier.fillMaxWidth().background(Faint).padding(horizontal = 12.dp)) {
                        if (up != null) QueueOp(R.drawable.ic_up, "up") { up() }
                        if (down != null) QueueOp(R.drawable.ic_down, "down") { down() }
                        QueueOp(R.drawable.ic_close, "remove", Heart) { removeAt(k) }
                    }
                }
            }
        }
        undo?.let { r ->
            Row(
                Modifier.fillMaxWidth().background(Theme.cur.panel).padding(start = 12.dp)
                    .semantics { liveRegion = LiveRegionMode.Polite },
                verticalAlignment = Alignment.CenterVertically,
            ) {
                BasicText(
                    "removed ${r.item.mediaMetadata.title ?: "song"}", Modifier.weight(1f).padding(vertical = 8.dp),
                    style = TextStyle(Color.White, 14.sp), maxLines = 1, overflow = TextOverflow.Ellipsis,
                )
                BasicText(
                    "undo", Modifier.heightIn(min = 48.dp).wrapContentHeight(Alignment.CenterVertically)
                        .clickable(role = Role.Button) { undo = null; Playback.restore(r) }
                        .padding(horizontal = 16.dp),
                    style = TextStyle(Accent, 16.sp),
                )
            }
        }
        ActionRow("back" to onBack)
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun QueueRow(
    title: String, artist: String?, key: Any, playing: Boolean, lifted: Boolean, dragDy: () -> Float, anyDrag: Boolean,
    mark: Int, canSwipe: Boolean, canMove: Boolean, reduce: Boolean,
    onJump: () -> Unit, onRemove: () -> Unit, onUp: (() -> Unit)?, onDown: (() -> Unit)?, onToggleEdit: () -> Unit,
    onLift: () -> Unit, onDrag: (Float) -> Unit, onDrop: () -> Unit, onCancel: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    val off = remember(key) { Animatable(0f) }          // swipe offset; a new row in this slot starts at rest
    var width by remember { mutableIntStateOf(1) }
    val liftedNow by rememberUpdatedState(lifted)
    val anyDragNow by rememberUpdatedState(anyDrag)
    val onLiftC by rememberUpdatedState(onLift)
    val onDragC by rememberUpdatedState(onDrag)
    val onDropC by rememberUpdatedState(onDrop)
    val onCancelC by rememberUpdatedState(onCancel)
    val onRemoveC by rememberUpdatedState(onRemove)

    fun settle() {
        scope.launch {
            val x = off.value
            if (abs(x) > width * 0.4f) {
                val to = if (x > 0) width.toFloat() else -width.toFloat()
                if (reduce) off.snapTo(to) else off.animateTo(to, tween(120))
                onRemoveC()
            } else if (reduce) off.snapTo(0f) else off.animateTo(0f, tween(150))
        }
    }

    val rowActions = buildList {
        add(CustomAccessibilityAction("Remove from queue") { onRemoveC(); true })
        if (onUp != null) add(CustomAccessibilityAction("Move up") { onUp(); true })
        if (onDown != null) add(CustomAccessibilityAction("Move down") { onDown(); true })
    }

    Box(Modifier.fillMaxWidth().onSizeChanged { width = it.width.coerceAtLeast(1) }.zIndex(if (mark != 0) 2f else if (lifted) 1f else 0f)) {
        if (off.value != 0f) {
            // what the swipe will do, spelled out (not just a colour)
            Row(
                Modifier.matchParentSize().background(Heart.copy(alpha = 0.22f)).padding(horizontal = 16.dp),
                horizontalArrangement = if (off.value > 0) Arrangement.Start else Arrangement.End,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                RuneIcon(R.drawable.ic_close, Heart, 18.dp)
                BasicText("remove", Modifier.padding(start = 6.dp), style = TextStyle(Heart, 15.sp))
            }
        }
        Column(
            Modifier.fillMaxWidth()
                .graphicsLayer {
                    translationX = off.value
                    translationY = if (lifted) dragDy() else 0f
                    if (lifted && !reduce) { scaleX = 1.03f; scaleY = 1.03f }
                }
                .graphicsLayer { if (mark != 0) alpha = 0f }   // the slot the dragged row would take: left open, only the bar shows
                .background(if (lifted) Faint else Theme.cur.bg)
                .then(if (lifted) Modifier.border(2.dp, Accent) else Modifier)
        ) {
            Row(
                Modifier.fillMaxWidth()
                    .then(
                        if (canSwipe) Modifier.pointerInput(Unit) {
                            detectHorizontalDragGestures(
                                onDragEnd = { settle() }, onDragCancel = { settle() },
                            ) { change, dx ->
                                if (!liftedNow && !anyDragNow) { change.consume(); scope.launch { off.snapTo(off.value + dx) } }
                            }
                        } else Modifier
                    )
                    .then(
                        if (canMove) Modifier.pointerInput(Unit) {
                            detectDragGesturesAfterLongPress(
                                onDragStart = { if (off.value == 0f) onLiftC() },
                                onDrag = { change, d -> change.consume(); if (liftedNow) onDragC(d.y) },
                                onDragEnd = { onDropC() }, onDragCancel = { onCancelC() },
                            )
                        } else Modifier
                    )
                    .combinedClickable(onClick = onJump)
                    .semantics {
                        customActions = rowActions
                        if (playing) stateDescription = "now playing"
                    }
                    .heightIn(min = 52.dp).padding(start = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f).padding(vertical = 4.dp)) {
                    BasicText(title, style = TextStyle(if (playing) Accent else Color.White, 17.sp), maxLines = 2, overflow = TextOverflow.Ellipsis)
                    val sub = listOfNotNull(if (playing) "now playing" else null, artist).joinToString(" · ")
                    if (sub.isNotEmpty()) BasicText(sub, style = TextStyle(Dim, 12.sp), maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                if (canMove) Grip(onToggleEdit, onLiftC = { onLiftC() }, onDrag = { onDragC(it) }, onDrop = { onDropC() }, onCancel = { onCancelC() })
                else Spacer(Modifier.width(12.dp))
            }
        }
        if (mark != 0) DropBar(Modifier.align(if (mark < 0) Alignment.TopCenter else Alignment.BottomCenter))
    }
}

/** The line that shows where a dragged row will land: a bar plus end caps, so it reads without colour. */
@Composable
private fun DropBar(modifier: Modifier) {
    Box(modifier.fillMaxWidth().height(5.dp).background(Accent))
}

/** Three-line grip: drag it to move the row, tap it to open the up / down / remove buttons. Hidden from TalkBack (the row has actions). */
@Composable
private fun Grip(onTap: () -> Unit, onLiftC: () -> Unit, onDrag: (Float) -> Unit, onDrop: () -> Unit, onCancel: () -> Unit) {
    val lift by rememberUpdatedState(onLiftC)
    val drag by rememberUpdatedState(onDrag)
    val drop by rememberUpdatedState(onDrop)
    val cancel by rememberUpdatedState(onCancel)
    Canvas(
        Modifier.size(width = 52.dp, height = 52.dp)
            .pointerInput(Unit) {
                detectDragGestures(
                    onDragStart = { lift() },
                    onDrag = { change, d -> change.consume(); drag(d.y) },
                    onDragEnd = { drop() }, onDragCancel = { cancel() },
                )
            }
            .clickable { onTap() }
            .clearAndSetSemantics {}
    ) {
        val w = size.width * 0.42f
        val x0 = (size.width - w) / 2
        for (i in -1..1) {
            val y = size.height / 2 + i * 6.dp.toPx()
            drawLine(Dim, Offset(x0, y), Offset(x0 + w, y), strokeWidth = 2.dp.toPx())
        }
    }
}
