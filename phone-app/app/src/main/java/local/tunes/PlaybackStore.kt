package local.tunes

import android.content.Context
import android.net.Uri
import android.os.Handler
import android.os.Looper
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.ShuffleOrder.DefaultShuffleOrder
import org.json.JSONArray
import org.json.JSONObject

/**
 * Saves the queue, current item, position, shuffle (incl. the shuffle order) and repeat mode so
 * playback can be restored after the service or app is killed. Lives in the service process next to the player.
 */
class PlaybackStore(ctx: Context, private val player: ExoPlayer) {
    private val prefs = ctx.getSharedPreferences("playback_state", Context.MODE_PRIVATE)
    private val handler = Handler(Looper.getMainLooper())
    private val tick = object : Runnable {
        override fun run() {
            save()
            if (player.isPlaying) handler.postDelayed(this, 5000)
        }
    }

    /** Load the saved queue into the (still idle) player. Call before [start]. */
    fun restore() {
        val raw = prefs.getString("state", null) ?: return
        try {
            val j = JSONObject(raw)
            val arr = j.getJSONArray("items")
            val items = List(arr.length()) { itemFrom(arr.getJSONObject(it)) }
            if (items.isEmpty()) return
            val index = j.optInt("index", 0).coerceIn(0, items.size - 1)
            player.repeatMode = j.optInt("repeat", Player.REPEAT_MODE_OFF)
            player.setMediaItems(items, index, j.optLong("pos", 0L))
            val order = j.optJSONArray("order")
            if (order != null && order.length() == items.size) {
                player.setShuffleOrder(DefaultShuffleOrder(IntArray(order.length()) { order.getInt(it) }, j.optLong("seed", 0L)))
            }
            player.shuffleModeEnabled = j.optBoolean("shuffle", false)
            player.prepare()          // paused: the user presses play
        } catch (_: Exception) {
            prefs.edit().remove("state").apply()
        }
    }

    fun start() {
        player.addListener(object : Player.Listener {
            override fun onEvents(p: Player, events: Player.Events) {
                if (events.containsAny(
                        Player.EVENT_TIMELINE_CHANGED, Player.EVENT_MEDIA_ITEM_TRANSITION,
                        Player.EVENT_SHUFFLE_MODE_ENABLED_CHANGED, Player.EVENT_REPEAT_MODE_CHANGED,
                        Player.EVENT_IS_PLAYING_CHANGED, Player.EVENT_POSITION_DISCONTINUITY,
                    )
                ) {
                    save()
                    handler.removeCallbacks(tick)
                    if (p.isPlaying) handler.postDelayed(tick, 5000)
                }
            }
        })
    }

    fun save() {
        val p = player
        val n = p.mediaItemCount
        if (n == 0) { prefs.edit().remove("state").apply(); return }
        val tl = p.currentTimeline
        val order = JSONArray()
        var i = tl.getFirstWindowIndex(true)
        while (i != C.INDEX_UNSET && order.length() < n) {
            order.put(i)
            i = tl.getNextWindowIndex(i, Player.REPEAT_MODE_OFF, true)
        }
        val items = JSONArray()
        for (k in 0 until n) items.put(itemTo(p.getMediaItemAt(k)))
        val j = JSONObject()
            .put("items", items)
            .put("index", p.currentMediaItemIndex)
            .put("pos", p.currentPosition.coerceAtLeast(0L))
            .put("shuffle", p.shuffleModeEnabled)
            .put("repeat", p.repeatMode)
            .put("order", order)
            .put("seed", 0L)
        prefs.edit().putString("state", j.toString()).apply()
    }

    companion object {
    fun itemTo(m: MediaItem): JSONObject {
        val md = m.mediaMetadata
        return JSONObject()
            .put("id", m.mediaId)
            .put("uri", m.localConfiguration?.uri?.toString() ?: "")
            .put("title", md.title?.toString() ?: "")
            .put("artist", md.artist?.toString() ?: "")
            .put("albumartist", md.albumArtist?.toString() ?: "")
            .put("album", md.albumTitle?.toString() ?: "")
            .put("art", md.artworkUri?.toString() ?: "")
    }

    fun itemFrom(o: JSONObject): MediaItem {
        val md = MediaMetadata.Builder()
            .setTitle(o.optString("title"))
            .setArtist(o.optString("artist"))
            .setAlbumArtist(o.optString("albumartist").ifBlank { o.optString("artist") })
            .setAlbumTitle(o.optString("album"))
        o.optString("art").takeIf { it.isNotEmpty() }?.let { md.setArtworkUri(Uri.parse(it)) }
        return MediaItem.Builder()
            .setMediaId(o.getString("id"))
            .setUri(o.getString("uri"))
            .setMediaMetadata(md.build())
            .build()
    }
    }
}
