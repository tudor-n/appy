package dev.tudor.appy.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.tudor.appy.share.Incoming

/**
 * Photos from the picker or a Share: Save to laptop (all of them, as they are) or, for a single
 * photo, Send to Appy. Nothing leaves the phone until one of the buttons is tapped.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun UploadSheet(photos: List<Incoming>, onSave: () -> Unit, onSendToAppy: () -> Unit, onDismiss: () -> Unit) {
    val usable = photos.count { it.problem == null }
    ModalBottomSheet(onDismissRequest = onDismiss) {
        Column(
            Modifier.fillMaxWidth().padding(horizontal = 20.dp).padding(bottom = 16.dp).navigationBarsPadding(),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Text(
                if (photos.size == 1) "1 photo" else "${photos.size} photos",
                style = MaterialTheme.typography.titleMedium,
            )
            LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                items(photos) { PhotoTile(it) }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Button(onClick = onSave, enabled = usable > 0) { Text("Save to laptop") }
                if (photos.size == 1 && usable == 1) {
                    OutlinedButton(onClick = onSendToAppy) { Text("Send to Appy") }
                }
            }
        }
    }
}

@Composable
private fun PhotoTile(photo: Incoming) {
    Column(Modifier.width(96.dp), horizontalAlignment = Alignment.CenterHorizontally) {
        if (photo.problem == null) {
            Thumb(photo.uri, 96.dp)
        } else {
            Box(
                Modifier.size(96.dp).clip(RoundedCornerShape(8)).background(MaterialTheme.colorScheme.surfaceVariant),
            )
        }
        photo.problem?.let {
            Text(it, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.error)
        }
        if (photo.name.isNotBlank()) {
            Text(
                photo.name,
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}
