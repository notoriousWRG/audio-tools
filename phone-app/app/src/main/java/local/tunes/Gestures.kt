package local.tunes

import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.pointerInput

/** Tap or drag along a bar to seek. [setDrag] holds the 0..1 fraction while the finger is down. */
fun Modifier.pointerInputSeek(
    dur: Long,
    onSeek: (Long) -> Unit,
    getDrag: () -> Float?,
    setDrag: (Float?) -> Unit,
): Modifier = this
    .pointerInput(dur) {
        detectTapGestures { off -> onSeek((off.x / size.width * dur).toLong()) }
    }
    .pointerInput(dur) {
        detectHorizontalDragGestures(
            onDragStart = { setDrag((it.x / size.width).coerceIn(0f, 1f)) },
            onDragEnd = {
                getDrag()?.let { onSeek((it * dur).toLong()) }
                setDrag(null)
            },
            onDragCancel = { setDrag(null) },
            onHorizontalDrag = { change, _ -> setDrag((change.position.x / size.width).coerceIn(0f, 1f)) },
        )
    }
