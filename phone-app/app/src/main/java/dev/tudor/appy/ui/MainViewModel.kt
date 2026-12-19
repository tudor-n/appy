package dev.tudor.appy.ui

import dev.tudor.appy.api.ApiError
import dev.tudor.appy.api.ApiPort
import dev.tudor.appy.api.Message
import dev.tudor.appy.api.Project
import dev.tudor.appy.api.SendMeta
import dev.tudor.appy.settings.Prefs
import dev.tudor.appy.settings.SettingsStore
import dev.tudor.appy.share.TooBig
import java.util.UUID
import kotlin.coroutines.cancellation.CancellationException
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

/**
 * "Save to laptop": [done] of [total] saved so far; [failed] are the names that didn't make it (and
 * can be retried); [tooBig] the ones over the limit (left out for good).
 */
data class UploadState(val done: Int, val failed: List<String>, val total: Int, val tooBig: List<String> = emptyList()) {
    /** Every file has been tried (saved, failed or too big). */
    val finished get() = done + failed.size + tooBig.size >= total
}

/**
 * A file for "Save to laptop": its [name], and [read] to fetch its bytes when it's its turn. [read]
 * throws [TooBig] for a file over the limit: it's named, and not retried.
 */
class Outgoing(val name: String, val read: suspend () -> ByteArray)

