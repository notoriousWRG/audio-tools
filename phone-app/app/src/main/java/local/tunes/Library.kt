package local.tunes

import android.content.Context
import android.net.Uri
import android.provider.DocumentsContract
import org.json.JSONObject
import java.io.File

/** [path] is relative to the music root, e.g. `Artist/Album/01 Song.opus`; it is also the MediaItem id. */
data class Track(
    val title: String, val number: Int, val uri: Uri, val path: String,
    val artist: String, val album: String, val cover: Uri?, val dur: Int, val disc: Int = 0,
    val genres: List<String> = emptyList(),
    /** The track's own artist tag; differs from [artist] (the album artist) on compilations. */
    val trackArtist: String = "",
) {
    /** What to show next to the title: the track's own artist when it says more than "Various Artists". */
    val shownArtist: String get() = trackArtist.ifBlank { artist }
}

data class Album(val artist: String, val name: String, val cover: Uri?, val tracks: List<Track>)
data class Artist(val name: String, val albums: List<Album>)
/** Everything tagged with one genre; an artist or track with several genres is in several groups. */
class GenreGroup(val name: String, val artists: List<Artist>, val tracks: List<Track>)
/** This artist reduced to the songs of [g]; albums with none of them drop out. */
fun Artist.onlyIn(g: GenreGroup): Artist {
    val keep = g.tracks.mapTo(HashSet()) { it.path }
    return Artist(name, albums.mapNotNull { al ->
        al.tracks.filter { it.path in keep }.takeIf { it.isNotEmpty() }?.let { al.copy(tracks = it) }
    })
}
data class Playlist(val name: String, val tracks: List<Track>, val missing: Int)

private val LAST_FIRST = Regex("^\\S+, \\S+$")

/** Identity of an artist across spelling variants: case, punctuation and "Last, First" order ignored. */
fun artistKey(name: String): String {
    val n = LAST_FIRST.find(name)?.let { name.substringAfter(", ") + " " + name.substringBefore(",") } ?: name
    return n.lowercase().filter { it.isLetterOrDigit() }.removePrefix("the")
}

/** Sort order for names: ignores leading punctuation and "The ". */
fun sortKey(name: String): String = name.lowercase().dropWhile { !it.isLetterOrDigit() }.removePrefix("the ")

/** What rune-sync wrote about its own library.json: format [version] (0 = before versions existed),
 *  the number of tracks it listed ([count], -1 if not recorded) and its [features]. */
class LibMeta(val version: Int, val count: Int, val features: Set<String>)

/** How the card compares with its library.json (see [Library.health]). */
sealed interface LibHealth {
    object Fresh : LibHealth
    /** The card holds [onCard] music files but library.json lists [listed]: it was edited without a sync. */
    class Stale(val onCard: Int, val listed: Int) : LibHealth
    /** library.json was written by a rune-sync older than this app expects. */
    object OldFormat : LibHealth
}

class Lib(val fs: Fs, val artists: List<Artist>, val generated: Long = 0, val meta: LibMeta? = null) {
    val albums = artists.flatMap { it.albums }
        .sortedWith(compareBy({ sortKey(it.artist) }, { it.name.lowercase() }))
    val tracks = albums.flatMap { it.tracks }.sortedBy { it.title.lowercase().dropWhile { c -> !c.isLetterOrDigit() } }
    val genres: List<GenreGroup> = run {
        val tracksBy = LinkedHashMap<String, MutableList<Track>>()
        val artistsBy = LinkedHashMap<String, MutableList<Artist>>()
        for (a in artists) {
            val seen = HashSet<String>()
            for (t in a.albums.flatMap { it.tracks }) for (g in t.genres) {
                tracksBy.getOrPut(g) { ArrayList() } += t
                if (seen.add(g)) artistsBy.getOrPut(g) { ArrayList() } += a
            }
        }
        tracksBy.keys.sortedBy { it.lowercase() }.map { GenreGroup(it, artistsBy.getValue(it), tracksBy.getValue(it)) }
    }
    val byPath: Map<String, Track> = tracks.associateBy { it.path }
    val byStem: Map<String, Track> = tracks.associateBy { it.path.substringBeforeLast('.').lowercase() }
}

class FEntry(val name: String, val isDir: Boolean) {
    val ext get() = name.substringAfterLast('.', "").lowercase()
}

