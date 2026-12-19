package dev.tudor.appy.ui

import dev.tudor.appy.api.ApiError
import dev.tudor.appy.api.ApiPort
import dev.tudor.appy.api.Message
import dev.tudor.appy.api.Project
import dev.tudor.appy.api.SendMeta
import dev.tudor.appy.settings.Prefs
import dev.tudor.appy.settings.SettingsStore
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class FakeSettings(initial: Prefs) : SettingsStore {
    val state = MutableStateFlow(initial)
    var failWrites = false
    override val prefs = state
    override suspend fun update(f: (Prefs) -> Prefs) {
        if (failWrites) throw java.io.IOException("disk full")
        state.update(f)
    }
}

class FakeApi : ApiPort {
    val sent = mutableListOf<Pair<SendMeta, ByteArray?>>()
    var sendFails: ApiError? = null
    var sendGate: CompletableDeferred<Unit>? = null
    val waits = mutableListOf<Long>()
    val replies = Channel<Result<Pair<List<Message>, Long>>>(Channel.UNLIMITED)
    var heard = ""
    var hearFails: ApiError? = null
    var audioGate: CompletableDeferred<ByteArray>? = null
    val audioAsked = mutableListOf<String>()
    val uploaded = mutableListOf<String>()
    val uploadFails = mutableMapOf<String, ApiError>()
    var pairWith: Result<String> = Result.success("new-token")
    val paired = mutableListOf<Pair<String, String>>()
    var projectList: Result<List<Project>> = Result.success(listOf(Project(null, "General")))

    override suspend fun pair(code: String, name: String): String {
        paired += code to name
        return pairWith.getOrThrow()
    }

    override suspend fun projects(): List<Project> = projectList.getOrThrow()
    override suspend fun hear(wav: ByteArray): String {
        hearFails?.let { throw it }
        return heard
    }

    override suspend fun send(meta: SendMeta, jpeg: ByteArray?): String {
        sent += meta to jpeg
        sendGate?.await()
        sendFails?.let { throw it }
        return "id-${sent.size}"
    }

    override suspend fun wait(since: Long): Pair<List<Message>, Long> {
        waits += since
        return replies.receive().getOrThrow()
    }

    override suspend fun audio(path: String): ByteArray {
        audioAsked += path
        return audioGate?.await() ?: byteArrayOf(7, 7)
    }

    override suspend fun upload(name: String, bytes: ByteArray): String {
        uploaded += name
        uploadFails[name]?.let { throw it }
        return name
    }
}

@OptIn(ExperimentalCoroutinesApi::class)
class MainViewModelTest {
    private val fake = FakeApi()
    private val settings = FakeSettings(Prefs(address = "yeyeye:8005", token = "tok"))
    private val played = mutableListOf<ByteArray>()
    private var stops = 0
    private var playerThrows = false

    /** Which prefs each api() call saw, as production's `{ Api(vm.prefs.value...) }` would. */
    private val apiBuiltWith = mutableListOf<Prefs>()
    private val jpeg = byteArrayOf(1, 2, 3)

    private fun TestScope.vm(): MainViewModel {
        lateinit var vm: MainViewModel
        vm = MainViewModel(
            api = { apiBuiltWith += vm.prefs.value; fake },
            settings = settings,
            player = { if (playerThrows) error("no audio device"); played += it },
            stopVoice = { stops++ },
            scope = backgroundScope,
        )
        runCurrent()
        return vm
    }

    private fun msg(n: Long, thread: String, kind: String = "reply", text: String = "hi", audio: String? = null) =
        Message(n = n, id = "m$n", thread = thread, kind = kind, text = text, audio = audio)

    /** Files for "Save to laptop"; [reads] counts each read, by name. */
    private val reads = mutableListOf<String>()
    private fun files(vararg names: String) = names.map { n -> Outgoing(n) { reads += n; byteArrayOf(1) } }

    private fun mine(vm: MainViewModel) = vm.thread.value.filterIsInstance<ThreadItem.Mine>()
    private fun appy(vm: MainViewModel) = vm.thread.value.filterIsInstance<ThreadItem.Appy>()

