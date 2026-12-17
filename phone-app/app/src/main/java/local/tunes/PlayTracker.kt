package local.tunes

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import org.json.JSONObject

/**
 * Turns what the player does into play/skip events (#63). Lives in the service so it works with the screen off.
 * A "listen" is one stretch on one song; only time actually spent playing counts (pause and seeking don't inflate it).
 * It is a play once heard time passes min(50% of the song, 4 min); a shorter listen that ends because the user
 * moved on is a skip. Listens under 1 s (a track skipped straight past) are not logged.
 */
class PlayTracker(ctx: Context, private val player: Player) : Player.Listener {
    private val log = PlayLog(ctx)
    private val prefs = ctx.getSharedPreferences("playlog_live", Context.MODE_PRIVATE)
    private val handler = Handler(Looper.getMainLooper())

    private var item: MediaItem? = null
    private var startTs = 0L
    private var heardMs = 0L
    private var since = 0L            // elapsedRealtime when the current playing stretch began, 0 = paused
    private var lastPos = 0L
    private var durMs = 0L

    private val tick = object : Runnable {
        override fun run() { checkpoint(); if (since != 0L) handler.postDelayed(this, 5000) }
    }

    init {
        // The app was killed mid-song last time: log that listen from the last checkpoint.
        prefs.getString("live", null)?.let {
            runCatching {
                val j = JSONObject(it)
                emit(j.getLong("ts"), j.getString("path"), j.getString("key"), j.getLong("heard"), j.getLong("dur"), j.getLong("pos"))
            }
            prefs.edit().clear().apply()
        }
        log.retry()
    }

    private fun heardNow() = heardMs + if (since != 0L) SystemClock.elapsedRealtime() - since else 0L

    private fun begin(m: MediaItem) {
        item = m; startTs = System.currentTimeMillis(); heardMs = 0; lastPos = 0
        durMs = player.duration.takeIf { it > 0 } ?: 0L
        since = 0
    }

    override fun onIsPlayingChanged(isPlaying: Boolean) {
        if (isPlaying) {
            val m = player.currentMediaItem ?: return
            if (item != null && item?.mediaId != m.mediaId) finish(lastPos)
            if (item == null) begin(m)
            since = SystemClock.elapsedRealtime()
            handler.removeCallbacks(tick); handler.postDelayed(tick, 5000)
        } else {
            if (since != 0L) { heardMs += SystemClock.elapsedRealtime() - since; since = 0 }
            lastPos = player.currentPosition.coerceAtLeast(0)
            checkpoint()
        }
    }

    override fun onPlaybackStateChanged(state: Int) {
        if (durMs == 0L) durMs = player.duration.takeIf { it > 0 } ?: 0L
        if (state == Player.STATE_ENDED) {
            if (since != 0L) { heardMs += SystemClock.elapsedRealtime() - since; since = 0 }
            finish(durMs)
        }
    }

    override fun onPositionDiscontinuity(old: Player.PositionInfo, new: Player.PositionInfo, reason: Int) {
        if (reason == Player.DISCONTINUITY_REASON_INTERNAL) return
        val sameSong = old.mediaItem?.mediaId == new.mediaItem?.mediaId && reason != Player.DISCONTINUITY_REASON_AUTO_TRANSITION &&
            reason != Player.DISCONTINUITY_REASON_REMOVE
        if (sameSong) { lastPos = new.positionMs; return }
        // Moved to another song (or replayed it, or the queue was replaced): close the old listen at where it stopped.
        val wasPlaying = since != 0L
        if (wasPlaying) { heardMs += SystemClock.elapsedRealtime() - since; since = 0 }
        finish(old.positionMs)
        val m = player.currentMediaItem
        if (m != null && wasPlaying) { begin(m); since = SystemClock.elapsedRealtime() }
    }

    /** Close the current listen (if any) and log it. */
    fun finish(posMs: Long) {
        val m = item ?: return
        if (since != 0L) { heardMs += SystemClock.elapsedRealtime() - since; since = 0 }
        val md = m.mediaMetadata
        emit(startTs, m.mediaId, songKey((md.albumArtist ?: md.artist)?.toString() ?: "", md.albumTitle?.toString() ?: "", md.title?.toString() ?: ""),
            heardMs, durMs, posMs)
        item = null; heardMs = 0
        prefs.edit().clear().apply()
    }

    private fun emit(ts: Long, path: String, key: String, heardMs: Long, durMs: Long, posMs: Long) {
        if (heardMs < 1000) return
        val need = if (durMs > 0) minOf(durMs / 2, 240_000L) else 240_000L
        val played = heardMs >= need
        log.add(log.line(ts, path, key, Math.round(heardMs / 100.0) / 10.0,
            Math.round(durMs / 1000.0).toInt(), played, Math.round(posMs / 100.0) / 10.0))
    }

    private fun checkpoint() {
        val m = item ?: return
        val md = m.mediaMetadata
        prefs.edit().putString("live", JSONObject().put("ts", startTs).put("path", m.mediaId)
            .put("key", songKey((md.albumArtist ?: md.artist)?.toString() ?: "", md.albumTitle?.toString() ?: "", md.title?.toString() ?: ""))
            .put("heard", heardNow()).put("dur", durMs).put("pos", player.currentPosition.coerceAtLeast(0)).toString()).apply()
    }

    /** Service is going away: log the listen in progress and wait for the writes. */
    fun shutdown() {
        handler.removeCallbacks(tick)
        finish(player.currentPosition.coerceAtLeast(0))
        log.drain()
    }
}