/** Minimal file access the library needs; paths are relative to the music root ("" = the root). */
interface Fs {
    fun list(dir: String): List<FEntry>
    fun read(path: String): String?
    fun write(path: String, text: String): Boolean
    /** Append [text] to the file (created, with its folders, if missing) without rewriting it. */
    fun append(path: String, text: String): Boolean
    fun uri(path: String): Uri
}

/** Plain files: used with "All files access", which is the only way to open an SD card's root. */
class FileFs(val root: File) : Fs {
    override fun list(dir: String) =
        File(root, dir).listFiles()?.map { FEntry(it.name, it.isDirectory) } ?: emptyList()

    override fun read(path: String): String? = try {
        File(root, path).readText()
    } catch (e: Exception) {
        null
    }

    override fun write(path: String, text: String): Boolean = try {
        val f = File(root, path)
        f.parentFile?.mkdirs()
        f.writeText(text)
        true
    } catch (e: Exception) {
        false
    }

    override fun append(path: String, text: String): Boolean = try {
        val f = File(root, path)
        f.parentFile?.mkdirs()
        // If a cut-off write left a partial line, start on a fresh line so the new events stay parseable.
        val glue = if (f.length() > 0 && java.io.RandomAccessFile(f, "r").use { it.seek(it.length() - 1); it.read() } != '\n'.code) "\n" else ""
        java.io.FileOutputStream(f, true).use { it.write((glue + text).toByteArray()); it.fd.sync() }
        true
    } catch (e: Exception) {
        false
    }

    override fun uri(path: String): Uri = Uri.fromFile(File(root, path))
}

/** Storage Access Framework tree (a picked sub-folder; Android refuses the root of a volume). */
class SafFs(private val ctx: Context, private val tree: Uri, private val rootId: String) : Fs {
    private fun docId(path: String) = when {
        path.isEmpty() -> rootId
        rootId.endsWith(":") -> rootId + path
        else -> "$rootId/$path"
    }

    private fun docUri(path: String) = DocumentsContract.buildDocumentUriUsingTree(tree, docId(path))

    override fun list(dir: String): List<FEntry> {
        val uri = DocumentsContract.buildChildDocumentsUriUsingTree(tree, docId(dir))
        val cols = arrayOf(
            DocumentsContract.Document.COLUMN_DISPLAY_NAME,
            DocumentsContract.Document.COLUMN_MIME_TYPE,
        )
        val out = ArrayList<FEntry>()
        ctx.contentResolver.query(uri, cols, null, null, null)?.use { c ->
            while (c.moveToNext()) {
                out += FEntry(c.getString(0), c.getString(1) == DocumentsContract.Document.MIME_TYPE_DIR)
            }
        }
        return out
    }

    override fun read(path: String): String? = try {
        ctx.contentResolver.openInputStream(docUri(path))?.use { it.readBytes().toString(Charsets.UTF_8) }
    } catch (e: Exception) {
        null
    }

    private fun ensureDir(path: String): Boolean {
        if (path.isEmpty()) return true
        val parent = path.substringBeforeLast('/', "")
        val name = path.substringAfterLast('/')
        if (!ensureDir(parent)) return false
        if (list(parent).any { it.isDir && it.name.equals(name, true) }) return true
        return DocumentsContract.createDocument(
            ctx.contentResolver, docUri(parent), DocumentsContract.Document.MIME_TYPE_DIR, name
        ) != null
    }

    override fun write(path: String, text: String): Boolean = try {
        val parent = path.substringBeforeLast('/', "")
        val name = path.substringAfterLast('/')
        var ok = ensureDir(parent)
        var target: Uri? = null
        if (ok) {
            target = if (list(parent).any { !it.isDir && it.name == name }) docUri(path)
            else DocumentsContract.createDocument(ctx.contentResolver, docUri(parent), "audio/x-mpegurl", name)
            ok = target != null
        }
        ok && ctx.contentResolver.openOutputStream(target!!, "wt")?.use { it.write(text.toByteArray()); true } == true
    } catch (e: Exception) {
        false
    }

    override fun append(path: String, text: String): Boolean = try {
        val parent = path.substringBeforeLast('/', "")
        val name = path.substringAfterLast('/')
        var ok = ensureDir(parent)
        var target: Uri? = null
        if (ok) {
            target = if (list(parent).any { !it.isDir && it.name == name }) docUri(path)
            else DocumentsContract.createDocument(ctx.contentResolver, docUri(parent), "application/octet-stream", name)
            ok = target != null
        }
        ok && ctx.contentResolver.openOutputStream(target!!, "wa")?.use { it.write(text.toByteArray()); true } == true
    } catch (e: Exception) {
        false
    }

