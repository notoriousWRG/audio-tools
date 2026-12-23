package local.tunes

import android.content.Intent
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.Player
import androidx.media3.common.Timeline
import androidx.media3.exoplayer.ExoPlayer
import android.os.Bundle
import org.json.JSONArray
import androidx.media3.exoplayer.source.ShuffleOrder.DefaultShuffleOrder
import androidx.media3.session.CommandButton
import androidx.media3.session.MediaSession
import androidx.media3.session.SessionCommand
import androidx.media3.session.SessionResult
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture
import androidx.media3.session.DefaultMediaNotificationProvider
import androidx.media3.session.MediaLibraryService
import androidx.media3.session.MediaLibraryService.LibraryParams
import androidx.media3.session.MediaLibraryService.MediaLibrarySession
import androidx.media3.session.LibraryResult
import androidx.media3.common.MediaItem
import com.google.common.collect.ImmutableList
import com.google.common.util.concurrent.SettableFuture
import androidx.core.content.ContextCompat
import java.util.concurrent.Executors

/** Owns the ExoPlayer so music keeps playing with the screen off / app closed. */
class PlaybackService : MediaLibraryService() {
    private var session: MediaLibrarySession? = null
    private var browse: Browse? = null
    private val io = Executors.newSingleThreadExecutor()

