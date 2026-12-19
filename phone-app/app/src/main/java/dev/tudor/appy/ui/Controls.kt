package dev.tudor.appy.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.AssistChip
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.FilledTonalIconButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedIconToggleButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.unit.dp
import dev.tudor.appy.api.Project

const val PHOTO = "photo"
const val WHITEBOARD = "whiteboard"

/** [Whiteboard] [Photo] chips, and the ⋮ menu (the address, Unpair, asked first) at the end. */
@Composable
fun ModeRow(mode: String, onMode: (String) -> Unit, address: String, onUnpair: () -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        FilterChip(selected = mode == WHITEBOARD, onClick = { onMode(WHITEBOARD) }, label = { Text("Whiteboard") })
        FilterChip(selected = mode == PHOTO, onClick = { onMode(PHOTO) }, label = { Text("Photo") })
        Spacer(Modifier.weight(1f))
        var open by remember { mutableStateOf(false) }
        var confirming by remember { mutableStateOf(false) }
        Box {
            IconButton(onClick = { open = true }, modifier = Modifier.semantics { contentDescription = "More" }) {
                Text("⋮", style = MaterialTheme.typography.titleLarge)
            }
            DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
                DropdownMenuItem(text = { Text(address) }, onClick = {}, enabled = false)
                DropdownMenuItem(text = { Text("Unpair") }, onClick = { open = false; confirming = true })
            }
        }
        if (confirming) {
            AlertDialog(
                onDismissRequest = { confirming = false },
                text = { Text("Unpair? You'll need a new code from Appy.") },
                confirmButton = { TextButton(onClick = { confirming = false; onUnpair() }) { Text("Unpair") } },
                dismissButton = { TextButton(onClick = { confirming = false }) { Text("Cancel") } },
            )
        }
    }
}

/** "Retry N" under the upload line, for as long as some files didn't make it (the snackbar may go). */
@Composable
fun RetryUploadsChip(failed: Int, onRetry: () -> Unit) {
    AssistChip(onClick = onRetry, label = { Text("Retry $failed") })
}

/** "project: Fifi ▾": where a whiteboard photo is filed. [project] null is General. */
@Composable
fun ProjectPicker(projects: List<Project>, project: String?, onProject: (String?) -> Unit, onOpen: () -> Unit) {
    val choices = projects.ifEmpty { listOf(Project(null, "General")) }
    val title = choices.firstOrNull { it.slug == project }?.title ?: project ?: "General"
    var open by remember { mutableStateOf(false) }
    Box {
        TextButton(onClick = { open = true; onOpen() }) { Text("project: $title ▾") }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            choices.forEach { p ->
                DropdownMenuItem(text = { Text(p.title) }, onClick = { open = false; onProject(p.slug) })
            }
        }
    }
}

/**
 * The words box. Before Appy has answered, the words go with the next photo; after, [canSend] is
 * true and the box sends them as a reply. With hearing on, a hold-to-talk 🎤 sits beside it.
 */
@Composable
fun WordsBox(
    words: String,
    onWords: (String) -> Unit,
    canSend: Boolean,
    onSend: () -> Unit,
    hearing: Boolean,
    recording: Boolean,
    onTalkStart: () -> Unit,
    onTalkEnd: () -> Unit,
) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        OutlinedTextField(
            value = words,
            onValueChange = onWords,
            placeholder = { Text(if (canSend) "Reply to Appy" else "Words to go with the photo") },
            maxLines = 4,
            keyboardOptions = KeyboardOptions(
                capitalization = KeyboardCapitalization.Sentences,
                imeAction = if (canSend) ImeAction.Send else ImeAction.Default,
            ),
            keyboardActions = KeyboardActions(onSend = { if (words.isNotBlank()) onSend() }),
            trailingIcon = if (canSend && words.isNotBlank()) {
                { IconButton(onClick = onSend, modifier = Modifier.semantics { contentDescription = "Send" }) { Text("➤") } }
            } else null,
            modifier = Modifier.weight(1f),
        )
        if (hearing) TalkButton(recording, onTalkStart, onTalkEnd)
    }
}

/** 🎤 held down records; lifting the finger sends it to be transcribed. */
@Composable
private fun TalkButton(recording: Boolean, onStart: () -> Unit, onEnd: () -> Unit) {
    val start by rememberUpdatedState(onStart)
    val end by rememberUpdatedState(onEnd)
    val colors = MaterialTheme.colorScheme
    Box(
        Modifier
            .size(52.dp)
            .clip(CircleShape)
            .background(if (recording) colors.errorContainer else colors.secondaryContainer)
            .semantics { contentDescription = "Hold to talk" }
            .pointerInput(Unit) {
                // Recording lasts until the finger lifts (or the gesture is cancelled), even if it
                // slides off the button mid-sentence.
                awaitEachGesture {
                    awaitFirstDown()
                    start()
                    try {
                        do {
                            val event = awaitPointerEvent()
                        } while (event.changes.any { it.pressed })
                    } finally {
                        end()
                    }
                }
            },
        contentAlignment = Alignment.Center,
    ) { Text("🎤") }
}

/** The gallery button, the shutter, and the 🎤 hearing and 🔊 voice toggles (filled = on). */
@Composable
fun ShutterRow(
    canShoot: Boolean,
    onShoot: () -> Unit,
    onGallery: () -> Unit,
    hearing: Boolean,
    onHearing: (Boolean) -> Unit,
    voice: Boolean,
    onVoice: (Boolean) -> Unit,
) {
    Box(Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
        FilledTonalIconButton(
            onClick = onGallery,
            modifier = Modifier.align(Alignment.CenterStart).semantics { contentDescription = "Photos from the phone" },
        ) { Text("🖼") }
        Shutter(canShoot, onShoot, Modifier.align(Alignment.Center))
        Row(Modifier.align(Alignment.CenterEnd), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            OutlinedIconToggleButton(
                checked = hearing,
                onCheckedChange = onHearing,
                modifier = Modifier.semantics { contentDescription = "Hearing" },
            ) { Text("🎤") }
            OutlinedIconToggleButton(
                checked = voice,
                onCheckedChange = onVoice,
                modifier = Modifier.semantics { contentDescription = "Voice" },
            ) { Text("🔊") }
        }
    }
}

@Composable
private fun Shutter(enabled: Boolean, onClick: () -> Unit, modifier: Modifier) {
    val colors = MaterialTheme.colorScheme
    Surface(
        onClick = onClick,
        enabled = enabled,
        shape = CircleShape,
        color = colors.surface,
        border = BorderStroke(4.dp, if (enabled) colors.onSurface else colors.outlineVariant),
        modifier = modifier.size(72.dp).semantics { contentDescription = "Take the photo" },
    ) {
        Box(
            Modifier
                .padding(8.dp)
                .fillMaxSize()
                .clip(CircleShape)
                .background(if (enabled) colors.primary else colors.surfaceVariant),
        )
    }
}
