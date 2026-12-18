package local.tunes

import android.content.Context
import android.net.Uri
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import java.io.File

/**
 * The browse tree Android Auto shows (Rune > Playlists / Hearts / Albums / Artists / Songs) and how a tapped
 * entry turns into a queue. Reads the library the same way the app does; everything here may block (SD card
 * access), so call it off the main thread.
 *
 * Song ids are `t<SEP>context<SEP>path`: the context says which list the song was tapped in, so the whole
 * album / playlist becomes the queue, starting at that song. Contexts are "songs", "hearts", "pl\u0002name",
 * "al\u0002artist\u0002album".
 */
class Browse(private val ctx: Context) {
    private val prefs = ctx.getSharedPreferences("tunes", Context.MODE_PRIVATE)
    private var lib: Lib? = null
    private var playlists: List<Playlist> = emptyList()
    private var loadedAt = 0L

    /** What a tapped / spoken item turns into: the queue, where to start in it, and whether to shuffle it. */
    class Play(val tracks: List<Track>, val start: Int, val shuffle: Boolean)

    @Synchronized
    private fun data(): Lib? {
        val now = System.currentTimeMillis()
        if (lib == null || now - loadedAt > 5 * 60_000L) {
            val root = prefs.getString("root", null) ?: return lib
            try {
                val fs: Fs = if (prefs.getString("mode", "file") == "saf") SafFs.open(ctx, Uri.parse(root)) else FileFs(File(root))
                val l = Library.load(fs)
                playlists = Library.loadPlaylists(l)
                lib = l
                loadedAt = now
            } catch (_: Exception) {
            }
        }
        return lib
    }

    private fun hearts(l: Lib): List<Track> =
        (prefs.getString("hearts", "") ?: "").split('\n').filter { it.isNotEmpty() }.mapNotNull { l.byPath[it] }

    private fun folder(id: String, title: String, sub: String? = null) = MediaItem.Builder()
        .setMediaId(id)
        .setMediaMetadata(
            MediaMetadata.Builder().setTitle(title).setSubtitle(sub).setIsBrowsable(true).setIsPlayable(false)
                .setMediaType(MediaMetadata.MEDIA_TYPE_FOLDER_MIXED).build()
        ).build()

    private fun song(context: String, t: Track) = MediaItem.Builder()
        .setMediaId("t$SEP$context$SEP${t.path}")
        .setMediaMetadata(
            MediaMetadata.Builder().setTitle(t.title).setArtist(t.shownArtist).setAlbumTitle(t.album)
                .setIsBrowsable(false).setIsPlayable(true).setMediaType(MediaMetadata.MEDIA_TYPE_MUSIC).build()
        ).build()

    private fun albumItem(a: Album) = folder("al$SUB${a.artist}$SUB${a.name}", a.name, a.artist)

    fun root(): MediaItem = folder(ROOT, "Rune")

    fun item(id: String): MediaItem? {
        if (id == ROOT) return root()
        if (id == SHUFFLE) return shuffleItem()
        val l = data() ?: return null
        if (id.startsWith("t$SEP")) {
            val (c, p) = id.split(SEP).let { it.getOrNull(1) to it.getOrNull(2) }
            return l.byPath[p ?: return null]?.let { song(c ?: "songs", it) }
        }
        return children(id, 0, 1)?.firstOrNull() ?: folder(id, id)
    }

    private fun shuffleItem() = MediaItem.Builder().setMediaId(SHUFFLE).setMediaMetadata(
        MediaMetadata.Builder().setTitle("Shuffle all").setIsBrowsable(false).setIsPlayable(true)
            .setMediaType(MediaMetadata.MEDIA_TYPE_MUSIC).build()
    ).build()