    private fun <T> async(f: () -> T): ListenableFuture<T> {
        val out = SettableFuture.create<T>()
        io.execute { try { out.set(f()) } catch (e: Exception) { out.setException(e) } }
        return out
    }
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
            // keep the car's Shuffle button in step with shuffle changed on the phone or by the button itself
            override fun onShuffleModeEnabledChanged(shuffleModeEnabled: Boolean) {
                session?.setCustomLayout(shuffleLayout(shuffleModeEnabled))
            }
            override fun onTimelineChanged(timeline: Timeline, reason: Int) {
                if (armed && reason == Player.TIMELINE_CHANGE_REASON_PLAYLIST_CHANGED && timeline.windowCount > 0) {
                    armed = false
                    if (player.shuffleModeEnabled) shuffleFromCurrent(player)
                }
            }
        })
        plays = PlayTracker(this, player).also { player.addListener(it) }
        store = PlaybackStore(this, player).also { it.restore(); it.start() }
        val br = Browse(this).also { browse = it }
        session = MediaLibrarySession.Builder(this, player, object : MediaLibrarySession.Callback {
            override fun onConnect(s: MediaSession, c: MediaSession.ControllerInfo): MediaSession.ConnectionResult {
                val cmds = MediaSession.ConnectionResult.DEFAULT_SESSION_AND_LIBRARY_COMMANDS.buildUpon()
                    .add(SessionCommand(SHUFFLE_FROM_CURRENT, Bundle.EMPTY))
                    .add(SessionCommand(TOGGLE_SHUFFLE, Bundle.EMPTY))
                    .add(SessionCommand(ADD_ITEMS, Bundle.EMPTY))
                    .add(SessionCommand(MOVE_ITEM, Bundle.EMPTY))
                    .add(SessionCommand(RESTORE_ITEM, Bundle.EMPTY)).build()
                // no "back/forward 10 s" buttons: without them Android Auto (and the notification) show previous / next
                val players = MediaSession.ConnectionResult.DEFAULT_PLAYER_COMMANDS.buildUpon()
                    .remove(Player.COMMAND_SEEK_BACK).remove(Player.COMMAND_SEEK_FORWARD).build()
                return MediaSession.ConnectionResult.AcceptedResultBuilder(s)
                    .setAvailableSessionCommands(cmds).setAvailablePlayerCommands(players)
                    .setCustomLayout(shuffleLayout(player.shuffleModeEnabled)).build()
            }

            override fun onCustomCommand(
                s: MediaSession, c: MediaSession.ControllerInfo, cmd: SessionCommand, args: Bundle,
            ): ListenableFuture<SessionResult> {
                when (cmd.customAction) {
                    ADD_ITEMS -> addItems(player, args)
                    MOVE_ITEM -> moveItem(player, args.getInt(FROM), args.getInt(TO))
                    RESTORE_ITEM -> restoreItem(player, args)
                    TOGGLE_SHUFFLE -> {
                        // the Android Auto Shuffle button (#119): on = reorder what is left, current song keeps playing;
                        // off = ExoPlayer goes back to the original order by itself. The layout follows in the listener below.
                        player.shuffleModeEnabled = !player.shuffleModeEnabled
                        if (player.shuffleModeEnabled) shuffleFromCurrent(player)
                    }
                }
                if (cmd.customAction == SHUFFLE_FROM_CURRENT) {
                    // "arm": a queue replacement is about to arrive, so reshuffle once it has landed (setMediaItems is
                    // applied asynchronously and this command can run before it). Otherwise reshuffle right now.
                    if (args.getBoolean(ARM, false)) armed = true else shuffleFromCurrent(player)
                }
                return Futures.immediateFuture(SessionResult(SessionResult.RESULT_SUCCESS))
            }

            override fun onGetLibraryRoot(
                s: MediaLibrarySession, c: MediaSession.ControllerInfo, params: LibraryParams?,
            ): ListenableFuture<LibraryResult<MediaItem>> =
                Futures.immediateFuture(LibraryResult.ofItem(br.root(), params))

            override fun onGetItem(
                s: MediaLibrarySession, c: MediaSession.ControllerInfo, mediaId: String,
            ): ListenableFuture<LibraryResult<MediaItem>> = Futures.transform(
                async { br.item(mediaId) },
                { it?.let { m -> LibraryResult.ofItem(m, null) } ?: LibraryResult.ofError<MediaItem>(LibraryResult.RESULT_ERROR_BAD_VALUE) },
                ContextCompat.getMainExecutor(this@PlaybackService),
            )

            override fun onGetChildren(
                s: MediaLibrarySession, c: MediaSession.ControllerInfo, parentId: String, page: Int, pageSize: Int,
                params: LibraryParams?,
            ): ListenableFuture<LibraryResult<ImmutableList<MediaItem>>> = Futures.transform(
                async { br.children(parentId, page, pageSize) },
                { it?.let { l -> LibraryResult.ofItemList(ImmutableList.copyOf(l), params) }
                    ?: LibraryResult.ofError<ImmutableList<MediaItem>>(LibraryResult.RESULT_ERROR_UNKNOWN) },
                ContextCompat.getMainExecutor(this@PlaybackService),
            )

            // A song tapped in the car (or a voice request) arrives as a bare id: turn it into the whole album /
            // playlist as the queue. Items the phone app sends already carry their uri and pass straight through.
            override fun onSetMediaItems(
                s: MediaSession, c: MediaSession.ControllerInfo, mediaItems: List<MediaItem>, startIndex: Int, startPositionMs: Long,
            ): ListenableFuture<MediaSession.MediaItemsWithStartPosition> {
                val one = mediaItems.singleOrNull()
                if (one == null || one.localConfiguration != null) return super.onSetMediaItems(s, c, mediaItems, startIndex, startPositionMs)
                return Futures.transform(
                    async { br.resolve(one) },
                    { play ->
                        if (play == null || play.tracks.isEmpty()) MediaSession.MediaItemsWithStartPosition(emptyList(), C.INDEX_UNSET, C.TIME_UNSET)
                        else {
                            if (play.shuffle) armed = true
                            player.shuffleModeEnabled = play.shuffle
                            MediaSession.MediaItemsWithStartPosition(play.tracks.map(br::playable), play.start, 0L)
                        }
                    },
                    ContextCompat.getMainExecutor(this@PlaybackService),
                )
            }
        }).build()
        // top-left glyph of the media notification: the Rune logo (alpha-only, tinted by the system)
        setMediaNotificationProvider(DefaultMediaNotificationProvider(this).apply { setSmallIcon(R.drawable.ic_notification) })
    }

    /** The one custom action on the now-playing screen (Android Auto shows a few; this is the only one we add). The icon carries the state, not only its tint. */
    private fun shuffleLayout(on: Boolean): ImmutableList<CommandButton> = ImmutableList.of(
        CommandButton.Builder()
            .setDisplayName(getString(if (on) R.string.shuffle_on else R.string.shuffle_off))
            .setIconResId(if (on) R.drawable.ic_shuffle_on else R.drawable.ic_shuffle)
            .setSessionCommand(SessionCommand(TOGGLE_SHUFFLE, Bundle.EMPTY))
            .build())

    /** New random play order with the current song first, so every other song still comes up after it. */
    private fun shuffleFromCurrent(p: ExoPlayer) {
        val n = p.mediaItemCount
        if (n == 0) return
        val cur = p.currentMediaItemIndex
        val order = (listOf(cur) + (0 until n).filter { it != cur }.shuffled()).toIntArray()
        p.setShuffleOrder(DefaultShuffleOrder(order, System.nanoTime()))
    }

    /** The play order as window indexes (the shuffle order, whether or not shuffle is on right now). */
    private fun playOrder(p: ExoPlayer, shuffled: Boolean): MutableList<Int> {
        val tl = p.currentTimeline
        val out = ArrayList<Int>(tl.windowCount)
        var i = tl.getFirstWindowIndex(shuffled)
        while (i != C.INDEX_UNSET && out.size < tl.windowCount) {
            out += i
            i = tl.getNextWindowIndex(i, Player.REPEAT_MODE_OFF, shuffled)
        }
        return out
    }

    /**
     * Add songs "next" (right after the current one, behind earlier "play next" songs) or at the end, in the actual
     * play order. With shuffle on the new items are appended to the playlist and slotted into the shuffle order by hand,
     * because ExoPlayer would otherwise scatter them at random positions.
     */
    private fun addItems(p: ExoPlayer, args: Bundle) {
        val arr = JSONArray(args.getString(ITEMS) ?: return)
        val next = args.getBoolean(NEXT)
        val items = List(arr.length()) { i ->
            PlaybackStore.itemFrom(arr.getJSONObject(i)).let { m ->
                if (!next) m else m.buildUpon().setMediaMetadata(
                    m.mediaMetadata.buildUpon().setExtras(Bundle().apply { putBoolean(PLAY_NEXT, true) }).build()
                ).build()
            }
        }
        if (items.isEmpty()) return
        val n = p.mediaItemCount
        if (n == 0) { p.setMediaItems(items); p.prepare(); return }
        val cur = p.currentMediaItemIndex
        if (p.shuffleModeEnabled) {
            val order = playOrder(p, true)
            var at = order.size
            if (next) {
                at = order.indexOf(cur) + 1
                while (at < order.size && p.getMediaItemAt(order[at]).mediaMetadata.extras?.getBoolean(PLAY_NEXT) == true) at++
            }
            p.addMediaItems(items)
            order.addAll(at, items.indices.map { n + it })
            p.setShuffleOrder(DefaultShuffleOrder(order.toIntArray(), System.nanoTime()))
        } else {
            var at = n
            if (next) {
                at = cur + 1
                while (at < n && p.getMediaItemAt(at).mediaMetadata.extras?.getBoolean(PLAY_NEXT) == true) at++
            }
            p.addMediaItems(at, items)
        }
    }

    /** Move the song at window index [from] to where the song at window index [to] sits in the play order. */
    private fun moveItem(p: ExoPlayer, from: Int, to: Int) {
        val n = p.mediaItemCount
        if (from !in 0 until n || to !in 0 until n || from == to) return
        if (p.shuffleModeEnabled) {
            val order = playOrder(p, true)
            val fp = order.indexOf(from)
            val tp = order.indexOf(to)
            order.removeAt(fp)
            order.add(tp, from)
            p.setShuffleOrder(DefaultShuffleOrder(order.toIntArray(), System.nanoTime()))
        } else {
            p.moveMediaItem(from, to)
        }
    }

    /** Undo of a queue removal: put one song (ITEMS) back at playlist index FROM, or in shuffle right after the song at window TO (its old predecessor). */
    private fun restoreItem(p: ExoPlayer, args: Bundle) {
        val w = args.getInt(FROM); val pred = args.getInt(TO)
        addItems(p, Bundle(args).apply { putBoolean(NEXT, false) })   // lands at the end
        val added = p.mediaItemCount - 1
        if (added < 1) return
        if (p.shuffleModeEnabled) {
            // the predecessor's window index shifted down by one if the song had been below it
            QueueEdit.restoreTarget(playOrder(p, true), added, if (pred > w) pred - 1 else pred)?.let { moveItem(p, added, it) }
        } else moveItem(p, added, w.coerceIn(0, added))
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo): MediaLibrarySession? = session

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

    companion object {
        const val SHUFFLE_FROM_CURRENT = "local.tunes.SHUFFLE_FROM_CURRENT"
        const val TOGGLE_SHUFFLE = "local.tunes.TOGGLE_SHUFFLE"
        const val ARM = "arm"
        const val ADD_ITEMS = "local.tunes.ADD_ITEMS"      // args: ITEMS (json), NEXT
        const val MOVE_ITEM = "local.tunes.MOVE_ITEM"      // args: FROM, TO (window indexes)
        const val RESTORE_ITEM = "local.tunes.RESTORE_ITEM" // args: ITEMS (json, one song), FROM (old window index), TO (old predecessor's window index)
        const val ITEMS = "items"; const val NEXT = "next"; const val FROM = "from"; const val TO = "to"
        const val PLAY_NEXT = "playNext"
    }
}
