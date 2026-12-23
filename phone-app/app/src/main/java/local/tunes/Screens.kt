@file:OptIn(ExperimentalFoundationApi::class)

package local.tunes

import androidx.activity.compose.BackHandler
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import kotlin.math.abs
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items as gridItems
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.Role
import androidx.compose.foundation.Image
import androidx.compose.ui.graphics.ColorFilter
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.selected
import androidx.compose.foundation.border
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.media3.common.Player
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/** Everything under the (always-visible) mini player. Overlays sit on top of the pivot so it keeps its scroll state. */
@Composable
fun AppRoot(app: AppState, pickFolder: () -> Unit, openAllFiles: () -> Unit) {
    Box(Modifier.fillMaxSize()) {
    Column(Modifier.fillMaxSize().background(Bg)) {
        Box(Modifier.weight(1f).fillMaxWidth()) {
            val lib = app.lib
            when {
                app.root == null -> StartScreen(app, pickFolder, openAllFiles)
                app.status.isNotEmpty() -> Column(Modifier.fillMaxSize()) {
                    RuneErr(app.status, app.statusHint.ifEmpty { null }, onRetry = { app.reloadTick++ }, modifier = Modifier.weight(1f).fillMaxWidth())
                    PlainRow("choose another folder") { app.forgetRoot() }
                }
                lib == null -> RuneBusy("reading your library…")
                else -> {
                    Pivot(app, lib)
                    val d = app.detail.lastOrNull()
                    if (app.showSettings && d == null) Overlay {
                        Column(Modifier.fillMaxSize()) {
                            Crumb(app.pageName, "settings") { app.showSettings = false }
                            Box(Modifier.weight(1f)) { SettingsPage(app, lib) }
                        }
                    }
                    if (d != null) Overlay {
                        val parent = app.detail.getOrNull(app.detail.size - 2)?.crumb ?: app.pageName
                        Column(Modifier.fillMaxSize()) {
                            Crumb(parent, null) { app.detail.removeAt(app.detail.size - 1) }
                            Box(Modifier.weight(1f)) { DetailScreen(app, lib, d) }
                        }
                    }
                    if (app.showNow) Overlay { NowPlaying(app) }
                }
            }
        }
        if (!app.showNow) MiniPlayer(app)
    }
    app.menu?.let { RowMenuSheet(app, it) }
    }
}

/** Long-press menu: heart (songs only), play next, add to queue. Tap outside or back closes it. */
@Composable
private fun RowMenuSheet(app: AppState, m: RowMenu) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    fun done(msg: String) {
        app.menu = null
        android.widget.Toast.makeText(ctx, msg, android.widget.Toast.LENGTH_SHORT).show()
    }
    BackHandler { app.menu = null }
    Box(
        Modifier.fillMaxSize().background(Color(0xB0000000))
            .clickable(interactionSource = remember { MutableInteractionSource() }, indication = null) { app.menu = null },
        contentAlignment = Alignment.BottomCenter,
    ) {
        Column(
            Modifier.fillMaxWidth().background(Theme.cur.panel)
                .clickable(interactionSource = remember { MutableInteractionSource() }, indication = null) {}
                .padding(top = 6.dp),
        ) {
            BasicText(
                m.title, Modifier.padding(horizontal = 12.dp, vertical = 2.dp),
                style = TextStyle(Dim, 13.sp), maxLines = 1, overflow = TextOverflow.Ellipsis,
            )
            if (m.heart != null) {
                val on = m.heart in app.heartSet
                PlainRow(if (on) "♥\uFE0E unheart" else "♡\uFE0E heart", color = Heart) {
                    app.toggleHeart(m.heart); app.menu = null
                }
            }
            PlainRow("play next", color = Accent) { Playback.enqueue(m.tracks, next = true); done("playing next") }
            PlainRow("add to queue", color = Accent) { Playback.enqueue(m.tracks, next = false); done("added to queue") }
        }
    }
}

