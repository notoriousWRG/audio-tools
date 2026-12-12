package local.tunes

import android.content.ComponentName
import android.content.Context
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.core.content.ContextCompat
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.Player
import androidx.media3.session.MediaController
import androidx.media3.session.SessionToken

/** UI-side handle on the playback service: observable state plus the few commands the UI needs. */
object Playback {
    private var c: MediaController? = null

    var connected by mutableStateOf(false)
    var isPlaying by mutableStateOf(false)
    var item by mutableStateOf<MediaItem?>(null)
    var index by mutableIntStateOf(0)
    var count by mutableIntStateOf(0)
    var shuffle by mutableStateOf(false)
    var repeat by mutableIntStateOf(Player.REPEAT_MODE_OFF)
    var queueVersion by mutableIntStateOf(0)

    fun connect(ctx: Context) {
        if (c != null) return
        val app = ctx.applicationContext
        val token = SessionToken(app, ComponentName(app, PlaybackService::class.java))
        val future = MediaController.Builder(app, token).buildAsync()
        future.addListener({
            val ctl = runCatching { future.get() }.getOrNull() ?: return@addListener
            c = ctl
            ctl.addListener(object : Player.Listener {
                override fun onEvents(player: Player, events: Player.Events) {
                    if (events.contains(Player.EVENT_TIMELINE_CHANGED)) queueVersion++
                    sync()
                }
            })
            connected = true
            queueVersion++
            sync()
        }, ContextCompat.getMainExecutor(app))
    }

    private fun sync() {
        val p = c ?: return
        isPlaying = p.isPlaying
        item = p.currentMediaItem
        index = p.currentMediaItemIndex
        count = p.mediaItemCount
        shuffle = p.shuffleModeEnabled
        repeat = p.repeatMode
    }

    private fun mediaItem(t: Track) = MediaItem.Builder()
        .setMediaId(t.path)
        .setUri(t.uri)
        .setMediaMetadata(
            MediaMetadata.Builder()
                .setTitle(t.title)
                .setArtist(t.artist)
                .setAlbumTitle(t.album)
                .setArtworkUri(t.cover)
                .build()
        )
        .build()

    /** Replace the queue with [tracks] and start at [start]. */
    fun play(tracks: List<Track>, start: Int, shuffled: Boolean = false) {
        val ctl = c ?: return
        if (tracks.isEmpty()) return
        ctl.shuffleModeEnabled = shuffled
        ctl.setMediaItems(tracks.map(::mediaItem), start.coerceIn(0, tracks.size - 1), 0L)
        ctl.prepare()
        ctl.play()
    }

    fun shuffleAll(tracks: List<Track>) {
        if (tracks.isNotEmpty()) play(tracks, tracks.indices.random(), shuffled = true)
    }

    fun toggle() {
        val ctl = c ?: return
        if (ctl.isPlaying) ctl.pause() else ctl.play()
    }

    fun next() { c?.seekToNext() }
    fun prev() { c?.seekToPrevious() }
    fun seekTo(ms: Long) { c?.seekTo(ms) }
    fun jumpTo(i: Int) {
        c?.seekToDefaultPosition(i)
        c?.play()
    }
    fun toggleShuffle() { c?.let { it.shuffleModeEnabled = !it.shuffleModeEnabled } }
    fun cycleRepeat() {
        c?.let {
            it.repeatMode = when (it.repeatMode) {
                Player.REPEAT_MODE_OFF -> Player.REPEAT_MODE_ALL
                Player.REPEAT_MODE_ALL -> Player.REPEAT_MODE_ONE
                else -> Player.REPEAT_MODE_OFF
            }
        }
    }

    fun position(): Long = c?.currentPosition ?: 0L
    fun duration(): Long = c?.duration?.takeIf { it != C.TIME_UNSET && it > 0 } ?: 0L
    fun queue(): List<MediaItem> {
        val ctl = c ?: return emptyList()
        return List(ctl.mediaItemCount) { ctl.getMediaItemAt(it) }
    }
}
