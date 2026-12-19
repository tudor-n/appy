package dev.tudor.appy.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp

/** The conversation since the last shot: his photo and words, Appy's answers. Follows the newest. */
@Composable
fun ThreadList(items: List<ThreadItem>, onRetry: (Long) -> Unit, modifier: Modifier = Modifier) {
    val list = rememberLazyListState()
    LaunchedEffect(items.size) { if (items.isNotEmpty()) list.animateScrollToItem(items.lastIndex) }
    LazyColumn(
        modifier,
        state = list,
        contentPadding = PaddingValues(horizontal = 16.dp, vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        items(items) { item ->
            when (item) {
                is ThreadItem.Mine -> MineRow(item, onRetry)
                is ThreadItem.Appy -> AppyRow(item)
            }
        }
    }
}

@Composable
private fun MineRow(item: ThreadItem.Mine, onRetry: (Long) -> Unit) {
    val notSent = item.state == SendState.NotSent
    Row(
        Modifier
            .fillMaxWidth()
            .then(if (notSent) Modifier.clickable { onRetry(item.localId) } else Modifier),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.Top,
    ) {
        item.thumb?.let { Thumb(it, 96.dp) }
        Column(Modifier.weight(1f)) {
            if (item.text.isNotBlank()) {
                Text(buildAnnotatedString {
                    withStyle(SpanStyle(fontWeight = FontWeight.SemiBold)) { append("you: ") }
                    append(item.text)
                })
            }
            when (item.state) {
                SendState.Sending -> Caption("sending…", MaterialTheme.colorScheme.onSurfaceVariant)
                SendState.NotSent -> Caption("not sent · tap to retry", MaterialTheme.colorScheme.error)
                SendState.Sent -> Unit
            }
        }
    }
}

@Composable
private fun AppyRow(item: ThreadItem.Appy) {
    val colors = MaterialTheme.colorScheme
    Text(
        buildAnnotatedString {
            withStyle(SpanStyle(fontWeight = FontWeight.SemiBold)) { append("Appy: ") }
            append(item.text)
        },
        color = when (item.kind) {
            "error" -> colors.error
            "status" -> colors.onSurfaceVariant
            else -> colors.onSurface
        },
        fontStyle = if (item.kind == "status") FontStyle.Italic else FontStyle.Normal,
    )
}

@Composable
private fun Caption(text: String, color: Color) {
    Text(text, style = MaterialTheme.typography.labelMedium, color = color, modifier = Modifier.padding(top = 2.dp))
}