    @Test
    fun shootClearsThreadAndSendsInMode() = runTest {
        settings.state.value = settings.state.value.copy(mode = "whiteboard", project = "fifi", voice = true)
        val vm = vm()
        vm.say("before")
        runCurrent()
        val before = fake.sent.single().first.thread

        vm.shoot(jpeg, "")
        runCurrent()

        val (meta, photo) = fake.sent.last()
        assertEquals(SendMeta("whiteboard", "fifi", "", true, meta.thread), meta)
        assertNotEquals(before, meta.thread)
        assertSame(jpeg, photo)
        val item = vm.thread.value.single() as ThreadItem.Mine
        assertSame(jpeg, item.thumb)
        assertEquals(SendState.Sent, item.state)

        vm.setMode("photo")
        runCurrent()
        vm.shoot(jpeg, "how's fifi?")
        runCurrent()
        val photoMeta = fake.sent.last().first
        assertEquals("photo", photoMeta.mode)
        assertNull(photoMeta.project)
        assertEquals("how's fifi?", photoMeta.text)
        assertNotEquals(meta.thread, photoMeta.thread)
        assertEquals("how's fifi?", (vm.thread.value.single() as ThreadItem.Mine).text)
    }

    @Test
    fun sayContinuesTheSameThread() = runTest {
        val vm = vm()
        vm.shoot(jpeg, "look")
        runCurrent()
        vm.say("and this?")
        runCurrent()

        val (first, second) = fake.sent
        assertEquals(SendMeta("text", null, "and this?", false, first.first.thread), second.first)
        assertNull(second.second)
        assertEquals(listOf("look", "and this?"), mine(vm).map { it.text })
        assertNull(mine(vm)[1].thumb)
    }

    @Test
    fun sendFailureKeepsMessageForRetry() = runTest {
        val vm = vm()
        fake.sendFails = ApiError.Unreachable
        vm.shoot(jpeg, "look")
        runCurrent()
        val failed = mine(vm).single()
        assertEquals(SendState.NotSent, failed.state)

        fake.sendFails = null
        vm.retry(failed.localId)
        runCurrent()

        assertEquals(SendState.Sent, mine(vm).single().state)
        assertEquals(2, fake.sent.size)
        assertEquals(fake.sent[0].first, fake.sent[1].first)
        assertArrayEquals(jpeg, fake.sent[1].second)
    }

    @Test
    fun repliesForOtherThreadsAreIgnored() = runTest {
        val vm = vm()
        vm.shoot(jpeg, "look")
        vm.onStart()
        runCurrent()
        val thread = fake.sent.single().first.thread

        fake.replies.send(Result.success(listOf(msg(5, "old-thread", text = "stale"), msg(6, thread, text = "fresh")) to 6L))
        runCurrent()

        assertEquals(listOf(ThreadItem.Appy(6, "reply", "fresh", null)), appy(vm))
    }

    @Test
    fun statusMakesWayForTheReply() = runTest {
        val vm = vm()
        vm.shoot(jpeg, "")
        vm.onStart()
        runCurrent()
        val thread = fake.sent.single().first.thread

        fake.replies.send(Result.success(listOf(msg(1, thread, kind = "status", text = "reading the board…")) to 1L))
        runCurrent()
        assertEquals(listOf("reading the board…"), appy(vm).map { it.text })

        fake.replies.send(Result.success(listOf(msg(2, thread, text = "Filed under Fifi.")) to 2L))
        runCurrent()
        assertEquals(listOf("Filed under Fifi."), appy(vm).map { it.text })
    }

    @Test
    fun voiceOnFetchesAndPlaysAudio() = runTest {
        settings.state.value = settings.state.value.copy(voice = true)
        val vm = vm()
        vm.shoot(jpeg, "look")
        vm.onStart()
        runCurrent()
        val thread = fake.sent.single().first.thread

        fake.replies.send(Result.success(listOf(msg(1, thread, audio = "/api/phone/audio/m1.wav")) to 1L))
        runCurrent()

        assertEquals(listOf("/api/phone/audio/m1.wav"), fake.audioAsked)
        assertArrayEquals(byteArrayOf(7, 7), played.single())
    }

    @Test
    fun voiceOffDoesNot() = runTest {
        val vm = vm()
        vm.shoot(jpeg, "look")
        vm.onStart()
        runCurrent()
        val thread = fake.sent.single().first.thread

        fake.replies.send(Result.success(listOf(msg(1, thread, audio = "/api/phone/audio/m1.wav")) to 1L))
        runCurrent()

        assertTrue(fake.audioAsked.isEmpty())
        assertTrue(played.isEmpty())
        assertEquals(1, appy(vm).size)
    }