/**
 * The phone's side of a conversation with Appy: the thread, sending and retrying, the long-poll
 * loop, hearing, voice playback ([player] plays a reply, [stopVoice] stops it), uploads and pairing.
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
    private val stopVoice: () -> Unit,
    private val scope: CoroutineScope,
) {
    private val _prefs = MutableStateFlow(Prefs())
    private val _thread = MutableStateFlow<List<ThreadItem>>(emptyList())
    private val _needsPairing = MutableStateFlow(false)
    private val _notice = MutableStateFlow<String?>(null)
    private val _projects = MutableStateFlow<List<Project>>(emptyList())
    private val _uploads = MutableStateFlow<UploadState?>(null)
    private val _loaded = MutableStateFlow(false)

    /** The stored settings, mirrored. Defaults until the store's first read. */
    val prefs: StateFlow<Prefs> = _prefs.asStateFlow()
    val thread: StateFlow<List<ThreadItem>> = _thread.asStateFlow()
    /** False until the store's first read, then "there's no token". */
    val needsPairing: StateFlow<Boolean> = _needsPairing.asStateFlow()
    val notice: StateFlow<String?> = _notice.asStateFlow()
    private val _noticeRetries = MutableStateFlow(false)
    /** The current [notice] is an upload's "Tap to retry": [retryUploads] is what tapping does. */
    val noticeRetries: StateFlow<Boolean> = _noticeRetries.asStateFlow()
    val projects: StateFlow<List<Project>> = _projects.asStateFlow()
    val uploads: StateFlow<UploadState?> = _uploads.asStateFlow()
    /** True once the store's first read is in: until then [needsPairing] means nothing yet. */
    val loaded: StateFlow<Boolean> = _loaded.asStateFlow()

    private var threadId: String? = null
    private var nextLocalId = 1L
    private val outgoing = mutableMapOf<Long, Pair<SendMeta, ByteArray?>>()

    private var started = false
    private var poller: Job? = null
    /** The poller is sitting out a failure ([BACKOFF_MS]) rather than waiting on the laptop. */
    private var backingOff = false
    private var lastN = 0L

    private val uploading = Mutex()
    private var unsaved: List<Outgoing> = emptyList()

    init {
        scope.launch {
            settings.prefs.collect {
                if (!_loaded.value) { // where the conversation was when the app last ran
                    if (threadId == null) threadId = it.thread
                    if (lastN == 0L) lastN = it.lastN
                }
                _prefs.value = it
                _needsPairing.value = it.token == null
                _loaded.value = true
            }
        }
    }

    // --- the thread -------------------------------------------------------------------------

    /**
     * A new photo: a new thread, cleared on the phone, sent in the current mode. The last reply's
     * voice stops, even one whose download landed while the shot was being made.
     */
    fun shoot(jpeg: ByteArray, words: String) {
        stopVoice()
        val id = newThread()
        outgoing.clear()
        _thread.value = emptyList()
        val p = _prefs.value
        val project = if (p.mode == "whiteboard") p.project else null
        post(SendMeta(p.mode, project, words, p.voice, id), jpeg)
    }

    /** A plain turn in the same thread (a new thread if nothing was shot yet). */
    fun say(words: String) {
        val id = threadId ?: newThread()
        post(SendMeta("text", null, words, _prefs.value.voice, id), null)
    }

    /** Resends a "not sent" message: the same words, photo and thread. */
    fun retry(localId: Long) {
        val (meta, jpeg) = outgoing[localId] ?: return
        if (mine(localId)?.state != SendState.NotSent) return
        setState(localId, SendState.Sending)
        deliver(localId, meta, jpeg)
    }

    private fun newThread(): String {
        val id = UUID.randomUUID().toString()
        threadId = id
        scope.launch { store { it.copy(thread = id) } }
        return id
    }

    private fun post(meta: SendMeta, jpeg: ByteArray?) {
        val localId = nextLocalId++
        outgoing[localId] = meta to jpeg
        _thread.update { it + ThreadItem.Mine(localId, meta.text, jpeg, SendState.Sending) }
        deliver(localId, meta, jpeg)
    }

    private fun deliver(localId: Long, meta: SendMeta, jpeg: ByteArray?) {
        scope.launch {
            val ok = guard({ it.send(meta, jpeg); true }) { e ->
                if (e is ApiError.Refused) setNotice(e.msg)
                false
            }
            setState(localId, if (ok) SendState.Sent else SendState.NotSent)
            if (ok) laptopIsBack()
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
            _loaded.first { it }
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
                val token = _prefs.value.token
                try {
                    val (messages, last) = api().wait(lastN)
                    failures = 0
                    messages.forEach(::receive)
                    if (last != lastN) {
                        lastN = last
                        store { it.copy(lastN = last) }
                    }
                } catch (e: ApiError.Unauthorized) {
                    if (lostPairing(token)) return@launch
                } catch (e: ApiError) {
                    backingOff = true // cleared here, or by stopPolling if it's cancelled meanwhile
                    delay(BACKOFF_MS[minOf(failures++, BACKOFF_MS.lastIndex)])
                    backingOff = false
                }
            }
        }
    }

    private fun stopPolling() {
        poller?.cancel()
        poller = null
        backingOff = false
    }

    /** A request just got through: a poller sitting out a failure polls again now, not up to 10 s later. */
    private fun laptopIsBack() {
        if (!backingOff || poller?.isActive != true) return
        stopPolling()
        startPolling()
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
            scope.launch {
                val wav = guard({ it.audio(m.audio) }) { null } ?: return@launch
                // The download takes a while: a new shot or 🔊 off since then means silence.
                if (m.thread == threadId && _prefs.value.voice) play(wav)
            }
        }
    }

    private fun play(wav: ByteArray) {
        try {
            player(wav)
        } catch (e: Exception) {
            // No sound this time; the reply is still in the thread.
        }
    }

    // --- hearing ----------------------------------------------------------------------------

    /** Transcribes a hold-to-talk recording on the laptop; the text goes to [onText]. */
    fun heard(wav: ByteArray, onText: (String) -> Unit) {
        scope.launch {
            val text = guard({ it.hear(wav).trim() }) { e ->
                trouble(e)?.let { setNotice(it) }
                null
            } ?: return@launch
            if (text.isEmpty()) setNotice("Didn't catch that.") else onText(text)
        }
    }

    // --- settings ---------------------------------------------------------------------------

    fun setMode(mode: String) = save { it.copy(mode = mode) }
    fun setProject(project: String?) = save { it.copy(project = project) }
    fun setHearing(on: Boolean) = save { it.copy(hearing = on) }
    fun setVoice(on: Boolean) = save { it.copy(voice = on) }

    private fun save(f: (Prefs) -> Prefs) {
        scope.launch { if (!store(f)) setNotice(SAVE_FAILED) }
    }

    /** Writes the settings; false when the store couldn't (a full or broken disk). */
    private suspend fun store(f: (Prefs) -> Prefs): Boolean = try {
        settings.update(f)
        true
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        false
    }

    fun clearNotice() = setNotice(null)

    /** Every notice goes through here, so "Tap to retry" never sticks to a later, unrelated one. */
    private fun setNotice(text: String?, retries: Boolean = false) {
        _noticeRetries.value = retries
        _notice.value = text
    }

    // --- pairing ----------------------------------------------------------------------------

    /** Pairs with Appy at [address] using the code Appy gave; the address is kept either way. */
    fun pair(address: String, code: String, name: String) {
        val addr = address.trim()
        stopPolling()
        scope.launch {
            if (!store { it.copy(address = addr, token = null) }) {
                setNotice(SAVE_FAILED)
                return@launch
            }
            _prefs.first { it.address == addr && it.token == null } // so api() is built for it
            val token = try {
                api().pair(code.trim(), name)
            } catch (e: ApiError) {
                setNotice(if (e is ApiError.Unreachable) "Can't reach Appy at $addr." else e.message)
                return@launch
            }
            if (!store { it.copy(token = token) }) {
                setNotice(SAVE_FAILED)
                return@launch
            }
            _prefs.first { it.token == token }
            setNotice(null)
            if (started) {
                startPolling()
                refreshProjects()
            }
        }
    }

    /** Forgets the token, keeps the address: back to the pairing screen. */
    fun unpair() {
        lostPairing(_prefs.value.token)
    }

    /**
     * A request made with [usedToken] got a 401: back to pairing. Does nothing (false) when the token
     * has changed since, so a late 401 from before a re-pair can't wipe the new token.
     */
    private fun lostPairing(usedToken: String?): Boolean {
        if (usedToken != _prefs.value.token) return false
        _needsPairing.value = true
        stopPolling()
        scope.launch { store { if (it.token == usedToken) it.copy(token = null) else it } }
        return true
    }

    /** The desk's projects for Whiteboard mode; a failure keeps the list as it was. */
    fun refreshProjects() {
        scope.launch { guard({ _projects.value = it.projects() }) {} }
    }

    // --- uploads ----------------------------------------------------------------------------

    /**
     * "Save to laptop": each file as it is, one request each, in order. Each is read only when it's
     * sent and let go after, so a big batch never sits in memory at once.
     */
    fun upload(files: List<Outgoing>) {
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

    private suspend fun sendFiles(files: List<Outgoing>) {
        val failed = mutableListOf<Outgoing>()
        val tooBig = mutableListOf<String>()
        var unpaired = false
        for (file in files) {
            if (unpaired) { // the rest would be refused too
                failed += file
                continue
            }
            val bytes = try {
                file.read()
            } catch (e: CancellationException) {
                throw e
            } catch (e: TooBig) {
                tooBig += file.name
                continue
            } catch (e: Throwable) { // gone, unreadable, OutOfMemoryError: this file fails, the rest go on
                failed += file
                continue
            }
            val ok = guard({ it.upload(file.name, bytes); true }) { e ->
                unpaired = e is ApiError.Unauthorized
                false
            }
            if (ok) _uploads.update { it?.copy(done = it.done + 1) } else failed += file
        }
        unsaved = failed
        val before = _uploads.value!!
        val state = before.copy(failed = failed.map { it.name }, tooBig = before.tooBig + tooBig)
        _uploads.value = state
        val retry = failed.isNotEmpty()
        val text = when {
            !retry && state.tooBig.isEmpty() ->
                if (state.total == 1) "Saved 1 photo to the laptop" else "Saved ${state.total} photos to the laptop"
            else -> buildString {
                append("Saved ${state.done} of ${state.total}.")
                if (state.tooBig.isNotEmpty()) append(" ${state.tooBig.size} too big.")
                if (retry) append(" Not saved: ${listed(state.failed)}. Tap to retry")
            }
        }
        setNotice(text, retries = retry)
    }

    /** The first three [names], then "and N more"; a file with no name is "a photo with no name". */
    private fun listed(names: List<String>): String {
        val shown = names.take(3).joinToString(", ") { it.ifBlank { "a photo with no name" } }
        return if (names.size > 3) "$shown and ${names.size - 3} more" else shown
    }

    // --- errors -----------------------------------------------------------------------------

    /**
     * Runs [block] with a fresh [api]; on an [ApiError] returns [fallback]'s value. Unauthorized also
     * goes back to pairing, if the token it was made with is still the stored one.
     */
    private inline fun <T> guard(block: (ApiPort) -> T, fallback: (ApiError) -> T): T {
        val token = _prefs.value.token
        return try {
            block(api())
        } catch (e: ApiError) {
            if (e is ApiError.Unauthorized) lostPairing(token)
            fallback(e)
        }
    }

    private fun trouble(e: ApiError): String? = when (e) {
        is ApiError.Unreachable -> "Can't reach Appy at ${_prefs.value.address}."
        is ApiError.Unauthorized -> null // the pairing screen says enough
        is ApiError.Refused -> e.msg
    }

    private companion object {
        val BACKOFF_MS = longArrayOf(2_000, 5_000, 10_000)
        const val SAVE_FAILED = "Couldn't save that setting."
    }
}
