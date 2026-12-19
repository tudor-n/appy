# Phone v1, PR 3: the Android app — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A native Android app for Tudor's Galaxy A36 that pairs with Appy over Tailscale. It takes a photo in Whiteboard or Photo mode, with typed or spoken words, sends it, and shows Appy's reply in a short thread. It plays his voice when 🔊 is on. Photos from the gallery, or shared from any app, can be saved to the laptop at full quality (AirDrop-style), or one of them sent to Appy.

**Architecture:** One-activity Kotlin app with Jetpack Compose. The parts:
- `api/` (OkHttp + kotlinx.serialization): the PR 2 HTTP API.
- `settings/` (DataStore): the address, token, toggles, mode and project.
- `ui/MainViewModel`: the thread, the send and retry flow, the long-poll loop.
- `camera/` (CameraX preview + `ImageCapture`, scaled to 3000 px).
- `audio/` (`AudioRecord` hold-to-talk to a 16 kHz WAV; `MediaPlayer` for replies).
- `ui/` screens: pairing, then main.

Everything testable without a device is plain Kotlin with fakes, run by `./gradlew testDebugUnitTest`.

**Tech Stack:**
- Kotlin, Jetpack Compose (Material 3), CameraX, OkHttp, kotlinx.serialization, kotlinx.coroutines and DataStore Preferences.
- Tests: JUnit 4, kotlinx-coroutines-test, OkHttp MockWebServer.
- Build: Gradle wrapper with the Android Gradle Plugin, newest stable versions at build time, pinned in `gradle/libs.versions.toml`.

**Spec:** `docs/superpowers/specs/2026-12-19-phone-app-design.md` (section "The app"). **API:** `docs/superpowers/plans/2026-12-19-phone-2-server.md` Tasks 3–4 (the routes, bodies, message shape).

## Global Constraints

- Lives in `phone-app/` in this repo. Package `dev.tudor.appy`, app name "Appy". `minSdk` 29, `targetSdk` and `compileSdk` the newest platform installed.
- Talks only to the paired address, plain HTTP over Tailscale. `network_security_config.xml` permits cleartext only for `yeyeye` and `100.105.113.82`. Nothing else is cleartext.
- Every call but `pair` sends `Authorization: Bearer <token>`.
- Photos: the long side at most **3000 px**, JPEG quality **90**, base64 in the JSON body.
- Recording: **16 kHz mono 16-bit PCM WAV**, at most **30 s** (it stops by itself at 30 s).
- The toggles (🎤 hearing, 🔊 voice), the mode and the project keep their last setting.
- Long-poll only while the activity is started. No background service, no notifications.
- `.gitignore`: `phone-app/.gradle/`, `phone-app/build/`, `phone-app/app/build/`, `phone-app/local.properties`, `*.apk`.
- **The Android SDK goes in `~/Android/Sdk`. Tudor's OK is asked before installing it and accepting its licences (Task 1, Step 1). It's not assumed.**

## Review Focus

1. **Appy unreachable** (laptop asleep, Tailscale off): the message stays in the thread as "not sent · tap to retry", with the photo still there, and the app doesn't freeze. → Task 3 `sendFailureKeepsMessageForRetry`.
2. **A reply for an old thread arriving after a new photo:** it's dropped, not shown under the new photo. → Task 3 `repliesForOtherThreadsAreIgnored`.
3. **The token revoked or the pairing file deleted on the laptop** (401): back to the pairing screen, with the address kept. → Task 3 `unauthorizedGoesBackToPairing`.
4. **A 0.3-second tap on the mic** (nothing said): "Didn't catch that.", and the box is left as it was. → Task 3 `emptyHearingSaysDidntCatchThat`.
5. **The app put in the background mid-poll and resumed:** polling resumes from the last `n` seen, and a reply that came meanwhile shows. → Task 3 `resumeContinuesFromLastSeen`.

---

### Task 1: The toolchain and an empty app that builds

**Files:**
- Create: `phone-app/settings.gradle.kts`, `phone-app/build.gradle.kts`, `phone-app/gradle/libs.versions.toml`, `phone-app/gradlew` + `gradle/wrapper/*`, `phone-app/app/build.gradle.kts`, `phone-app/app/src/main/AndroidManifest.xml`, `phone-app/app/src/main/java/dev/tudor/appy/MainActivity.kt`, `phone-app/app/src/main/res/xml/network_security_config.xml`, the launcher icon (Appy's mascot, from `appy-ui`'s drawing or a screenshot of it)
- Modify: `.gitignore`