    @Test
    fun unauthorizedGoesBackToPairing() = runTest {
        val vm = vm()
        assertFalse(vm.needsPairing.value)
        vm.onStart()
        runCurrent()

        fake.replies.send(Result.failure(ApiError.Unauthorized))
        runCurrent()

        assertTrue(vm.needsPairing.value)
        assertEquals(Prefs(address = "yeyeye:8005", token = null), settings.state.value)
        assertEquals(1, fake.waits.size) // the loop stopped
    }

    @Test
    fun unauthorizedFromASendGoesBackToPairingToo() = runTest {
        val vm = vm()
        fake.sendFails = ApiError.Unauthorized
        vm.shoot(jpeg, "look")
        runCurrent()

        assertTrue(vm.needsPairing.value)
        assertNull(settings.state.value.token)
        assertEquals(SendState.NotSent, mine(vm).single().state)
    }

    @Test
    fun emptyHearingSaysDidntCatchThat() = runTest {
        val vm = vm()
        val texts = mutableListOf<String>()
        vm.heard(byteArrayOf(0), texts::add)
        runCurrent()
        assertEquals("Didn't catch that.", vm.notice.value)
        assertTrue(texts.isEmpty())

        fake.heard = "how's fifi"
        vm.heard(byteArrayOf(0), texts::add)
        runCurrent()
        assertEquals(listOf("how's fifi"), texts)
    }

    @Test
    fun resumeContinuesFromLastSeen() = runTest {
        val vm = vm()
        vm.onStart()
        runCurrent()
        fake.replies.send(Result.success(listOf(msg(1_734_000_000_004, "t")) to 1_734_000_000_004L))
        runCurrent()
        vm.onStop()
        runCurrent()
        val before = fake.waits.size

        vm.onStart()
        runCurrent()

        assertEquals(before + 1, fake.waits.size)
        assertEquals(1_734_000_000_004L, fake.waits.last())
    }

    @Test
    fun onStartTwiceRunsOneLoop() = runTest {
        val vm = vm()
        vm.onStart()
        vm.onStart()
        runCurrent()
        assertEquals(listOf(0L), fake.waits)
    }

    @Test
    fun pollingBacksOffWhenUnreachable() = runTest {
        val vm = vm()
        repeat(4) { fake.replies.send(Result.failure(ApiError.Unreachable)) }
        vm.onStart()
        runCurrent()
        assertEquals(1, fake.waits.size)

        advanceTimeBy(1_999); runCurrent()
        assertEquals(1, fake.waits.size)
        advanceTimeBy(1); runCurrent()
        assertEquals(2, fake.waits.size) // after 2 s
        advanceTimeBy(5_000); runCurrent()
        assertEquals(3, fake.waits.size) // after 5 s more
        advanceTimeBy(9_999); runCurrent()
        assertEquals(3, fake.waits.size)
        advanceTimeBy(1); runCurrent()
        assertEquals(4, fake.waits.size) // after 10 s, the cap
        advanceTimeBy(10_000); runCurrent()
        assertEquals(5, fake.waits.size)

        vm.onStop()
        advanceTimeBy(60_000); runCurrent()
        assertEquals(5, fake.waits.size)
    }

    @Test
    fun togglesPersist() = runTest {
        val vm = vm()
        vm.setVoice(true)
        vm.setHearing(true)
        vm.setMode("whiteboard")
        vm.setProject("fifi")
        runCurrent()
        assertEquals(
            Prefs(address = "yeyeye:8005", token = "tok", hearing = true, voice = true, mode = "whiteboard", project = "fifi"),
            settings.state.value,
        )
        assertEquals(settings.state.value, vm.prefs.value)
    }

    @Test
    fun unpairClearsTokenKeepsAddress() = runTest {
        val vm = vm()
        vm.unpair()
        runCurrent()
        assertTrue(vm.needsPairing.value)
        assertEquals(Prefs(address = "yeyeye:8005", token = null), settings.state.value)
    }

