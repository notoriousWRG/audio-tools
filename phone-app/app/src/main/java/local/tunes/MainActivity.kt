package local.tunes

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.LaunchedEffect
import androidx.core.content.ContextCompat
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

class MainActivity : ComponentActivity() {
    private lateinit var app: AppState

    override fun onResume() {
        super.onResume()
        if (::app.isInitialized) app.refreshAccess()
    }

    private fun openAllFilesSettings() {
        val pkg = Uri.parse("package:$packageName")
        try {
            startActivity(Intent(android.provider.Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, pkg))
        } catch (e: Exception) {
            startActivity(Intent(android.provider.Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION))
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        app = AppState(this)
        resources.getIdentifier("head", "font", packageName).takeIf { it != 0 }?.let {
            HeadFamily = androidx.compose.ui.text.font.FontFamily(androidx.compose.ui.text.font.Font(it))
        }
        Playback.connect(this)

        setContent {
            val notifPerm = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {}
            LaunchedEffect(Unit) {
                if (Build.VERSION.SDK_INT >= 33 &&
                    ContextCompat.checkSelfPermission(this@MainActivity, Manifest.permission.POST_NOTIFICATIONS)
                    != PackageManager.PERMISSION_GRANTED
                ) notifPerm.launch(Manifest.permission.POST_NOTIFICATIONS)
            }

            val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri: Uri? ->
                if (uri != null) {
                    contentResolver.takePersistableUriPermission(
                        uri, Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                    )
                    app.setSafRoot(uri)
                }
            }

            LaunchedEffect(app.root, app.reloadTick, app.allFiles) {
                if (app.root == null) return@LaunchedEffect
                app.status = ""; app.statusHint = ""
                try {
                    app.lib = withContext(Dispatchers.IO) { app.loadAll() }
                    if (app.lib?.tracks.isNullOrEmpty()) app.status = "no music found"; app.statusHint = "nothing playable in this folder."
                } catch (e: Exception) {
                    app.status = "couldn't read your music"; app.statusHint = "is the card in? (${e.javaClass.simpleName})"
                }
            }

            BackHandler(enabled = app.showNow) { app.showNow = false }
            BackHandler(enabled = !app.showNow && app.detail.isEmpty() && app.showSettings) { app.showSettings = false }
            BackHandler(enabled = !app.showNow && app.detail.isNotEmpty()) { app.detail.removeAt(app.detail.size - 1) }

            AppRoot(app, pickFolder = { picker.launch(null) }, openAllFiles = ::openAllFilesSettings)
        }
    }
}