- [ ] **Step 1: Ask Tudor:** "OK to install the Android command-line SDK in `~/Android/Sdk` and accept Google's SDK licences?" Stop here until he says yes.
- [ ] **Step 2: Install.** Download the command-line tools into `~/Android/Sdk/cmdline-tools/latest`. Then run `sdkmanager "platform-tools" "platforms;android-<newest>" "build-tools;<newest>"` and `yes | sdkmanager --licenses`. Write `phone-app/local.properties` with `sdk.dir`.
- [ ] **Step 3: Scaffold.** Generate the Gradle wrapper with sdkman's `gradle wrapper`. Create a Compose activity that shows "Appy". The manifest has `CAMERA`, `RECORD_AUDIO` and `INTERNET` permissions and `android:networkSecurityConfig`.
- [ ] **Step 4: Build.** Run: `cd phone-app && ./gradlew assembleDebug testDebugUnitTest`. Expected: `BUILD SUCCESSFUL`, `app/build/outputs/apk/debug/app-debug.apk` exists.
- [ ] **Step 5: Commit** `git commit -m "feat(phone-app): an empty Compose app that builds"`.

### Task 2: The API client

**Files:**
- Create: `phone-app/app/src/main/java/dev/tudor/appy/api/Api.kt`, `Models.kt`
- Test: `phone-app/app/src/test/java/dev/tudor/appy/api/ApiTest.kt`

**Interfaces:**
- Produces:
  ```kotlin
  sealed class ApiError : Exception() { object Unreachable; object Unauthorized; data class Refused(val code: Int, val msg: String) }
  @Serializable data class Project(val slug: String?, val title: String)
  @Serializable data class Message(val n: Long,  /* wall-clock-seeded, > Int range */ val id: String, val thread: String,
                                   val kind: String /* status|reply|error */, val text: String, val audio: String? = null)
  @Serializable data class SendMeta(val mode: String /* whiteboard|photo|text */, val project: String?,
                                    val text: String, val voice: Boolean, val thread: String)
  interface ApiPort { /* the six suspend funs below */ }   // the view model's seam (Task 3)
  class Api(baseUrl: String, token: String?, client: OkHttpClient = default()) : ApiPort {
      suspend fun pair(code: String, name: String): String           // token
      suspend fun projects(): List<Project>
      suspend fun hear(wav: ByteArray): String
      suspend fun send(meta: SendMeta, jpeg: ByteArray?): String     // message id
      suspend fun wait(since: Long): Pair<List<Message>, Long>       // messages, last (Long: the hub seeds n from wall-clock ms)
      suspend fun audio(path: String): ByteArray
      suspend fun upload(name: String, bytes: ByteArray): String      // the saved name
  }
  ```
  An IOException becomes `Unreachable`. 401 becomes `Unauthorized`, and other 4xx/5xx become `Refused`. `wait` uses a 35 s read timeout (the server holds it 25 s). The others use 15 s, and `send` 60 s.

- [ ] **Step 1: Write the failing tests** with MockWebServer: `pairPostsCodeAndReturnsToken`, `bearerHeaderOnEveryCallButPair`, `sendPutsPhotoAsBase64InJson` (decode the recorded body and assert the `photo` bytes and `mode`), `waitParsesMessagesAndLast`, `unauthorizedMapsTo401Error`, `connectionRefusedIsUnreachable`, `audioFetchesBytes`, `uploadSendsNameAndBase64` (a 3 MB body is sent unchanged, with a 120 s timeout).
- [ ] **Step 2: Run** `cd phone-app && ./gradlew testDebugUnitTest --tests '*ApiTest*'`. Expected: FAIL.
- [ ] **Step 3: Implement** `Api` and `Models`.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat(phone-app): the API client"`.

### Task 3: Settings and the view model (the thread, sending, polling)

**Files:**
- Create: `settings/Settings.kt` (the `SettingsStore` interface and the `DataStoreSettings` implementation), `ui/MainViewModel.kt`, `ui/ThreadItem.kt`
- Test: `ui/MainViewModelTest.kt` (a `FakeApi` behind an `ApiPort` interface that `Api` implements, a `FakeSettings`, `StandardTestDispatcher`)