    @Test
    fun pairStoresAddressAndToken() = runTest {
        settings.state.value = Prefs(address = "old:8005", token = null)
        val vm = vm()
        assertTrue(vm.needsPairing.value)
        vm.onStart()
        runCurrent()
        assertTrue(fake.waits.isEmpty()) // no polling while unpaired

        vm.pair("yeyeye:8005", "123456", "Pixel")
        runCurrent()

        assertEquals(listOf("123456" to "Pixel"), fake.paired)
        assertEquals(Prefs(address = "yeyeye:8005", token = null), apiBuiltWith.first()) // the new address, no token
        assertEquals(Prefs(address = "yeyeye:8005", token = "new-token"), settings.state.value)
        assertFalse(vm.needsPairing.value)
        assertEquals(listOf(0L), fake.waits) // started, so polling begins
        assertEquals(listOf(Project(null, "General")), vm.projects.value)
    }

    @Test
    fun pairFailuresSaySo() = runTest {
        settings.state.value = Prefs()
        val vm = vm()
        fake.pairWith = Result.failure(ApiError.Refused(403, "That code didn't work."))
        vm.pair("yeyeye:8005", "000000", "Pixel")
        runCurrent()
        assertEquals("That code didn't work.", vm.notice.value)
        assertTrue(vm.needsPairing.value)

        fake.pairWith = Result.failure(ApiError.Unreachable)
        vm.pair("yeyeye:8005", "000000", "Pixel")
        runCurrent()
        assertEquals("Can't reach Appy at yeyeye:8005.", vm.notice.value)
        assertNull(settings.state.value.token)
        assertEquals("yeyeye:8005", settings.state.value.address)
    }

    @Test
    fun projectsLoadOnStartAndSurviveFailure() = runTest {
        val vm = vm()
        fake.projectList = Result.success(listOf(Project(null, "General"), Project("fifi", "Fifi")))
        vm.onStart()
        runCurrent()
        assertEquals(listOf("General", "Fifi"), vm.projects.value.map { it.title })

        fake.projectList = Result.failure(ApiError.Unreachable)
        vm.refreshProjects()
        runCurrent()
        assertEquals(listOf("General", "Fifi"), vm.projects.value.map { it.title })
    }

    @Test
    fun uploadSavesAllAndSaysSo() = runTest {
        val vm = vm()
        vm.upload(files("a.jpg", "b.jpg", "c.jpg"))
        runCurrent()
        assertEquals(listOf("a.jpg", "b.jpg", "c.jpg"), fake.uploaded)
        assertEquals(UploadState(done = 3, failed = emptyList(), total = 3), vm.uploads.value)
        assertEquals("Saved 3 photos to the laptop", vm.notice.value)
    }

    @Test
    fun uploadFailureRetriesOnlyTheFailed() = runTest {
        val vm = vm()
        fake.uploadFails["b.jpg"] = ApiError.Unreachable
        vm.upload(files("a.jpg", "b.jpg", "c.jpg"))
        runCurrent()
        assertEquals(UploadState(done = 2, failed = listOf("b.jpg"), total = 3), vm.uploads.value)
        assertEquals("Saved 2 of 3. Not saved: b.jpg. Tap to retry", vm.notice.value)

        fake.uploadFails.clear()
        vm.retryUploads()
        runCurrent()
        assertEquals(listOf("a.jpg", "b.jpg", "c.jpg", "b.jpg"), fake.uploaded)
        assertEquals(UploadState(done = 3, failed = emptyList(), total = 3), vm.uploads.value)
        assertEquals("Saved 3 photos to the laptop", vm.notice.value)
    }

    // --- fix round 1 ---

    private fun TestScope.voiceReplyFetching(): Pair<MainViewModel, CompletableDeferred<ByteArray>> {
        settings.state.value = settings.state.value.copy(voice = true)
        val vm = vm()
        vm.shoot(jpeg, "look")
        vm.onStart()
        runCurrent()
        val gate = CompletableDeferred<ByteArray>().also { fake.audioGate = it }
        val thread = fake.sent.single().first.thread
        fake.replies.trySend(Result.success(listOf(msg(1, thread, audio = "/api/phone/audio/m1.wav")) to 1L))
        runCurrent()
        assertEquals(1, fake.audioAsked.size)
        return vm to gate
    }

    @Test
    fun voiceOffDuringTheDownloadPlaysNothing() = runTest {
        val (vm, gate) = voiceReplyFetching()
        vm.setVoice(false)
        runCurrent()
        gate.complete(byteArrayOf(7, 7))
        runCurrent()
        assertTrue(played.isEmpty())
    }

    @Test
    fun aNewShotDuringTheDownloadPlaysNothing() = runTest {
        val (vm, gate) = voiceReplyFetching()
        vm.shoot(jpeg, "another")
        runCurrent()
        gate.complete(byteArrayOf(7, 7))
        runCurrent()
        assertTrue(played.isEmpty())
    }

