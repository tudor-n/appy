package dev.tudor.appy.ui

import android.graphics.Bitmap
import android.net.Uri
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.produceState
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.Dp
import dev.tudor.appy.camera.thumbnail
import dev.tudor.appy.share.thumbnail
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** A square preview of an image file's [bytes], decoded small and off the main thread. */
@Composable
fun Thumb(bytes: ByteArray, size: Dp, modifier: Modifier = Modifier) =
    ThumbBox(bytes, size, modifier) { px -> thumbnail(bytes, px) }

/** A square preview of the image at [uri], decoded small straight from the file, off the main thread. */
@Composable
fun Thumb(uri: Uri, size: Dp, modifier: Modifier = Modifier) {
    val resolver = LocalContext.current.contentResolver
    ThumbBox(uri, size, modifier) { px -> thumbnail(resolver, uri, px) }
}

/** Blank until [decode] (given the size in px) has made the picture for [key]. */
@Composable
private fun ThumbBox(key: Any, size: Dp, modifier: Modifier, decode: (Int) -> Bitmap?) {
    val px = with(LocalDensity.current) { size.roundToPx() }
    val image by produceState<ImageBitmap?>(null, key, px) {
        value = withContext(Dispatchers.IO) { decode(px)?.asImageBitmap() }
    }
    Box(
        modifier
            .size(size)
            .clip(RoundedCornerShape(8))
            .background(MaterialTheme.colorScheme.surfaceVariant),
    ) {
        image?.let { Image(it, contentDescription = null, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize()) }
    }
}