**Interfaces:**
- Produces: `data class Prefs(val address: String = "", val token: String? = null, val hearing: Boolean = false, val voice: Boolean = false, val mode: String = "photo", val project: String? = null)`. `interface SettingsStore { val prefs: Flow<Prefs>; suspend fun update(f: (Prefs) -> Prefs) }`.
- Produces: `sealed interface ThreadItem { data class Mine(val localId: Long, val text: String, val thumb: ByteArray?, val state: SendState /* Sending|Sent|NotSent */) ; data class Appy(val n: Long, val kind: String, val text: String, val audio: String?) }`.
- Produces: `class MainViewModel(api: () -> ApiPort, settings: SettingsStore, player: (ByteArray) -> Unit, scope: CoroutineScope)` with:
  - `val thread: StateFlow<List<ThreadItem>>`, `val needsPairing: StateFlow<Boolean>`, `val notice: StateFlow<String?>`;
  - `fun shoot(jpeg: ByteArray, words: String)`: a new thread id (UUID), the thread cleared, then send in the current mode;
  - `fun say(words: String)`: a `text` send in the same thread;
  - `fun retry(localId: Long)`;
  - `fun heard(wav: ByteArray, onText: (String) -> Unit)`;
  - `fun onStart()` / `fun onStop()`: the poll loop;
  - `fun setMode(...)`, `setProject(...)`, `setHearing(...)`, `setVoice(...)`;
  - `fun upload(files: List<Pair<String, ByteArray>>)`: one `Api.upload` per file, in order. `val uploads: StateFlow<UploadState?>` (`done`, `failed: List<String>`, `total`). `retryUploads()` resends only the failed ones. The notice reads "Saved 3 photos to the laptop" or "Saved 2 of 3. Tap to retry".
- Rules:
  - Polling keeps `lastN`, and only messages whose `thread` is the current one are shown.
  - A `reply` with `audio`, when voice is on, is fetched and handed to `player`.
  - `Unauthorized` from anything sets `needsPairing` and clears the token, keeping the address.
  - `hear` returning `""` sets `notice = "Didn't catch that."` and doesn't call `onText`.

- [ ] **Step 1: Write the failing tests:** `shootClearsThreadAndSendsInMode`, `sayContinuesTheSameThread`, `sendFailureKeepsMessageForRetry` (`Unreachable` → `NotSent`, `retry` → `Sent`, same bytes sent), `repliesForOtherThreadsAreIgnored`, `voiceOnFetchesAndPlaysAudio` / `voiceOffDoesNot`, `unauthorizedGoesBackToPairing`, `emptyHearingSaysDidntCatchThat`, `resumeContinuesFromLastSeen` (`onStop` after n=1_734_000_000_004, `onStart` → the next `wait(since = 1_734_000_000_004)`: n is a Long), `togglesPersist` (`setVoice(true)` → `FakeSettings` holds it), `unpairClearsTokenKeepsAddress`, `uploadSavesAllAndSaysSo`, `uploadFailureRetriesOnlyTheFailed`.
- [ ] **Step 2: Run** `./gradlew testDebugUnitTest --tests '*MainViewModelTest*'`. Expected: FAIL.
- [ ] **Step 3: Implement** `Settings.kt` and `MainViewModel`. `DataStoreSettings` isn't unit-tested; it's a thin adapter.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat(phone-app): settings and the thread view model"`.

### Task 4: Camera, audio and the screens