    @Test
    fun aFailingPlayerIsIgnored() = runTest {
        playerThrows = true
        val (vm, gate) = voiceReplyFetching()
        gate.complete(byteArrayOf(7, 7))
        runCurrent() // runTest fails if the exception escapes into the scope
        assertEquals(1, appy(vm).size)
    }

    @Test
    fun aSettingThatCantBeSavedSaysSo() = runTest {
        val vm = vm()
        settings.failWrites = true
        vm.setVoice(true)
        runCurrent()
        assertEquals("Couldn't save that setting.", vm.notice.value)
        assertFalse(vm.prefs.value.voice)
    }

    @Test
    fun threadAndLastSeenSurviveARestart() = runTest {
        val first = vm()
        first.shoot(jpeg, "")
        first.onStart()
        runCurrent()
        val thread = fake.sent.single().first.thread
        fake.replies.send(Result.success(listOf(msg(50, thread, kind = "status", text = "reading the board…")) to 50L))
        runCurrent()
        first.onStop()
        runCurrent()
        assertEquals(thread, settings.state.value.thread)
        assertEquals(50L, settings.state.value.lastN)

        val second = vm() // the process was killed; a new one over the same store
        second.onStart()
        runCurrent()
        assertEquals(50L, fake.waits.last())
        fake.replies.send(Result.success(listOf(msg(51, thread, text = "Filed under Fifi.")) to 51L))
        runCurrent()
        assertEquals(listOf("Filed under Fifi."), appy(second).map { it.text })
    }

    @Test
    fun aLateUnauthorizedDoesNotWipeANewToken() = runTest {
        val vm = vm()
        val gate = CompletableDeferred<Unit>().also { fake.sendGate = it }
        vm.shoot(jpeg, "look") // in flight with "tok"
        runCurrent()
        settings.state.value = settings.state.value.copy(token = "newer") // re-paired meanwhile
        runCurrent()

        fake.sendFails = ApiError.Unauthorized
        gate.complete(Unit)
        runCurrent()

        assertEquals("newer", settings.state.value.token)
        assertFalse(vm.needsPairing.value)
    }

    @Test
    fun unpairStopsThePollLoop() = runTest {
        val vm = vm()
        vm.onStart()
        runCurrent()
        assertEquals(1, fake.waits.size)
        vm.unpair()
        fake.replies.send(Result.success(emptyList<Message>() to 3L))
        runCurrent()
        assertEquals(1, fake.waits.size)
    }

    @Test
    fun unauthorizedKeepsAnUnrelatedNotice() = runTest {
        val vm = vm()
        fake.uploadFails["b.jpg"] = ApiError.Unreachable
        vm.upload(files("a.jpg", "b.jpg"))
        runCurrent()
        assertEquals("Saved 1 of 2. Not saved: b.jpg. Tap to retry", vm.notice.value)

        fake.hearFails = ApiError.Unauthorized
        vm.heard(byteArrayOf(0)) {}
        runCurrent()
        assertTrue(vm.needsPairing.value)
        assertEquals("Saved 1 of 2. Not saved: b.jpg. Tap to retry", vm.notice.value)
    }

    @Test
    fun uploadsStopAtUnauthorized() = runTest {
        val vm = vm()
        fake.uploadFails["a.jpg"] = ApiError.Unauthorized
        vm.upload(files("a.jpg", "b.jpg", "c.jpg"))
        runCurrent()
        assertEquals(listOf("a.jpg"), fake.uploaded)
        assertEquals(UploadState(done = 0, failed = listOf("a.jpg", "b.jpg", "c.jpg"), total = 3), vm.uploads.value)
        assertTrue(vm.needsPairing.value)
    }

    @Test
    fun loadedOnlyAfterTheFirstRead() = runTest {
        val gate = CompletableDeferred<Prefs>()
        val slow = object : SettingsStore {
            override val prefs = kotlinx.coroutines.flow.flow { emit(gate.await()) }
            override suspend fun update(f: (Prefs) -> Prefs) {}
        }
        val vm = MainViewModel({ fake }, slow, {}, {}, backgroundScope)
        runCurrent()
        assertFalse(vm.loaded.value)
        assertFalse(vm.needsPairing.value)

        gate.complete(Prefs())
        runCurrent()
        assertTrue(vm.loaded.value)
        assertTrue(vm.needsPairing.value)
    }