    override fun uri(path: String): Uri = docUri(path)

    companion object {
        /** If the picked folder holds a MUSIC folder, treat that as the root. */
        fun open(ctx: Context, tree: Uri): SafFs {
            var rootId = DocumentsContract.getTreeDocumentId(tree)
            val probe = SafFs(ctx, tree, rootId)
            if (probe.list("").any { it.isDir && it.name.equals("MUSIC", true) }) {
                rootId = if (rootId.endsWith(":")) rootId + "MUSIC" else "$rootId/MUSIC"
            }
            return SafFs(ctx, tree, rootId)
        }
    }
}

const val HEARTS_FILE = "Phone Hearts.m3u"

/**
 * Fast path: `library.json` written by rune-sync (real tags, cover names).
 * Fallback: walk `<Artist>/<Album>/<NN Title>.ext`.
 */
object Library {
    private val AUDIO = setOf("opus", "mp3", "m4a", "flac", "ogg", "aac", "wav")
    private val IMAGES = setOf("jpg", "jpeg", "png")
    private val SKIP_DIRS = setOf("playlists", "lost.dir", ".trash", "android")
    private val LEADING = Regex("""^(?:\d+-)?(\d{1,3})[\s._-]+(.+)$""")
    private val EMBEDDED = Regex("""^.+ - (\d{1,3}) - (.+)$""")

    private fun join(a: String, b: String) = if (a.isEmpty()) b else "$a/$b"

    private var generatedAt = 0L
    private var metaRead: LibMeta? = null
    const val CURRENT_FORMAT = 2        // rune-sync's LIBRARY_VERSION: 2 added count + features (incl. genres)

    fun load(fs: Fs): Lib {
        generatedAt = 0L
        metaRead = null
        val a = fromJson(fs)
        return if (a != null) Lib(fs, a, generatedAt, metaRead) else Lib(fs, scan(fs))
    }

    private val DISC_DIR = Regex("""(?i)^(?:disc|disk|cd)\s*0*(\d+)\b.*""")

    /** Disc number from a "Disc 2" / "CD2" sub-folder of the album folder, 0 if there is none. */
    private fun discFromFolder(parts: List<String>): Int =
        if (parts.size >= 4) DISC_DIR.matchEntire(parts[2])?.groupValues?.get(1)?.toIntOrNull() ?: 0 else 0