**Files:**
- Create: `share/Incoming.kt` (reads `ACTION_SEND` / `ACTION_SEND_MULTIPLE` image URIs and the photo picker's URIs into `(displayName, bytes)` through `ContentResolver`), `ui/UploadSheet.kt`
- Create: `camera/Shrink.kt` (`fun fitLongSide(w: Int, h: Int, max: Int = 3000): Pair<Int, Int>`, `fun toJpeg(bitmap: Bitmap): ByteArray` at q90), `camera/CameraPane.kt` (CameraX `Preview` + `ImageCapture`, tap to focus), `audio/Wav.kt` (`fun wav(pcm: ShortArray, rate: Int = 16000): ByteArray`), `audio/Recorder.kt` (hold-to-talk `AudioRecord`, auto-stop at 30 s), `audio/Player.kt` (`MediaPlayer` from a temp file; `stop()`), `ui/PairScreen.kt`, `ui/MainScreen.kt`
- Modify: `MainActivity.kt` (wiring, runtime permissions: camera at start, microphone when 🎤 is first turned on)
- Test: `camera/ShrinkTest.kt`, `audio/WavTest.kt`

**Interfaces:**
- Consumes: `MainViewModel` (Task 3), `Api.projects()` for the picker.
- The main screen layout (spec):

```
┌───────────────────────┐
│    camera preview     │  tap: focus
├───────────────────────┤
│ [Whiteboard]  Photo   │  mode chips
│ project: Fifi ▾       │  Whiteboard only (General first)
│ ┌─────────────────┐   │
│ │ how's fifi…     │ 🎤│  Photo mode; 🎤 hold-to-talk only when hearing is on
│ └─────────────────┘   │
│      ( ◉ )      🎤 🔊 │  shutter; the two toggles (small icon buttons, filled = on)
├───────────────────────┤
│ thread (scrolls)      │  thumbnail, his words, Appy's replies; "not sent · tap to retry"
└───────────────────────┘
```

- After the first reply, the box sends with `say` (a reply in the thread). The shutter always starts a new thread.
- The pair screen: address (default `yeyeye:8005`), a 6-digit code, PAIR, and the hint "Say "pair the phone" to Appy for a code."
- A new shutter press, or 🔊 turned off, calls `Player.stop()`.
- **Uploads (AirDrop-style):**
  - A gallery button beside the shutter opens the photo picker (`PickMultipleVisualMedia`, images only).
  - The manifest's intent filters make the app a Share target for `image/*` (`SEND` and `SEND_MULTIPLE`).
  - Both open the **upload sheet**, which shows the thumbnails and **Save to laptop** (all, as originals through `MainViewModel.upload`). With exactly one photo it also offers **Send to Appy**, which decodes it, scales it with `fitLongSide`/`toJpeg` and calls `shoot` in the current mode.
  - A file over 25 MB is left out, with "too big" beside it.
- A ⋮ menu shows the address and **Unpair**, which clears the token and goes to the pair screen (`MainViewModel.unpair()`, tested in Task 3 as `unpairClearsTokenKeepsAddress`).

- [ ] **Step 1: Write the failing tests:** `fitLongSide(4080, 3060)` gives `(3000, 2250)`; `(2000, 1500)` stays the same; portrait `(3060, 4080)` gives `(2250, 3000)`. `wavHeaderIsValid`: 44-byte RIFF header, 16000 Hz, mono, 16-bit, the data size right; parse it back with `javax.sound.sampled.AudioSystem`.
- [ ] **Step 2: Run** `./gradlew testDebugUnitTest --tests '*ShrinkTest*' --tests '*WavTest*'`. Expected: FAIL.
- [ ] **Step 3: Implement** the files above.
- [ ] **Step 4: Run** `./gradlew testDebugUnitTest assembleDebug`. Expected: PASS, `BUILD SUCCESSFUL`.
- [ ] **Step 5: Commit** `git commit -m "feat(phone-app): camera, hold-to-talk, voice playback and the screens"`.

### Task 5: On the phone

**Files:** `phone-app/README.md` (build, install, pair) and a "Phone app" line in the root `README.md`.

- [ ] **Step 1: Ask Tudor** to turn on Wireless debugging on the A36 (Developer options) and read out the pairing code and port. Then run `adb pair <ip>:<port>` and `adb connect`, and `./gradlew installDebug`. Expected: "Installed on 1 device".
- [ ] **Step 2: Live checks with Tudor**, each one noted pass or fail in the PR description:
  1. Pair with "pair the phone".
  2. Whiteboard photo → "Reading the board…", then the result line. The laptop card pops out and the laptop stays silent.
  3. Photo + "how's fifi coming along?" → an answer that uses fifi's spec.
  4. A reply in the thread.
  5. 🎤 on: hold, speak, and the text appears; a tap with nothing said gives "Didn't catch that."
  6. 🔊 on: the reply is spoken on the phone. 🔊 off: text only.
  7. On mobile data (Wi-Fi off), 3 and 6 again.
  8. Appy stopped → "not sent", then retry after a restart.
  9. The toggles survive closing the app.
  10. Gallery → 3 photos → Save to laptop: the originals are in `~/Pictures/Appy/`, byte for byte (`sha256sum` on both).
  11. Share → Appy from Google Photos with one photo → Send to Appy in Photo mode: Appy answers it.
  12. Camera shots from checks 2 and 3 are in `~/Pictures/Appy/` too.
- [ ] **Step 3: Commit** `git commit -m "docs(phone-app): build, install and pair"`.