    @Test
    fun eachFileIsReadOnlyWhenItsSentAndAgainOnRetry() = runTest {
        val vm = vm()
        fake.uploadFails["b.jpg"] = ApiError.Unreachable
        vm.upload(files("a.jpg", "b.jpg", "c.jpg"))
        runCurrent()
        assertEquals(listOf("a.jpg", "b.jpg", "c.jpg"), reads)

        fake.uploadFails.clear()
        vm.retryUploads()
        runCurrent()
        assertEquals(listOf("a.jpg", "b.jpg", "c.jpg", "b.jpg"), reads)
    }

    @Test
    fun aFileThatCantBeReadFailsAndTheRestGoOn() = runTest {
        val vm = vm()
        var bOk = false
        var cReads = 0
        vm.upload(listOf(
            Outgoing("a.jpg") { byteArrayOf(1) },
            Outgoing("b.jpg") { if (bOk) byteArrayOf(2) else throw java.io.IOException("gone") },
            Outgoing("c.jpg") { if (cReads++ == 0) throw OutOfMemoryError("huge") else byteArrayOf(3) },
        ))
        runCurrent()
        assertEquals(listOf("a.jpg"), fake.uploaded)
        assertEquals(UploadState(done = 1, failed = listOf("b.jpg", "c.jpg"), total = 3), vm.uploads.value)
        assertEquals("Saved 1 of 3. Not saved: b.jpg, c.jpg. Tap to retry", vm.notice.value)

        bOk = true
        vm.retryUploads()
        runCurrent()
        assertEquals(listOf("a.jpg", "b.jpg", "c.jpg"), fake.uploaded)
        assertEquals(UploadState(done = 3, failed = emptyList(), total = 3), vm.uploads.value)
    }

    @Test
    fun onlyTheUploadsOwnNoticeOffersRetry() = runTest {
        val vm = vm()
        fake.uploadFails["b.jpg"] = ApiError.Unreachable
        vm.upload(files("a.jpg", "b.jpg"))
        runCurrent()
        assertEquals("Saved 1 of 2. Not saved: b.jpg. Tap to retry", vm.notice.value)
        assertTrue(vm.noticeRetries.value)

        vm.clearNotice()
        assertFalse(vm.noticeRetries.value)

        fake.heard = "" // an unrelated notice while a failed upload is still on record
        vm.heard(byteArrayOf(0)) {}
        runCurrent()
        assertEquals("Didn't catch that.", vm.notice.value)
        assertFalse(vm.noticeRetries.value)
    }

    @Test
    fun aNewNoticeReplacesTheRetryableOne() = runTest {
        val vm = vm()
        fake.uploadFails["a.jpg"] = ApiError.Unreachable
        vm.upload(files("a.jpg"))
        runCurrent()
        assertTrue(vm.noticeRetries.value)

        fake.heard = ""
        vm.heard(byteArrayOf(0)) {}
        runCurrent()
        assertFalse(vm.noticeRetries.value)
    }

    @Test
    fun aFileTooBigOnReadingIsNamedAndNotRetried() = runTest {
        val vm = vm()
        var bigReads = 0
        vm.upload(listOf(
            Outgoing("a.jpg") { byteArrayOf(1) },
            Outgoing("big.jpg") { bigReads++; throw dev.tudor.appy.share.TooBig() },
            Outgoing("c.jpg") { byteArrayOf(3) },
        ))
        runCurrent()
        assertEquals(listOf("a.jpg", "c.jpg"), fake.uploaded)
        assertEquals(UploadState(done = 2, failed = emptyList(), total = 3, tooBig = listOf("big.jpg")), vm.uploads.value)
        assertEquals("Saved 2 of 3. 1 too big.", vm.notice.value)
        assertFalse(vm.noticeRetries.value)

        vm.retryUploads()
        runCurrent()
        assertEquals(1, bigReads)
        assertEquals(listOf("a.jpg", "c.jpg"), fake.uploaded)
    }

