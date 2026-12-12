package local.tunes

import android.content.Context
import android.net.Uri
import org.json.JSONObject
import java.io.File
import java.text.Normalizer
import java.util.UUID
import java.util.concurrent.Executors

const val PLAYS_FILE = "Rune/plays.jsonl"

/** Same normalisation as rune-sync's plays.norm_key: NFC, lowercase, single spaces. */
fun songKey(artist: String, album: String, title: String): String =
    listOf(artist, album, title).joinToString("|") {
        Normalizer.normalize(it, Normalizer.Form.NFC).lowercase().trim().replace(Regex("\\s+"), " ")
    }

/**
 * Append-only listening log on the card (`Rune/plays.jsonl`, one JSON object per line, only the phone writes it).
 * Every event is first appended to a spool file in app storage (fsynced), then the spool is appended to the card
 * and emptied, so an event survives the app being killed or the card being away; a retry comes with the next event.
 * A crash between the two steps can repeat a line; the desktop dedupes by dev + ts + path.
 */
class PlayLog(private val ctx: Context) {
    private val prefs = ctx.getSharedPreferences("tunes", Context.MODE_PRIVATE)
    private val spool = File(ctx.filesDir, "plays-pending.jsonl")
    private val io = Executors.newSingleThreadExecutor()

    val device: String = prefs.getString("dev", null) ?: UUID.randomUUID().toString().take(8).also {
        prefs.edit().putString("dev", it).apply()
    }

    private fun fs(): Fs? {
        val r = prefs.getString("root", null) ?: return null
        return runCatching {
            if (prefs.getString("mode", "file") == "saf") SafFs.open(ctx, Uri.parse(r)) else FileFs(File(r))
        }.getOrNull()
    }

    fun line(ts: Long, path: String, key: String, heard: Double, dur: Int, played: Boolean, skipAt: Double): String =
        JSONObject().put("v", 1).put("ts", ts).put("path", path).put("key", key)
            .put("heard", heard).put("dur", dur).put("outcome", if (played) "played" else "skipped")
            .apply { if (!played) put("skip_at", skipAt) }
            .put("dev", device).toString()

    /** Safe to call from the main thread: the disk work happens on a background thread. */
    fun add(line: String) = io.execute {
        try {
            java.io.FileOutputStream(spool, true).use { it.write((line + "\n").toByteArray()); it.fd.sync() }
        } catch (_: Exception) { return@execute }
        flush()
    }

    fun flush() {
        val text = try { if (spool.length() > 0) spool.readText() else return } catch (_: Exception) { return }
        val f = fs() ?: return
        if (f.append(PLAYS_FILE, text)) spool.delete()
    }

    /** Retry whatever is still spooled (card was away earlier). */
    fun retry() = io.execute { flush() }

    /** Block until queued writes are done (service shutting down). */
    fun drain() { io.submit { }.get(3, java.util.concurrent.TimeUnit.SECONDS) }
}