@Composable
private fun StartScreen(app: AppState, pickFolder: () -> Unit, openAllFiles: () -> Unit) {
    var tick by remember { mutableStateOf(0) }
    val vols = remember(tick, app.allFiles) { if (app.allFiles) app.volumes() else emptyList() }
    val diag = remember(tick, app.allFiles) { if (app.allFiles) app.volumeDiagnostics() else emptyList() }
    LazyColumn(Modifier.fillMaxSize()) {
        item { Heading("music", "choose where your songs are") }
        if (!app.allFiles) {
            item {
                BasicText(
                    "to open your SD card, Rune needs \"all files access\". tap below, switch it on, then come back.",
                    Modifier.padding(12.dp), style = TextStyle(Color.White, 14.sp),
                )
            }
            item { PlainRow("grant file access", color = Accent, onClick = openAllFiles) }
        } else {
            items(vols, key = { it.absolutePath }) { v ->
                PlainRow(
                    if (v.name == "Music") "phone storage / Music" else "SD card (${v.name})",
                    sub = v.absolutePath,
                ) { app.setFileRoot(v) }
            }
            if (vols.isEmpty()) item {
                BasicText("no SD card found. is it in?", Modifier.padding(12.dp), style = TextStyle(Dim, 14.sp))
            }
            item { PlainRow("look again", onClick = { tick++ }) }
            if (vols.none { it.name != "Music" }) items(diag) {
                BasicText(it, Modifier.padding(horizontal = 12.dp, vertical = 2.dp), style = TextStyle(Dim, 11.sp))
            }
        }
        item { PlainRow("pick a folder instead", sub = "can't be the very top of the card", onClick = pickFolder) }
    }
}

@Composable
private fun Overlay(content: @Composable () -> Unit) {
    Box(
        Modifier.fillMaxSize().background(Bg)
            .clickable(interactionSource = remember { MutableInteractionSource() }, indication = null) {}
    ) { content() }
}

// genres sits between playlists and artists, so it is one swipe from the start page; hidden when the card has no genre tags
private fun pagesFor(lib: Lib) =
    if (lib.genres.isEmpty()) listOf("playlists", "artists", "albums", "songs")
    else listOf("playlists", "genres", "artists", "albums", "songs")

@Composable
private fun Pivot(app: AppState, lib: Lib) {
    val pages = pagesFor(lib)
    val start = pages.indexOf("artists")   // the app opens on artists
    val pager = rememberPagerState(initialPage = start, pageCount = { pages.size })
    val head = rememberLazyListState(initialFirstVisibleItemIndex = start)
    val scope = rememberCoroutineScope()
    // the header jumps to the lit word instead of gliding there (calm: no auto-scrolling)
    LaunchedEffect(pager.currentPage) { head.scrollToItem(pager.currentPage); app.pageName = pages[pager.currentPage] }
    Column(Modifier.fillMaxSize()) {
      Row(Modifier.fillMaxWidth().padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        LazyRow(modifier = Modifier.weight(1f), state = head) {
            itemsIndexed(pages) { i, name ->
                val on = pager.currentPage == i
                BasicText(
                    name,
                    Modifier.clickable { scope.launch { pager.animateScrollToPage(i) } }
                        .padding(start = 12.dp, end = 4.dp),
                    style = if (on) TextStyle(brush = AuroraBrush, fontSize = 30.sp, fontWeight = FontWeight.Light, fontFamily = HeadFamily)
                    else TextStyle(color = Theme.cur.tabOff, fontSize = 30.sp, fontWeight = FontWeight.Light, fontFamily = HeadFamily),
                    maxLines = 1,
                )
            }
        }
        Image(
            painterResource(R.drawable.ic_gear), "settings",
            Modifier.size(48.dp).clickable(role = Role.Button) { app.showSettings = true }.padding(12.dp),
            colorFilter = ColorFilter.tint(if (app.showSettings) Accent else Dim),
        )
      }
      StatusLine(app)
        HorizontalPager(pager, Modifier.weight(1f).fillMaxWidth()) { page ->
            when (pages[page]) {
                "playlists" -> PlaylistsPage(app)
                "genres" -> GenresPage(app, lib)
                "artists" -> ArtistsPage(app, lib)
                "albums" -> AlbumsPage(app, lib)
                "songs" -> SongsPage(app, lib)
                else -> {}
            }
        }
    }
}