    // ---------- library.json ----------
    private fun fromJson(fs: Fs): List<Artist>? = try {
        val text = fs.read("library.json") ?: return null
        val j = JSONObject(text)
        generatedAt = j.optLong("generated", 0L)
        metaRead = LibMeta(
            j.optInt("version", 0), j.optInt("count", -1),
            j.optJSONArray("features")?.let { f -> (0 until f.length()).mapTo(HashSet()) { f.optString(it) } } ?: emptySet(),
        )
        val coverNames = j.getJSONObject("covers")
        val arr = j.getJSONArray("tracks")

        class Row(
            val path: String, val title: String, val artist: String, val album: String,
            val disc: Int, val number: Int, val dur: Int, val genres: List<String>,
            val trackArtist: String = "",
        )
        // One album = first two path parts (Artist folder / Album folder); deeper folders are discs.
        val groups = LinkedHashMap<String, MutableList<Row>>()
        for (i in 0 until arr.length()) {
            val o = arr.getJSONObject(i)
            val path = o.getString("path")
            val parts = path.split('/')
            val key = if (parts.size >= 3) parts[0] + "/" + parts[1] else parts[0]
            val aa = o.optString("albumartist").ifBlank { o.optString("artist") }
            groups.getOrPut(key) { ArrayList() } += Row(
                path, o.optString("title").ifBlank { parts.last().substringBeforeLast('.') }, aa,
                o.optString("album"),
                o.optInt("disc").takeIf { it > 0 } ?: discFromFolder(parts),
                o.optInt("track"), o.optInt("dur"),
                o.optJSONArray("genres")?.let { g -> (0 until g.length()).map { g.optString(it).trim() }.filter { it.isNotEmpty() }.distinct() }
                    ?: emptyList(),
                o.optString("artist"),
            )
        }
        fun top(rows: List<Row>, sel: (Row) -> String) = rows.map(sel).filter { it.isNotBlank() }
            .groupingBy { it }.eachCount().maxByOrNull { it.value }?.key
        // Spelling variants of one artist (case, punctuation, "Last, First") collapse to the most common one.
        val rawArtist = groups.mapValues { (key, rows) -> top(rows) { it.artist } ?: key.substringBefore('/') }
        val variants = HashMap<String, HashMap<String, Int>>()
        for ((key, rows) in groups) {
            val raw = rawArtist.getValue(key)
            val m = variants.getOrPut(artistKey(raw)) { HashMap() }
            m[raw] = (m[raw] ?: 0) + rows.size
        }
        val canonical = variants.mapValues { (_, m) ->
            val plain = m.filterKeys { !LAST_FIRST.matches(it) }.ifEmpty { m }
            plain.entries.sortedWith(compareByDescending<Map.Entry<String, Int>> { it.value }.thenBy { it.key }).first().key
        }
        val byArtist = LinkedHashMap<String, MutableList<Album>>()
        for ((key, rows) in groups) {
            val artist = canonical.getValue(artistKey(rawArtist.getValue(key)))
            val album = top(rows) { it.album } ?: key.substringAfter('/', "singles")
            val coverPath = when {
                coverNames.has(key) -> "$key/${coverNames.getString(key)}"
                else -> coverNames.keys().asSequence().firstOrNull { it.startsWith("$key/") }
                    ?.let { "$it/${coverNames.getString(it)}" }
            }
            val cover = coverPath?.let { fs.uri(it) }
            val tracks = rows.sortedWith(
                compareBy<Row> { it.disc }.thenBy { if (it.number == 0) Int.MAX_VALUE else it.number }
                    .thenBy { it.title.lowercase() }
            ).map { Track(it.title, it.number, fs.uri(it.path), it.path, artist, album, cover, it.dur, it.disc, it.genres, it.trackArtist) }
            byArtist.getOrPut(artist) { ArrayList() } += Album(artist, album, cover, tracks)
        }
        byArtist.map { (name, albums) -> Artist(name, albums.sortedBy { it.name.lowercase() }) }
            .sortedBy { sortKey(it.name) }
    } catch (e: Exception) {
        null
    }

    // ---------- folder scan fallback ----------
    private class Found(val tracks: List<Track>, val cover: Uri?)

    private fun scan(fs: Fs): List<Artist> {
        fun collect(dir: String, files: List<FEntry>): Found {
            val tracks = files.filter { it.ext in AUDIO }.map { f ->
                val base = f.name.substringBeforeLast('.')
                val m = LEADING.matchEntire(base) ?: EMBEDDED.matchEntire(base)
                val p = join(dir, f.name)
                Track(
                    m?.groupValues?.get(2) ?: base, m?.groupValues?.get(1)?.toIntOrNull() ?: 0,
                    fs.uri(p), p, "", "", null, 0,
                )
            }
            val images = files.filter { it.ext in IMAGES }
            val art = images.firstOrNull { it.name.substringBeforeLast('.').lowercase() in setOf("cover", "folder", "front") }
                ?: images.firstOrNull()
            return Found(tracks, art?.let { fs.uri(join(dir, it.name)) })
        }

        fun collectDir(dir: String, depth: Int = 0): Found {
            val kids = fs.list(dir)
            val here = collect(dir, kids.filter { !it.isDir })
            if (depth >= 2) return here
            val tracks = here.tracks.toMutableList()
            var cover = here.cover
            for (sub in kids.filter { it.isDir }) {
                val f = collectDir(join(dir, sub.name), depth + 1)
                tracks += f.tracks
                if (cover == null) cover = f.cover
            }
            return Found(tracks, cover)
        }

        fun finish(artist: String, album: String, f: Found) = Album(
            artist, album, f.cover,
            f.tracks.map { it.copy(artist = artist, album = album, cover = f.cover) }
                .sortedWith(compareBy<Track> { if (it.number == 0) Int.MAX_VALUE else it.number }.thenBy { it.title.lowercase() }),
        )

        val artists = ArrayList<Artist>()
        for (a in fs.list("")) {
            if (!a.isDir || a.name.lowercase() in SKIP_DIRS || a.name.startsWith(".")) continue
            val albums = ArrayList<Album>()
            val inside = fs.list(a.name)
            val loose = collect(a.name, inside.filter { !it.isDir })
            if (loose.tracks.isNotEmpty()) albums += finish(a.name, "singles", loose)
            for (al in inside.filter { it.isDir }) {
                val found = collectDir(join(a.name, al.name))
                if (found.tracks.isNotEmpty()) albums += finish(a.name, al.name, found)
            }
            if (albums.isNotEmpty()) {
                albums.sortBy { it.name.lowercase() }
                artists += Artist(a.name, albums)
            }
        }
        artists.sortBy { sortKey(it.name) }
        return artists
    }