    @Test
    fun tooBigAndAFailureTogetherRetryOnlyTheFailure() = runTest {
        val vm = vm()
        var bigReads = 0
        fake.uploadFails["c.jpg"] = ApiError.Unreachable
        vm.upload(listOf(
            Outgoing("a.jpg") { byteArrayOf(1) },
            Outgoing("big.jpg") { bigReads++; throw dev.tudor.appy.share.TooBig() },
            Outgoing("c.jpg") { byteArrayOf(3) },
        ))
        runCurrent()
        assertEquals("Saved 1 of 3. 1 too big. Not saved: c.jpg. Tap to retry", vm.notice.value)
        assertTrue(vm.noticeRetries.value)

        fake.uploadFails.clear()
        vm.retryUploads()
        runCurrent()
        assertEquals(1, bigReads)
        assertEquals(listOf("a.jpg", "c.jpg", "c.jpg"), fake.uploaded)
        assertEquals(UploadState(done = 2, failed = emptyList(), total = 3, tooBig = listOf("big.jpg")), vm.uploads.value)
        assertEquals("Saved 2 of 3. 1 too big.", vm.notice.value)
        assertFalse(vm.noticeRetries.value)
    }

    // --- final fix wave ---

    @Test
    fun aNewShotStopsAReplyAlreadyPlaying() = runTest {
        // The old reply's download can land between the shutter press and the shot being ready.
        val (vm, gate) = voiceReplyFetching()
        gate.complete(byteArrayOf(7, 7))
        runCurrent()
        assertEquals(1, played.size)
        val before = stops // the first shot's own stop

        vm.shoot(jpeg, "another")
        assertEquals(before + 1, stops)

        vm.say("and a reply") // a plain turn leaves the voice alone
        assertEquals(before + 1, stops)
    }

    @Test
    fun theNoticeNamesUpToThreeFailedFiles() = runTest {
        val vm = vm()
        listOf("b.jpg", "c.jpg", "d.jpg", "e.jpg", "f.jpg").forEach { fake.uploadFails[it] = ApiError.Unreachable }
        vm.upload(files("a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg", "f.jpg"))
        runCurrent()
        assertEquals("Saved 1 of 6. Not saved: b.jpg, c.jpg, d.jpg and 2 more. Tap to retry", vm.notice.value)

        fake.uploadFails.remove("e.jpg")
        fake.uploadFails.remove("f.jpg")
        vm.retryUploads()
        runCurrent()
        assertEquals("Saved 3 of 6. Not saved: b.jpg, c.jpg, d.jpg. Tap to retry", vm.notice.value)
    }

    @Test
    fun aFailedFileWithNoNameIsStillCounted() = runTest {
        val vm = vm()
        fake.uploadFails[""] = ApiError.Unreachable
        vm.upload(files("a.jpg", ""))
        runCurrent()
        assertEquals("Saved 1 of 2. Not saved: a photo with no name. Tap to retry", vm.notice.value)
    }

    @Test
    fun aSendThatGetsThroughWakesTheBackedOffPoller() = runTest {
        val vm = vm()
        repeat(2) { fake.replies.send(Result.failure(ApiError.Unreachable)) }
        vm.onStart()
        runCurrent()
        advanceTimeBy(2_000); runCurrent()
        assertEquals(2, fake.waits.size) // failed twice: 5 s to the next try

        advanceTimeBy(1_000); runCurrent()
        vm.say("are you back?")
        runCurrent()
        assertEquals(3, fake.waits.size) // at once, not 4 s later

        val thread = fake.sent.single().first.thread
        fake.replies.send(Result.success(listOf(msg(7, thread, text = "I'm back.")) to 7L))
        runCurrent()
        assertEquals(listOf("I'm back."), appy(vm).map { it.text })
        assertEquals(listOf(0L, 0L, 0L, 7L), fake.waits) // one loop, carrying on
        advanceTimeBy(30_000); runCurrent()
        assertEquals(4, fake.waits.size)
    }

    @Test
    fun aSendLeavesAHealthyOrStoppedPollerAlone() = runTest {
        val vm = vm()
        vm.say("not started")
        runCurrent()
        assertTrue(fake.waits.isEmpty())

        vm.onStart()
        runCurrent()
        vm.say("while it waits")
        runCurrent()
        assertEquals(1, fake.waits.size)
    }

    @Test
    fun aFailedSendDoesNotWakeThePoller() = runTest {
        val vm = vm()
        fake.replies.send(Result.failure(ApiError.Unreachable))
        vm.onStart()
        runCurrent()
        fake.sendFails = ApiError.Unreachable
        vm.say("still away?")
        runCurrent()
        assertEquals(1, fake.waits.size)
        advanceTimeBy(2_000); runCurrent()
        assertEquals(2, fake.waits.size)
    }
}
