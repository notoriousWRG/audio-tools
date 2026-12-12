package local.tunes

import android.content.Intent
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.Player
import androidx.media3.common.Timeline
import androidx.media3.exoplayer.ExoPlayer
import android.os.Bundle
import androidx.media3.exoplayer.source.ShuffleOrder.DefaultShuffleOrder
import androidx.media3.session.MediaSession
import androidx.media3.session.SessionCommand
import androidx.media3.session.SessionResult
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture
import androidx.media3.session.MediaSessionService

/** Owns the ExoPlayer so music keeps playing with the screen off / app closed. */
class PlaybackService : MediaSessionService() {
    private var session: MediaSession? = null
    private var store: PlaybackStore? = null
    private var armed = false
    private var plays: PlayTracker? = null

    override fun onCreate() {
        super.onCreate()
        val player = ExoPlayer.Builder(this)
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(C.USAGE_MEDIA)
                    .setContentType(C.AUDIO_CONTENT_TYPE_MUSIC)
                    .build(),
                true,
            )
            .setHandleAudioBecomingNoisy(true)
            .setWakeMode(C.WAKE_MODE_LOCAL)
            .build()
        player.addListener(object : Player.Listener {
            override fun onTimelineChanged(timeline: Timeline, reason: Int) {
                if (armed && reason == Player.TIMELINE_CHANGE_REASON_PLAYLIST_CHANGED && timeline.windowCount > 0) {
                    armed = false
                    if (player.shuffleModeEnabled) shuffleFromCurrent(player)
                }
            }
        })
        plays = PlayTracker(this, player).also { player.addListener(it) }
        store = PlaybackStore(this, player).also { it.restore(); it.start() }
        session = MediaSession.Builder(this, player).setCallback(object : MediaSession.Callback {
            override fun onConnect(s: MediaSession, c: MediaSession.ControllerInfo): MediaSession.ConnectionResult {
                val cmds = MediaSession.ConnectionResult.DEFAULT_SESSION_COMMANDS.buildUpon()
                    .add(SessionCommand(SHUFFLE_FROM_CURRENT, Bundle.EMPTY)).build()
                return MediaSession.ConnectionResult.accept(cmds, MediaSession.ConnectionResult.DEFAULT_PLAYER_COMMANDS)
            }

            override fun onCustomCommand(
                s: MediaSession, c: MediaSession.ControllerInfo, cmd: SessionCommand, args: Bundle,
            ): ListenableFuture<SessionResult> {
                if (cmd.customAction == SHUFFLE_FROM_CURRENT) {
                    // "arm": a queue replacement is about to arrive, so reshuffle once it has landed (setMediaItems is
                    // applied asynchronously and this command can run before it). Otherwise reshuffle right now.
                    if (args.getBoolean(ARM, false)) armed = true else shuffleFromCurrent(player)
                }
                return Futures.immediateFuture(SessionResult(SessionResult.RESULT_SUCCESS))
            }
        }).build()
    }

    /** New random play order with the current song first, so every other song still comes up after it. */
    private fun shuffleFromCurrent(p: ExoPlayer) {
        val n = p.mediaItemCount
        if (n == 0) return
        val cur = p.currentMediaItemIndex
        val order = (listOf(cur) + (0 until n).filter { it != cur }.shuffled()).toIntArray()
        p.setShuffleOrder(DefaultShuffleOrder(order, System.nanoTime()))
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo): MediaSession? = session

    override fun onTaskRemoved(rootIntent: Intent?) {
        val p = session?.player
        if (p == null || !p.playWhenReady || p.mediaItemCount == 0) stopSelf()
    }

    override fun onDestroy() {
        plays?.shutdown()
        store?.save()
        session?.run {
            player.release()
            release()
        }
        session = null
        super.onDestroy()
    }

    companion object { const val SHUFFLE_FROM_CURRENT = "local.tunes.SHUFFLE_FROM_CURRENT"
        const val ARM = "arm" }
}
