package local.tunes

import android.content.Context
import android.graphics.BitmapFactory
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.util.LruCache
import java.io.File
import androidx.activity.ComponentActivity
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import java.util.concurrent.Executors

sealed interface Detail {
    /** The name the crumb shows for this page. */
    val crumb: String get() = when (this) {
        is OfArtist -> artist.name
        is OfGenre -> genre.name
        is OfAlbum -> album.name
        is OfList -> title
    }

    data class OfArtist(val artist: Artist) : Detail
    data class OfGenre(val genre: GenreGroup) : Detail
    data class OfAlbum(val album: Album) : Detail
    data class OfList(val title: String, val sub: String, val tracks: List<Track>) : Detail
}

/** What the long-press menu acts on: [tracks] to queue, and [heart] (a song's path) when it is a single song. */
class RowMenu(val title: String, val tracks: List<Track>, val heart: String? = null)

class AppState(private val activity: ComponentActivity) {
    private val prefs = activity.getSharedPreferences("tunes", Context.MODE_PRIVATE)
    private val io = Executors.newSingleThreadExecutor()

    var root by mutableStateOf(prefs.getString("root", null))
    private var mode = prefs.getString("mode", "file")      // "file" (all files access) or "saf" (picked folder)
    var allFiles by mutableStateOf(hasAllFiles())
    var lib by mutableStateOf<Lib?>(null)
    var playlists by mutableStateOf<List<Playlist>>(emptyList())
    var status by mutableStateOf("")           // "" when fine, else what failed (headline of the error sign)
    var statusHint by mutableStateOf("")       // the reason, in smaller text under it
    var reloadTick by mutableStateOf(0)
    fun setTheme(p: Palette) { Theme.cur = p; prefs.edit().putString("theme", p.id).apply() }
    init { Theme.cur = Palettes.byId(prefs.getString("theme", null)) }

    var health by mutableStateOf<LibHealth?>(null)       // null until checked / when there is no library.json
    var heartsOnCard by mutableStateOf<Boolean?>(null)   // null = nothing written yet

    var hearts by mutableStateOf(
        (prefs.getString("hearts", "") ?: "").split('\n').filter { it.isNotEmpty() }
    )
    val heartSet by derivedStateOf { hearts.toHashSet() }

    val detail = mutableStateListOf<Detail>()
    var showNow by mutableStateOf(false)
    var showSettings by mutableStateOf(false)   // settings is a page over the pivot, opened by the gear (#127)
    var pageName by mutableStateOf("")          // the pivot word showing now: the crumb's parent on detail pages
    var menu by mutableStateOf<RowMenu?>(null)

    fun songMenu(t: Track) { menu = RowMenu(t.title, listOf(t), t.path) }
    fun groupMenu(title: String, tracks: List<Track>) { menu = RowMenu(title, tracks) }

    fun hasAllFiles() = Build.VERSION.SDK_INT < 30 || Environment.isExternalStorageManager()

    fun refreshAccess() { allFiles = hasAllFiles() }

    private fun setRoot(newMode: String, value: String) {
        prefs.edit().putString("mode", newMode).putString("root", value).apply()
        detail.clear()
        lib = null
        status = ""
        mode = newMode
        root = value
    }

    fun setSafRoot(uri: Uri) = setRoot("saf", uri.toString())
    fun setFileRoot(dir: File) = setRoot("file", dir.absolutePath)

    fun forgetRoot() {
        prefs.edit().remove("root").apply()
        detail.clear()
        lib = null
        status = ""
        root = null
    }

    /** Candidate music folders on removable / extra volumes (the SD card shows up as /storage/XXXX-XXXX). */
    fun volumes(): List<File> {
        val out = LinkedHashMap<String, File>()
        fun add(f: File?) { if (f != null && f.isDirectory) out.putIfAbsent(f.absolutePath, f) }
        // Android 11+ hides /storage from listFiles(), so ask StorageManager for the volumes.
        try {
            val sm = activity.getSystemService(Context.STORAGE_SERVICE) as android.os.storage.StorageManager
            for (v in sm.storageVolumes) {
                if (v.isPrimary) continue
                if (Build.VERSION.SDK_INT >= 30) add(v.directory)
                v.uuid?.let { add(File("/storage/$it")) }
            }
        } catch (_: Exception) {}
        try {
            for (d in activity.getExternalFilesDirs(null)) {
                val p = d?.absolutePath ?: continue
                val i = p.indexOf("/Android/data")
                if (i > 0 && !p.startsWith("/storage/emulated")) add(File(p.substring(0, i)))
            }
        } catch (_: Exception) {}
        try {
            File("/storage").listFiles()?.filter { it.name != "self" && it.name != "emulated" }?.forEach { add(it) }
        } catch (_: Exception) {}
        add(File("/storage/emulated/0/Music"))
        return out.values.toList()
    }