    /** Music files under the root, by listing folders only (no file is opened): ~one list call per album. */
    fun countAudio(fs: Fs): Int {
        fun walk(dir: String, depth: Int): Int {
            var n = 0
            for (e in fs.list(dir)) {
                if (e.isDir) {
                    if (depth == 0 && (e.name.lowercase() in SKIP_DIRS || e.name.startsWith("."))) continue
                    if (depth < 4) n += walk(join(dir, e.name), depth + 1)
                } else if (e.ext in AUDIO) n++
            }
            return n
        }
        return walk("", 0)
    }

    /** Null when the library came from a folder scan (nothing to be stale). Cheap enough to run after every load. */
    fun health(lib: Lib): LibHealth? {
        val m = lib.meta ?: return null
        if (m.version < CURRENT_FORMAT) return LibHealth.OldFormat
        val onCard = countAudio(lib.fs)
        return if (onCard != lib.tracks.size) LibHealth.Stale(onCard, lib.tracks.size) else LibHealth.Fresh
    }

    // ---------- playlists + hearts (Playlists/*.m3u) ----------
    private fun playlistsDir(lib: Lib): String? =
        lib.fs.list("").firstOrNull { it.isDir && it.name.equals("Playlists", true) }?.name

    /** Resolve one m3u line (relative to Playlists/, or absolute) to a track. */
    private fun resolve(line: String, lib: Lib): Track? {
        var l = line.replace('\\', '/')
        if ('%' in l) l = runCatching { Uri.decode(l) }.getOrDefault(l)
        val parts = ArrayList<String>()
        if (!l.startsWith("/")) parts += "Playlists"
        for (seg in l.split('/')) when (seg) {
            "", "." -> {}
            ".." -> if (parts.isNotEmpty()) parts.removeAt(parts.size - 1)
            else -> parts += seg
        }
        // Exact path, same name with another extension, then shorter and shorter suffixes
        // (absolute paths from another mount point).
        for (start in parts.indices) {
            val p = parts.subList(start, parts.size).joinToString("/")
            lib.byPath[p]?.let { return it }
            lib.byStem[p.substringBeforeLast('.').lowercase()]?.let { return it }
        }
        return null
    }

    fun parseM3u(text: String, lib: Lib): Pair<List<Track>, Int> {
        val out = ArrayList<Track>()
        var missing = 0
        for (raw in text.lineSequence()) {
            val l = raw.trim().removePrefix("﻿")
            if (l.isEmpty() || l.startsWith("#")) continue
            val t = resolve(l, lib)
            if (t != null) out += t else missing++
        }
        return out to missing
    }

    fun loadPlaylists(lib: Lib): List<Playlist> {
        val dir = playlistsDir(lib) ?: return emptyList()
        return lib.fs.list(dir)
            .filter { !it.isDir && it.ext in setOf("m3u", "m3u8") && !it.name.equals(HEARTS_FILE, true) }
            .sortedBy { it.name.lowercase() }
            .mapNotNull { f ->
                val text = lib.fs.read("$dir/${f.name}") ?: return@mapNotNull null
                val (tracks, missing) = parseM3u(text, lib)
                Playlist(f.name.substringBeforeLast('.'), tracks, missing)
            }
    }

    /** Hearts saved on the card plus the file's raw text (to tell our own writes from the desktop's), or null. */
    fun readHearts(lib: Lib): Pair<List<String>, String>? {
        val dir = playlistsDir(lib) ?: return null
        val text = lib.fs.read("$dir/$HEARTS_FILE") ?: return null
        return parseM3u(text, lib).first.map { it.path } to text
    }

    fun heartsText(paths: List<String>): String = buildString {
        append("#EXTM3U\n")
        for (p in paths) append("../").append(p).append('\n')
    }

    /** Best effort; false if the card refused the write. */
    fun writeHearts(lib: Lib, paths: List<String>): Boolean =
        lib.fs.write("${playlistsDir(lib) ?: "Playlists"}/$HEARTS_FILE", heartsText(paths))
}
