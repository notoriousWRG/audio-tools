package local.tunes

import android.content.ComponentName
import android.content.Context
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.core.content.ContextCompat
import android.os.Bundle
import androidx.media3.session.SessionCommand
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
                    if (events.containsAny(Player.EVENT_TIMELINE_CHANGED, Player.EVENT_SHUFFLE_MODE_ENABLED_CHANGED)) queueVersion++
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
                .setArtist(t.shownArtist)
                .setAlbumArtist(t.artist)
                .setAlbumTitle(t.album)
                .setArtworkUri(t.cover)
                .build()
        )
        .build()

    /** Replace the queue with [tracks] and start at [start]. */
    fun play(tracks: List<Track>, start: Int, shuffled: Boolean = false) {
        val ctl = c ?: return
        if (tracks.isEmpty()) return
        if (shuffled) shuffleFromCurrent(arm = true)   // before setMediaItems: the service reshuffles once the queue lands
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
    /** Swipe: really the previous song, not "restart this one". */
    fun prevTrack() { c?.seekToPreviousMediaItem() }
    fun canNext() = c?.hasNextMediaItem() == true
    fun canPrev() = c?.hasPreviousMediaItem() == true
    fun seekTo(ms: Long) { c?.seekTo(ms) }
    fun jumpTo(i: Int) {
        c?.seekToDefaultPosition(i)
        c?.play()
    }
    fun toggleShuffle() {
        c?.let {
            it.shuffleModeEnabled = !it.shuffleModeEnabled
            if (it.shuffleModeEnabled) shuffleFromCurrent()
        }
    }

    private fun shuffleFromCurrent(arm: Boolean = false) {
        val args = Bundle().apply { putBoolean(PlaybackService.ARM, arm) }
        c?.sendCustomCommand(SessionCommand(PlaybackService.SHUFFLE_FROM_CURRENT, Bundle.EMPTY), args)
    }

    /** Queue [tracks] right after the current song ([next]) or at the end. Nothing queued yet: just start them. */
    fun enqueue(tracks: List<Track>, next: Boolean) {
        val ctl = c ?: return
        if (tracks.isEmpty()) return
        if (ctl.mediaItemCount == 0) { play(tracks, 0); return }
        val arr = org.json.JSONArray()
        for (t in tracks) arr.put(PlaybackStore.itemTo(mediaItem(t)))
        val args = Bundle().apply { putString(PlaybackService.ITEMS, arr.toString()); putBoolean(PlaybackService.NEXT, next) }
        ctl.sendCustomCommand(SessionCommand(PlaybackService.ADD_ITEMS, Bundle.EMPTY), args)
    }

    fun remove(windowIndex: Int) { c?.removeMediaItem(windowIndex) }

    /** A removed queue song, kept for undo: its playlist index [w], the song that played before it ([pred], a window index) and shuffle state then. */
    class Removed(val w: Int, val item: MediaItem, val pred: Int)

    /** Put [r] back where it was (the service decides the slot: playlist index, or after its old predecessor under shuffle). */
    fun restore(r: Removed) {
        val arr = org.json.JSONArray().put(PlaybackStore.itemTo(r.item))
        val args = Bundle().apply { putString(PlaybackService.ITEMS, arr.toString()); putInt(PlaybackService.FROM, r.w); putInt(PlaybackService.TO, r.pred) }
        c?.sendCustomCommand(SessionCommand(PlaybackService.RESTORE_ITEM, Bundle.EMPTY), args)
    }

    /** Move the song at [from] to the play-order slot now held by [to] (both window indexes). */
    fun move(from: Int, to: Int) {
        val args = Bundle().apply { putInt(PlaybackService.FROM, from); putInt(PlaybackService.TO, to) }
        c?.sendCustomCommand(SessionCommand(PlaybackService.MOVE_ITEM, Bundle.EMPTY), args)
    }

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

    /** One row of the queue: [index] is the item's index in the player's playlist (use it for jumpTo / future edits). */
    class QueueEntry(val index: Int, val item: MediaItem)

    /** The queue in actual play order: the player's shuffle order when shuffle is on, playlist order otherwise. */
    fun queue(): List<QueueEntry> {
        val ctl = c ?: return emptyList()
        val tl = ctl.currentTimeline
        val shuffled = ctl.shuffleModeEnabled
        val out = ArrayList<QueueEntry>(tl.windowCount)
        var i = tl.getFirstWindowIndex(shuffled)
        while (i != C.INDEX_UNSET && out.size < tl.windowCount) {
            out += QueueEntry(i, ctl.getMediaItemAt(i))
            i = tl.getNextWindowIndex(i, Player.REPEAT_MODE_OFF, shuffled)
        }
        return out
    }
}