    /** The entries under [id], [page] (0-based) of [size]; null if the library can't be read. */
    fun children(id: String, page: Int, size: Int): List<MediaItem>? {
        val l = data() ?: return null
        val all: List<MediaItem> = when {
            id == ROOT -> buildList {
                add(shuffleItem())
                if (playlists.isNotEmpty()) add(folder("playlists", "Playlists"))
                if (hearts(l).isNotEmpty()) add(folder("hearts", "Hearts"))
                add(folder("albums", "Albums"))
                add(folder("artists", "Artists"))
                add(folder("songs", "Songs"))
            }
            id == "playlists" -> playlists.map { folder("pl$SUB${it.name}", it.name, "${it.tracks.size} songs") }
            id == "albums" -> l.albums.map(::albumItem)
            id == "artists" -> l.artists.map { folder("ar$SUB${it.name}", it.name, "${it.albums.size} albums") }
            id.startsWith("ar$SUB") -> l.artists.firstOrNull { it.name == id.substringAfter(SUB) }?.albums?.map(::albumItem) ?: emptyList()
            else -> tracksOf(l, id).map { song(id, it) }
        }
        if (size <= 0) return all
        return all.drop(page * size).take(size)
    }

    private fun tracksOf(l: Lib, ctxId: String): List<Track> = when {
        ctxId == "songs" -> l.tracks
        ctxId == "hearts" -> hearts(l)
        ctxId.startsWith("pl$SUB") -> playlists.firstOrNull { it.name == ctxId.substringAfter(SUB) }?.tracks ?: emptyList()
        ctxId.startsWith("al$SUB") -> {
            val (artist, name) = ctxId.split(SUB).let { (it.getOrNull(1) ?: "") to (it.getOrNull(2) ?: "") }
            l.albums.firstOrNull { it.artist == artist && it.name == name }?.tracks ?: emptyList()
        }
        else -> emptyList()
    }

    private fun norm(s: String) = s.lowercase().filter { it.isLetterOrDigit() }

    /** The queue for a tapped song / "Shuffle all" / voice search [query]; null when [item] is not one of ours. */
    fun resolve(item: MediaItem): Play? {
        val id = item.mediaId
        val query = item.requestMetadata.searchQuery
        val l = data() ?: return null
        if (id == SHUFFLE) return Play(l.tracks, l.tracks.indices.randomOrNull() ?: 0, true)
        if (id.startsWith("t$SEP")) {
            val parts = id.split(SEP)
            val tracks = tracksOf(l, parts.getOrNull(1) ?: return null)
            val i = tracks.indexOfFirst { it.path == parts.getOrNull(2) }
            return if (i >= 0) Play(tracks, i, false) else null
        }
        if (id.isEmpty() && query != null) return search(l, query)
        return null
    }

    private fun search(l: Lib, query: String): Play {
        val q = norm(query)
        if (q.isEmpty()) return Play(l.tracks, l.tracks.indices.randomOrNull() ?: 0, true)
        playlists.firstOrNull { norm(it.name) == q && it.tracks.isNotEmpty() }?.let { return Play(it.tracks, 0, false) }
        l.albums.firstOrNull { norm(it.name) == q }?.let { return Play(it.tracks, 0, false) }
        val byArtist = l.tracks.filter { q in norm(it.shownArtist) || q in norm(it.artist) }
        if (byArtist.isNotEmpty()) return Play(byArtist, byArtist.indices.random(), true)
        l.tracks.filter { q in norm(it.title) }.takeIf { it.isNotEmpty() }?.let { return Play(it, 0, false) }
        l.albums.firstOrNull { q in norm(it.name) }?.let { return Play(it.tracks, 0, false) }
        return Play(l.tracks, l.tracks.indices.randomOrNull() ?: 0, true)
    }

    /** The same MediaItem the phone app queues for a song (id = path). */
    fun playable(t: Track): MediaItem = MediaItem.Builder()
        .setMediaId(t.path)
        .setUri(t.uri)
        .setMediaMetadata(
            MediaMetadata.Builder().setTitle(t.title).setArtist(t.shownArtist).setAlbumArtist(t.artist)
                .setAlbumTitle(t.album).setArtworkUri(t.cover).build()
        ).build()

    companion object {
        const val ROOT = "root"
        const val SHUFFLE = "shuffle"
        const val SEP = "\u0001"
        const val SUB = "\u0002"
    }
}