/** Where you are on a detail or settings page: a labelled way back, then the page's name (same crumb as the web page). */
@Composable
private fun Crumb(parent: String, here: String?, onBack: () -> Unit) {
    Row(Modifier.fillMaxWidth().heightIn(min = 48.dp), verticalAlignment = Alignment.CenterVertically) {
        BasicText(
            "← $parent",
            Modifier.heightIn(min = 48.dp).clickable(role = Role.Button, onClickLabel = "back to $parent") { onBack() }
                .padding(horizontal = Tok.S3.dp).wrapContentHeight(Alignment.CenterVertically),
            style = TextStyle(Accent, 15.sp), maxLines = 1,
        )
        if (here != null) BasicText("› $here", Modifier.weight(1f).padding(end = Tok.S3.dp), style = TextStyle(Dim, 15.sp), maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

/** One quiet line under the header, only when the card needs attention. Words and a shape, never colour alone; tap opens settings. */
@Composable
private fun StatusLine(app: AppState) {
    val text = when (val h = app.health) {
        is LibHealth.Stale -> "△ card is out of date: run a sync"
        LibHealth.OldFormat -> "△ card is from an older sync: run a sync"
        else -> return
    }
    BasicText(
        text, Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable(role = Role.Button) { app.showSettings = true }
            .padding(horizontal = Tok.S3.dp).wrapContentHeight(Alignment.CenterVertically),
        style = TextStyle(Dim, 13.sp), maxLines = 2,
    )
}

@Composable
private fun GenresPage(app: AppState, lib: Lib) {
    LazyColumn(Modifier.fillMaxSize()) {
        items(lib.genres, key = { it.name }) { g ->
            PlainRow(g.name, trailing = g.artists.size.toString(), onLong = { app.groupMenu(g.name, g.tracks) }) { app.detail += Detail.OfGenre(g) }
        }
    }
}

@Composable
private fun ArtistsPage(app: AppState, lib: Lib) {
    val state = rememberLazyListState()
    val scope = rememberCoroutineScope()
    val starts = remember(lib) {
        LinkedHashMap<Char, Int>().also { m -> lib.artists.forEachIndexed { i, a -> m.putIfAbsent(letterOf(sortKey(a.name)), i) } }
    }
    Box(Modifier.fillMaxSize()) {
        LazyColumn(Modifier.fillMaxSize(), state = state, contentPadding = PaddingValues(end = 22.dp)) {
            items(lib.artists, key = { it.name }) { a ->
                PlainRow(a.name, onLong = { app.groupMenu(a.name, a.albums.flatMap { it.tracks }) }) { app.detail += Detail.OfArtist(a) }
            }
        }
        LetterStrip(starts.keys.toList(), Modifier.align(Alignment.CenterEnd)) { c ->
            starts[c]?.let { scope.launch { state.scrollToItem(it) } }
        }
    }
}

@Composable
private fun AlbumsPage(app: AppState, lib: Lib) {
    LazyVerticalGrid(
        GridCells.Fixed(2), Modifier.fillMaxSize(),
        contentPadding = PaddingValues(8.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        gridItems(lib.albums, key = { it.tracks.first().path }) { al ->
            Column(Modifier.combinedClickable(onClick = { app.detail += Detail.OfAlbum(al) }, onLongClick = { app.groupMenu(al.name, al.tracks) })) {
                CoverArt(al.cover, Modifier.fillMaxWidth().aspectRatio(1f), 240)
                BasicText(al.name, Modifier.padding(top = 3.dp), style = TextStyle(Color.White, 13.sp), maxLines = 2, overflow = TextOverflow.Ellipsis)
                BasicText(al.artist, style = TextStyle(Dim, 11.sp), maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
    }
}

@Composable
private fun SongsPage(app: AppState, lib: Lib) {
    var q by rememberSaveable { mutableStateOf("") }
    val searching = q.isNotBlank()
    val shown = remember(q, lib) {
        if (!searching) lib.tracks else {
            val words = q.lowercase().split(' ').filter { it.isNotEmpty() }
            lib.tracks.filter { t ->
                val hay = "${t.title} ${t.artist} ${t.trackArtist} ${t.album}".lowercase()
                words.all { it in hay }
            }
        }
    }
    val state = rememberLazyListState()
    val scope = rememberCoroutineScope()
    val starts = remember(shown) {
        LinkedHashMap<Char, Int>().also { m -> shown.forEachIndexed { i, t -> m.putIfAbsent(letterOf(t.title), i + 2) } }
    }
    Box(Modifier.fillMaxSize()) {
        LazyColumn(Modifier.fillMaxSize(), state = state, contentPadding = PaddingValues(end = if (searching) 0.dp else 22.dp)) {
            item { SearchBox(q) { q = it } }
            item {
                if (searching) ActionRow("play results" to { Playback.play(shown, 0) }, "shuffle" to { Playback.shuffleAll(shown) })
                else ActionRow("shuffle all" to { Playback.shuffleAll(lib.tracks) })
            }
            if (searching && shown.isEmpty()) item {
                EmptyNote("nothing matches: try fewer words.")
            }
            itemsIndexed(shown, key = { _, t -> t.path }) { i, t ->
                TrackRow(t, true, t.path in app.heartSet, onClick = { Playback.play(shown, i) }, onLong = { app.songMenu(t) })
            }
        }
        if (!searching) LetterStrip(starts.keys.toList(), Modifier.align(Alignment.CenterEnd)) { c ->
            starts[c]?.let { scope.launch { state.scrollToItem(it) } }
        }
    }
}

@Composable
private fun PlaylistsPage(app: AppState) {
    LazyColumn(Modifier.fillMaxSize()) {
        item {
            val h = app.heartTracks()
            PlainRow("♥\uFE0E hearts", trailing = h.size.toString(), color = Accent, onLong = { app.groupMenu("hearts", h) }) {
                app.detail += Detail.OfList("hearts", songsLabel(h.size), h)
            }
        }
        items(app.playlists, key = { it.name }) { p ->
            PlainRow(
                p.name, sub = if (p.missing > 0) "${p.missing} not found on card" else null,
                trailing = p.tracks.size.toString(), onLong = { app.groupMenu(p.name, p.tracks) },
            ) { app.detail += Detail.OfList(p.name, songsLabel(p.tracks.size), p.tracks) }
        }
        if (app.playlists.isEmpty()) item {
            EmptyNote("no playlists on the card yet: add some in Rune desktop and sync.")
        }
    }
}

@Composable
private fun Warn(text: String) {
    BasicText(
        "△ $text", Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp).padding(10.dp),
        style = TextStyle(Dim, 14.sp),
    )
}

@Composable
private fun SettingsPage(app: AppState, lib: Lib) {
    LazyColumn(Modifier.fillMaxSize()) {
        when (val h = app.health) {
            is LibHealth.Stale -> item {
                Warn("the card has ${songsLabel(h.onCard)} but library.json lists ${h.listed}. it is out of date: run a sync in rune-sync.")
            }
            LibHealth.OldFormat -> item {
                Warn("library.json is from an older rune-sync (no genres). run a sync to update it.")
            }
            else -> {}
        }
        item { PlainRow("change music folder", onClick = { app.forgetRoot() }) }
        item { PlainRow("rescan library", onClick = { app.rescan() }) }
        item {
            BasicText(
                "${lib.tracks.size} songs · ${lib.albums.size} albums · ${lib.artists.size} artists",
                Modifier.padding(horizontal = 12.dp, vertical = 8.dp), style = TextStyle(Dim, 13.sp),
            )
        }
        item {
            val msg = when (app.heartsOnCard) {
                true -> "hearts are saved to Playlists/$HEARTS_FILE on the card."
                false -> "couldn't write hearts to the card (re-pick the folder and allow access). they are kept on the phone."
                null -> "hearts (long-press a song, or the ♥ on now playing) save to Playlists/$HEARTS_FILE on the card."
            }
            BasicText(msg, Modifier.padding(horizontal = 12.dp, vertical = 8.dp), style = TextStyle(Dim, 13.sp))
        }
        item {
            val stamp = if (lib.generated > 0)
                java.text.DateFormat.getDateTimeInstance(java.text.DateFormat.MEDIUM, java.text.DateFormat.SHORT)
                    .format(java.util.Date(lib.generated * 1000))
            else "unknown (no library.json on the card)"
            BasicText("card last synced: $stamp", Modifier.padding(horizontal = 12.dp, vertical = 8.dp), style = TextStyle(Dim, 13.sp))
        }
        item {
            BasicText("theme", Modifier.padding(start = 12.dp, top = 12.dp), style = TextStyle(brush = AuroraBrush, fontSize = 22.sp, fontWeight = FontWeight.Light, fontFamily = HeadFamily))
        }
        items(Palettes.all) { p ->
            val on = Theme.cur === p
            Row(
                Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable { app.setTheme(p) }
                    .semantics { role = Role.RadioButton; selected = on }.padding(horizontal = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                BasicText(if (on) "◆" else "◇", Modifier.width(24.dp), style = TextStyle(p.accent, 16.sp))
                BasicText(p.label, Modifier.weight(1f), style = TextStyle(if (on) p.accent else Color.White, 17.sp))
                for (c in listOf(p.accent, p.mid, p.end, p.bg)) Box(Modifier.padding(start = 4.dp).size(16.dp).background(c).border(1.dp, Color(0x66FFFFFF)))
            }
        }
        item {
            BasicText("rune 0.4", Modifier.padding(horizontal = 12.dp, vertical = 8.dp), style = TextStyle(Color(0xFF555555), 12.sp))
        }
    }
}

@Composable
private fun DetailScreen(app: AppState, lib: Lib, d: Detail) {
    when (d) {
        is Detail.OfArtist -> LazyColumn(Modifier.fillMaxSize()) {
            item { Heading(d.artist.name, "${d.artist.albums.size} ${if (d.artist.albums.size == 1) "album" else "albums"}") }
            item {
                val all = d.artist.albums.flatMap { it.tracks }
                ActionRow("play all" to { Playback.play(all, 0) }, "shuffle" to { Playback.shuffleAll(all) })
            }
            items(d.artist.albums, key = { it.tracks.first().path }) { al ->
                Row(
                    Modifier.fillMaxWidth().heightIn(min = 56.dp)
                        .combinedClickable(onClick = { app.detail += Detail.OfAlbum(al) }, onLongClick = { app.groupMenu(al.name, al.tracks) })
                        .padding(horizontal = 12.dp, vertical = 4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    CoverArt(al.cover, Modifier.size(44.dp), 120)
                    Column(Modifier.weight(1f).padding(start = 10.dp)) {
                        BasicText(al.name, style = TextStyle(Color.White, 16.sp), maxLines = 2, overflow = TextOverflow.Ellipsis)
                        BasicText(songsLabel(al.tracks.size), style = TextStyle(Dim, 12.sp))
                    }
                }
            }
        }

        is Detail.OfGenre -> LazyColumn(Modifier.fillMaxSize()) {
            item { Heading(d.genre.name, "${d.genre.artists.size} ${if (d.genre.artists.size == 1) "artist" else "artists"} · ${songsLabel(d.genre.tracks.size)}") }
            item { ActionRow("play all" to { Playback.play(d.genre.tracks, 0) }, "shuffle" to { Playback.shuffleAll(d.genre.tracks) }) }
            items(d.genre.artists, key = { it.name }) { a ->
                // the artist page from here only holds this genre's songs (an artist can be in several genres)
                PlainRow(a.name, onLong = { app.groupMenu(a.name, a.onlyIn(d.genre).albums.flatMap { it.tracks }) }) { app.detail += Detail.OfArtist(a.onlyIn(d.genre)) }
            }
        }

        is Detail.OfAlbum -> {
            val al = d.album
            LazyColumn(Modifier.fillMaxSize()) {
                item {
                    Box(Modifier.fillMaxWidth().padding(top = 8.dp), contentAlignment = Alignment.Center) {
                        CoverArt(al.cover, Modifier.size(130.dp), 400)
                    }
                    Heading(al.name, al.artist)
                    ActionRow("play all" to { Playback.play(al.tracks, 0) }, "shuffle" to { Playback.shuffleAll(al.tracks) })
                }
                itemsIndexed(al.tracks, key = { _, t -> t.path }) { i, t ->
                    val multi = al.tracks.any { it.disc > 1 }
                    if (multi && (i == 0 || al.tracks[i - 1].disc != t.disc)) {
                        BasicText(
                            if (t.disc > 0) "disc ${t.disc}" else "other",
                            Modifier.padding(start = 12.dp, end = 12.dp, top = 10.dp, bottom = 2.dp),
                            style = TextStyle(Accent, 13.sp),
                        )
                    }
                    TrackRow(
                        t, al.tracks.any { it.trackArtist.isNotBlank() && it.trackArtist != it.artist },
                        t.path in app.heartSet, lead = if (t.number > 0) t.number.toString() else null,
                        onClick = { Playback.play(al.tracks, i) }, onLong = { app.songMenu(t) },
                    )
                }
            }
        }

        is Detail.OfList -> LazyColumn(Modifier.fillMaxSize()) {
            item {
                Heading(d.title, d.sub)
                if (d.tracks.isEmpty()) {
                    EmptyNote("nothing here yet: long-press a song to heart it.")
                } else {
                    ActionRow("play all" to { Playback.play(d.tracks, 0) }, "shuffle" to { Playback.shuffleAll(d.tracks) })
                }
            }
            itemsIndexed(d.tracks) { i, t ->
                TrackRow(t, true, t.path in app.heartSet, onClick = { Playback.play(d.tracks, i) }, onLong = { app.songMenu(t) })
            }
        }
    }
}

@Composable
fun NowPlaying(app: AppState) {
    val item = Playback.item
    if (item == null) {
        Message("now playing", "nothing playing. pick a song.") { app.showNow = false }
        return
    }
    var showQueue by remember { mutableStateOf(false) }
    var pos by remember { mutableLongStateOf(0L) }
    var dur by remember { mutableLongStateOf(0L) }
    LaunchedEffect(item.mediaId, Playback.isPlaying) {
        while (true) {
            pos = Playback.position()
            dur = Playback.duration()
            delay(400)
        }
    }
    val md = item.mediaMetadata
    val path = item.mediaId

    BackHandler(enabled = showQueue) { showQueue = false }
    if (showQueue) {
        QueueScreen { showQueue = false }
        return
    }

    BoxWithConstraints(Modifier.fillMaxSize()) {
        val art = (maxHeight - 250.dp).coerceIn(70.dp, maxWidth - 24.dp)
        Column(Modifier.fillMaxSize().padding(horizontal = 12.dp), horizontalAlignment = Alignment.CenterHorizontally) {
            Spacer(Modifier.height(6.dp))
            // art + title slide away with the finger: left = next song, right = previous, down = leave now playing
            val slide = remember { Animatable(0f) }
            val scope = rememberCoroutineScope()
            Column(
                Modifier.fillMaxWidth()
                    .pointerInput(Unit) {
                        var dx = 0f
                        var dy = 0f
                        detectDragGestures(
                            onDragStart = { dx = 0f; dy = 0f; scope.launch { slide.stop() } },
                            onDragCancel = { scope.launch { slide.animateTo(0f) } },
                            onDragEnd = {
                                val w = size.width.toFloat()
                                val dir = if (dx < 0) 1 else -1                       // 1 = next
                                val can = if (dir == 1) Playback.canNext() else Playback.canPrev()
                                when {
                                    abs(dy) > abs(dx) && dy > 70.dp.toPx() -> app.showNow = false
                                    abs(dx) > abs(dy) && abs(dx) > 56.dp.toPx() && can -> scope.launch {
                                        slide.animateTo(-dir * w, tween(120))
                                        if (dir == 1) Playback.next() else Playback.prevTrack()
                                        slide.snapTo(dir * w)
                                        slide.animateTo(0f, tween(180))
                                    }
                                    else -> scope.launch { slide.animateTo(0f, tween(150)) }
                                }
                            },
                        ) { change, d ->
                            change.consume()
                            dx += d.x; dy += d.y
                            if (abs(dx) > abs(dy)) scope.launch { slide.snapTo(dx / 2) }   // resists a little, so a swipe feels deliberate
                        }
                    }
                    .graphicsLayer { translationX = slide.value; alpha = 1f - 0.5f * abs(slide.value) / size.width.coerceAtLeast(1f) },
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                CoverArt(md.artworkUri, Modifier.size(art), 500)
                Spacer(Modifier.height(6.dp))
                BasicText(
                    md.title?.toString() ?: "", Modifier.fillMaxWidth(),
                    style = TextStyle(Color.White, 18.sp), maxLines = 2, overflow = TextOverflow.Ellipsis,
                )
                BasicText(
                    listOfNotNull(md.artist, md.albumTitle).joinToString(" · "), Modifier.fillMaxWidth(),
                    style = TextStyle(Dim, 13.sp), maxLines = 1, overflow = TextOverflow.Ellipsis,
                )
            }
            SeekBar(pos, dur) { Playback.seekTo(it); pos = it }
            Row(Modifier.fillMaxWidth()) {
                BasicText(fmtTime(pos), style = TextStyle(Dim, 11.sp))
                Spacer(Modifier.weight(1f))
                BasicText(fmtTime(dur), style = TextStyle(Dim, 11.sp))
            }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly, verticalAlignment = Alignment.CenterVertically) {
                IconBtn(Ic.Prev, 52.dp) { Playback.prev() }
                IconBtn(if (Playback.isPlaying) Ic.Pause else Ic.Play, 60.dp, ring = true) { Playback.toggle() }
                IconBtn(Ic.Next, 52.dp) { Playback.next() }
            }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                OptIcon(R.drawable.ic_shuffle, if (Playback.shuffle) "Shuffle on" else "Shuffle off", Playback.shuffle) { Playback.toggleShuffle() }
                OptIcon(
                    if (Playback.repeat == Player.REPEAT_MODE_ONE) R.drawable.ic_repeat_one else R.drawable.ic_repeat,
                    when (Playback.repeat) { Player.REPEAT_MODE_ONE -> "Repeat one"; Player.REPEAT_MODE_ALL -> "Repeat all"; else -> "Repeat off" },
                    Playback.repeat != Player.REPEAT_MODE_OFF,
                ) { Playback.cycleRepeat() }
                val hearted = path in app.heartSet
                OptIcon(
                    if (hearted) R.drawable.ic_heart_filled else R.drawable.ic_heart, if (hearted) "Unheart" else "Heart", hearted,
                    tint = if (hearted) Heart else Dim,
                ) { app.toggleHeart(path) }
                OptIcon(R.drawable.ic_queue, "Queue", false) { showQueue = true }
            }
        }
    }
}

@Composable
fun QueueOp(icon: Int, label: String, color: Color = Accent, onClick: () -> Unit) {
    Row(
        Modifier.clickable { onClick() }.heightIn(min = 44.dp).padding(end = 16.dp).semantics { contentDescription = "Move $label".takeIf { label != "remove" } ?: "Remove from queue" },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        RuneIcon(icon, color, 18.dp)
        BasicText(label, Modifier.padding(start = 6.dp).wrapContentWidth(unbounded = true), style = TextStyle(color, 15.sp), maxLines = 1, softWrap = false)
    }
}
