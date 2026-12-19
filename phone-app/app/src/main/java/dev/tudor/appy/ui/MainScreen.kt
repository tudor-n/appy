package dev.tudor.appy.ui

import android.Manifest
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Button
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.tudor.appy.audio.Recorder
import dev.tudor.appy.camera.CameraPane
import dev.tudor.appy.camera.rememberCamera
import dev.tudor.appy.camera.shoot

private const val MIC_REFUSED = "Appy needs the microphone to hear you."

/** The camera on top, the controls under it, the thread at the bottom; and the upload sheet. */
@Composable
fun MainScreen(app: AppViewModel) {
    val vm = app.main
    val context = LocalContext.current
    val prefs by vm.prefs.collectAsStateWithLifecycle()
    val thread by vm.thread.collectAsStateWithLifecycle()
    val projects by vm.projects.collectAsStateWithLifecycle()
    val uploads by vm.uploads.collectAsStateWithLifecycle()
    val sheet by app.sheet.collectAsStateWithLifecycle()

    var words by rememberSaveable { mutableStateOf("") }
    val photoMode = prefs.mode != WHITEBOARD
    val answered = thread.any { it is ThreadItem.Appy && it.kind != "status" }

    // The camera is asked for as soon as the screen shows; a refusal leaves a line and a button.
    val camera = rememberPermission(Manifest.permission.CAMERA)
    var askedCamera by rememberSaveable { mutableStateOf(false) }
    LaunchedEffect(Unit) {
        if (!camera.granted && !askedCamera) {
            askedCamera = true
            camera.ask()
        }
    }
    val controller = if (camera.granted) rememberCamera() else null
    var shooting by remember { mutableStateOf(false) }

    // The microphone is asked for the first time 🎤 is turned on; refused, 🎤 stays off.
    val mic = rememberPermission(Manifest.permission.RECORD_AUDIO) { ok ->
        if (ok) vm.setHearing(true) else app.notify(MIC_REFUSED)
    }
    var recording by remember { mutableStateOf(false) }
    val recorder = remember {
        Recorder { wav ->
            recording = false
            vm.heard(wav) { text -> words = if (words.isBlank()) text else words.trimEnd() + " " + text }
        }
    }
    DisposableEffect(recorder) { onDispose { recorder.cancel() } }

    val picker = rememberLauncherForActivityResult(ActivityResultContracts.PickMultipleVisualMedia()) { uris ->
        app.offer(uris)
    }

    Column(Modifier.fillMaxSize()) {
        Box(
            Modifier.fillMaxWidth().weight(if (thread.isEmpty()) 1f else 1.2f).background(Color.Black),
            contentAlignment = Alignment.Center,
        ) {
            if (controller != null) {
                CameraPane(controller, Modifier.fillMaxSize())
            } else {
                CameraRefused(onAsk = camera::ask)
            }
        }
        Column(Modifier.padding(horizontal = 16.dp, vertical = 6.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            ModeRow(prefs.mode, vm::setMode, prefs.address, vm::unpair)
            if (!photoMode) ProjectPicker(projects, prefs.project, vm::setProject, vm::refreshProjects)
            if (photoMode || answered) {
                WordsBox(
                    words = words,
                    onWords = { words = it },
                    canSend = answered,
                    onSend = {
                        vm.say(words.trim())
                        words = ""
                    },
                    hearing = prefs.hearing,
                    recording = recording,
                    onTalkStart = start@{
                        if (recorder.busy) return@start // the last recording is still being wrapped up
                        if (mic.granted && recorder.start()) {
                            recording = true
                        } else { // refused in Settings since, or another app holds the mic
                            vm.setHearing(false)
                            app.notify(MIC_REFUSED)
                        }
                    },
                    onTalkEnd = recorder::stop,
                )
            }
            ShutterRow(
                canShoot = controller != null && !shooting,
                onShoot = {
                    val c = controller ?: return@ShutterRow
                    app.player.stop()
                    shooting = true
                    c.shoot(
                        context,
                        onJpeg = { jpeg ->
                            shooting = false
                            // vm.shoot stops the voice again: an old reply may have started meanwhile.
                            vm.shoot(jpeg, if (photoMode) words.trim() else "")
                            if (photoMode) words = ""
                        },
                        onFail = {
                            shooting = false
                            app.notify("The camera didn't take that one. Try again.")
                        },
                    )
                },
                onGallery = {
                    picker.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly))
                },
                hearing = prefs.hearing,
                onHearing = { on ->
                    when {
                        !on -> vm.setHearing(false)
                        mic.granted -> vm.setHearing(true)
                        else -> mic.ask()
                    }
                },
                voice = prefs.voice,
                onVoice = { on ->
                    vm.setVoice(on)
                    if (!on) app.player.stop()
                },
            )
            uploads?.let { u ->
                if (!u.finished) {
                    Text("Saving to the laptop… ${u.done} of ${u.total}", style = MaterialTheme.typography.labelMedium)
                    LinearProgressIndicator(progress = { u.done / u.total.toFloat() }, modifier = Modifier.fillMaxWidth())
                } else if (u.failed.isNotEmpty()) {
                    RetryUploadsChip(u.failed.size, vm::retryUploads)
                }
            }
        }
        if (thread.isNotEmpty()) {
            HorizontalDivider()
            ThreadList(thread, vm::retry, Modifier.fillMaxWidth().weight(1f))
        }
    }

    sheet?.let { photos ->
        UploadSheet(
            photos = photos,
            onSave = app::saveToLaptop,
            onSendToAppy = {
                app.sendToAppy(if (photoMode) words.trim() else "")
                if (photoMode) words = ""
            },
            onDismiss = app::closeSheet,
        )
    }
}

@Composable
private fun CameraRefused(onAsk: () -> Unit) {
    Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text(
            "Appy needs the camera to take photos.",
            color = Color.White,
            textAlign = TextAlign.Center,
            modifier = Modifier.padding(horizontal = 24.dp),
        )
        Button(onClick = onAsk) { Text("Allow the camera") }
    }
}