    /** One line per storage volume, shown on the start screen to explain a missing card. */
    fun volumeDiagnostics(): List<String> {
        val out = ArrayList<String>()
        try {
            val sm = activity.getSystemService(Context.STORAGE_SERVICE) as android.os.storage.StorageManager
            for (v in sm.storageVolumes) {
                val d = if (Build.VERSION.SDK_INT >= 30) v.directory else null
                out += "${v.getDescription(activity)} uuid=${v.uuid} ${v.state} primary=${v.isPrimary} removable=${v.isRemovable} dir=${d?.path} read=${d?.canRead()}"
            }
        } catch (e: Exception) { out += "storage error: $e" }
        try {
            out += "/storage: " + (File("/storage").list()?.joinToString() ?: "unreadable")
            out += "extfiles: " + activity.getExternalFilesDirs(null).joinToString { it?.path ?: "null" }
        } catch (e: Exception) { out += "err: $e" }
        return out
    }

    private fun makeFs(): Fs? {
        val r = root ?: return null
        return if (mode == "saf") SafFs.open(activity, Uri.parse(r)) else FileFs(File(r))
    }

    fun rescan() {
        lib = null
        detail.clear()
        reloadTick++
    }

    /** Runs on a background thread (called from LaunchedEffect via withContext(IO)). */
    fun loadAll(): Lib? {
        val fs = makeFs() ?: return null
        val l = Library.load(fs)
        playlists = Library.loadPlaylists(l)
        // Hearts are two-way: our own writes leave a hash behind; a card file that differs was rewritten
        // by the desktop (merged with what we wrote earlier), so adopt it.
        Library.readHearts(l)?.let { (h, raw) ->
            if (raw.hashCode().toString() != prefs.getString("heartsHash", null)) {
                hearts = h
                prefs.edit().putString("hearts", h.joinToString("\n")).putString("heartsHash", raw.hashCode().toString()).apply()
            }
        }
        health = null
        io.execute { health = try { Library.health(l) } catch (e: Exception) { null } }
        return l
    }

    fun toggleHeart(path: String) {
        hearts = if (path in heartSet) hearts - path else hearts + path
        prefs.edit().putString("hearts", hearts.joinToString("\n")).apply()
        val l = lib ?: return
        val snapshot = hearts
        io.execute {
            val ok = Library.writeHearts(l, snapshot)
            heartsOnCard = ok
            if (ok) prefs.edit().putString("heartsHash", Library.heartsText(snapshot).hashCode().toString()).apply()
        }
    }

    fun heartTracks(): List<Track> = lib?.let { l -> hearts.mapNotNull { l.byPath[it] } } ?: emptyList()
}

/** Decoded cover thumbnails, kept small so a grid of albums scrolls smoothly. */
object Art {
    private val cache = object : LruCache<String, ImageBitmap>(24 * 1024 * 1024) {
        override fun sizeOf(key: String, value: ImageBitmap) = value.width * value.height * 4
    }

    fun peek(uri: Uri, target: Int): ImageBitmap? = cache.get("$uri@$target")

    fun load(ctx: Context, uri: Uri, target: Int): ImageBitmap? {
        val key = "$uri@$target"
        cache.get(key)?.let { return it }
        return try {
            val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            ctx.contentResolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, bounds) }
            var sample = 1
            while (bounds.outWidth / (sample * 2) >= target) sample *= 2
            val opts = BitmapFactory.Options().apply { inSampleSize = sample }
            ctx.contentResolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, opts) }
                ?.asImageBitmap()?.also { cache.put(key, it) }
        } catch (e: Exception) {
            null
        }
    }
}
