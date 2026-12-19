package dev.tudor.appy.ui

import dev.tudor.appy.api.ApiError
import dev.tudor.appy.api.ApiPort
import dev.tudor.appy.api.Message
import dev.tudor.appy.api.Project
import dev.tudor.appy.api.SendMeta
import dev.tudor.appy.settings.Prefs
import dev.tudor.appy.settings.SettingsStore
import java.util.UUID
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/** "Save to laptop": [done] of [total] saved so far; [failed] are the names that didn't make it. */
data class UploadState(val done: Int, val failed: List<String>, val total: Int)

/**
 * The phone's side of a conversation with Appy: the thread, sending and retrying, the long-poll
 * loop, hearing, voice playback, uploads and pairing.
 *
 * A plain class: no Android types, everything runs in [scope]. Its public functions and [scope]
 * are expected on one thread (Main in the app, the test dispatcher in tests).
 *
 * [api] is called afresh for every request so a new address or token takes effect at once. In the
 * app it builds from [prefs]: `{ vm.prefs.value.let { Api(it.address, it.token) } }`; [prefs]
 * already holds a change this class made by the time it calls [api] for it.
 */
class MainViewModel(
    private val api: () -> ApiPort,
    private val settings: SettingsStore,
    private val player: (ByteArray) -> Unit,
    private val scope: CoroutineScope,
) {
    private val _prefs = MutableStateFlow(Prefs())
    private val _thread = MutableStateFlow<List<ThreadItem>>(emptyList())
    private val _needsPairing = MutableStateFlow(false)
    private val _notice = MutableStateFlow<String?>(null)
    private val _projects = MutableStateFlow<List<Project>>(emptyList())
    private val _uploads = MutableStateFlow<UploadState?>(null)

    /** The stored settings, mirrored. Defaults until the store's first read. */
    val prefs: StateFlow<Prefs> = _prefs.asStateFlow()
    val thread: StateFlow<List<ThreadItem>> = _thread.asStateFlow()
    /** False until the store's first read, then "there's no token". */
    val needsPairing: StateFlow<Boolean> = _needsPairing.asStateFlow()
    val notice: StateFlow<String?> = _notice.asStateFlow()
    val projects: StateFlow<List<Project>> = _projects.asStateFlow()
    val uploads: StateFlow<UploadState?> = _uploads.asStateFlow()

    private val loaded = CompletableDeferred<Unit>()

    private var threadId: String? = null
    private var nextLocalId = 1L
    private val outgoing = mutableMapOf<Long, Pair<SendMeta, ByteArray?>>()

    private var started = false
    private var poller: Job? = null
    private var lastN = 0L

    private val uploading = Mutex()
    private var unsaved: List<Pair<String, ByteArray>> = emptyList()

    init {
        scope.launch {
            settings.prefs.collect {
                _prefs.value = it
                _needsPairing.value = it.token == null
                loaded.complete(Unit)
            }
        }
    }

    // --- the thread -------------------------------------------------------------------------

    /** A new photo: a new thread, cleared on the phone, sent in the current mode. */
    fun shoot(jpeg: ByteArray, words: String) {
        val id = UUID.randomUUID().toString()
        threadId = id
        outgoing.clear()
        _thread.value = emptyList()
        val p = _prefs.value
        val project = if (p.mode == "whiteboard") p.project else null
        post(SendMeta(p.mode, project, words, p.voice, id), jpeg)
    }

    /** A plain turn in the same thread (a new thread if nothing was shot yet). */
    fun say(words: String) {
        val id = threadId ?: UUID.randomUUID().toString().also { threadId = it }
        post(SendMeta("text", null, words, _prefs.value.voice, id), null)
    }

    /** Resends a "not sent" message: the same words, photo and thread. */
    fun retry(localId: Long) {
        val (meta, jpeg) = outgoing[localId] ?: return
        if (mine(localId)?.state != SendState.NotSent) return
        setState(localId, SendState.Sending)
        deliver(localId, meta, jpeg)
    }

    private fun post(meta: SendMeta, jpeg: ByteArray?) {
        val localId = nextLocalId++
        outgoing[localId] = meta to jpeg
        _thread.update { it + ThreadItem.Mine(localId, meta.text, jpeg, SendState.Sending) }
        deliver(localId, meta, jpeg)
    }

    private fun deliver(localId: Long, meta: SendMeta, jpeg: ByteArray?) {
        scope.launch {
            val ok = guard({ api().send(meta, jpeg); true }) { e ->
                if (e is ApiError.Refused) _notice.value = e.msg
                false
            }
            setState(localId, if (ok) SendState.Sent else SendState.NotSent)
        }
    }

    private fun mine(localId: Long) =
        _thread.value.firstOrNull { it is ThreadItem.Mine && it.localId == localId } as ThreadItem.Mine?

    // When a new shot has cleared the thread, the item is gone and this does nothing.
    private fun setState(localId: Long, state: SendState) = _thread.update { items ->
        items.map { if (it is ThreadItem.Mine && it.localId == localId) it.copy(state = state) else it }
    }

    // --- polling ----------------------------------------------------------------------------

    /** The app is in front: poll for replies (once paired) and load the projects. */
    fun onStart() {
        started = true
        scope.launch {
            loaded.await()
            if (started && !_needsPairing.value) {
                startPolling()
                refreshProjects()
            }
        }
    }

    /** The app is gone: stop polling. [lastN] is kept, so the next start carries on from it. */
    fun onStop() {
        started = false
        stopPolling()
    }

    private fun startPolling() {
        if (poller?.isActive == true) return
        poller = scope.launch {
            var failures = 0
            while (true) {
                try {
                    val (messages, last) = api().wait(lastN)
                    failures = 0
                    lastN = last
                    messages.forEach(::receive)
                } catch (e: ApiError.Unauthorized) {
                    lostPairing()
                    return@launch
                } catch (e: ApiError) {
                    delay(BACKOFF_MS[minOf(failures++, BACKOFF_MS.lastIndex)])
                }
            }
        }
    }

    private fun stopPolling() {
        poller?.cancel()
        poller = null
    }

    private fun receive(m: Message) {
        if (m.thread != threadId) return
        val item = ThreadItem.Appy(m.n, m.kind, m.text, m.audio)
        _thread.update { items ->
            // A status ("reading the board…") stands in for the answer until it comes.
            val kept = if (m.kind == "status") items else items.filterNot { it is ThreadItem.Appy && it.kind == "status" }
            kept + item
        }
        if (m.kind == "reply" && m.audio != null && _prefs.value.voice) {
            scope.launch { guard({ player(api().audio(m.audio)) }) {} }
        }
    }

    // --- hearing ----------------------------------------------------------------------------

    /** Transcribes a hold-to-talk recording on the laptop; the text goes to [onText]. */
    fun heard(wav: ByteArray, onText: (String) -> Unit) {
        scope.launch {
            val text = guard({ api().hear(wav).trim() }) { e ->
                _notice.value = trouble(e)
                null
            } ?: return@launch
            if (text.isEmpty()) _notice.value = "Didn't catch that." else onText(text)
        }
    }

    // --- settings ---------------------------------------------------------------------------

    fun setMode(mode: String) = save { it.copy(mode = mode) }
    fun setProject(project: String?) = save { it.copy(project = project) }
    fun setHearing(on: Boolean) = save { it.copy(hearing = on) }
    fun setVoice(on: Boolean) = save { it.copy(voice = on) }

    private fun save(f: (Prefs) -> Prefs) {
        scope.launch { settings.update(f) }
    }

    fun clearNotice() {
        _notice.value = null
    }

    // --- pairing ----------------------------------------------------------------------------

    /** Pairs with Appy at [address] using the code Appy gave; the address is kept either way. */
    fun pair(address: String, code: String, name: String) {
        val addr = address.trim()
        scope.launch {
            settings.update { it.copy(address = addr, token = null) }
            _prefs.first { it.address == addr && it.token == null } // so api() is built for it
            val token = try {
                api().pair(code.trim(), name)
            } catch (e: ApiError) {
                _notice.value = if (e is ApiError.Unreachable) "Can't reach Appy at $addr." else e.message
                return@launch
            }
            settings.update { it.copy(token = token) }
            _prefs.first { it.token == token }
            _notice.value = null
            if (started) {
                startPolling()
                refreshProjects()
            }
        }
    }

    /** Forgets the token, keeps the address: back to the pairing screen. */
    fun unpair() = lostPairing()

    private fun lostPairing() {
        _needsPairing.value = true
        stopPolling()
        scope.launch { settings.update { it.copy(token = null) } }
    }

    /** The desk's projects for Whiteboard mode; a failure keeps the list as it was. */
    fun refreshProjects() {
        scope.launch { guard({ _projects.value = api().projects() }) {} }
    }

    // --- uploads ----------------------------------------------------------------------------

    /** "Save to laptop": each file as it is, one request each, in order. */
    fun upload(files: List<Pair<String, ByteArray>>) {
        scope.launch {
            uploading.withLock {
                _uploads.value = UploadState(0, emptyList(), files.size)
                sendFiles(files)
            }
        }
    }

    /** Sends again only the files that failed last time. */
    fun retryUploads() {
        scope.launch {
            uploading.withLock {
                val state = _uploads.value ?: return@withLock
                if (unsaved.isEmpty()) return@withLock
                _uploads.value = state.copy(failed = emptyList())
                sendFiles(unsaved)
            }
        }
    }

    private suspend fun sendFiles(files: List<Pair<String, ByteArray>>) {
        val failed = mutableListOf<Pair<String, ByteArray>>()
        for (file in files) {
            val ok = guard({ api().upload(file.first, file.second); true }) { false }
            if (ok) _uploads.update { it?.copy(done = it.done + 1) } else failed += file
        }
        unsaved = failed
        val state = _uploads.value!!.copy(failed = failed.map { it.first })
        _uploads.value = state
        _notice.value = when {
            failed.isNotEmpty() -> "Saved ${state.done} of ${state.total}. Tap to retry"
            state.total == 1 -> "Saved 1 photo to the laptop"
            else -> "Saved ${state.total} photos to the laptop"
        }
    }

    // --- errors -----------------------------------------------------------------------------

    /** Runs [block]; on an [ApiError] returns [fallback]'s value. Unauthorized also goes back to pairing. */
    private inline fun <T> guard(block: () -> T, fallback: (ApiError) -> T): T = try {
        block()
    } catch (e: ApiError) {
        if (e is ApiError.Unauthorized) lostPairing()
        fallback(e)
    }

    private fun trouble(e: ApiError): String? = when (e) {
        is ApiError.Unreachable -> "Can't reach Appy at ${_prefs.value.address}."
        is ApiError.Unauthorized -> null // the pairing screen says enough
        is ApiError.Refused -> e.msg
    }

    private companion object {
        val BACKOFF_MS = longArrayOf(2_000, 5_000, 10_000)
    }
}
