package dev.tudor.appy.share

import android.content.ContentResolver
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.ImageDecoder
import android.net.Uri
import android.provider.OpenableColumns
import androidx.core.content.IntentCompat
import dev.tudor.appy.camera.sampleSizeFor
import java.io.IOException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** The most "Save to laptop" sends in one file (the laptop's own limit). */
const val MAX_UPLOAD_BYTES = 25_000_000L

/**
 * A photo handed to the app, from the photo picker or another app's Share. Only its name and size
 * are known; the bytes are read when it's sent ([readImage]). [problem] is "too big" when it's left out.
 */
class Incoming(val uri: Uri, val name: String, val size: Long, val problem: String?)

/**
 * The image URIs of a Share (`ACTION_SEND` / `ACTION_SEND_MULTIPLE`); empty for any other intent.
 * Only `content://` ones: a `file://` URI could point at the app's own files.
 */
fun sharedImages(intent: Intent?): List<Uri> {
    if (intent == null || intent.type?.startsWith("image/") != true) return emptyList()
    val uris = when (intent.action) {
        Intent.ACTION_SEND ->
            listOfNotNull(IntentCompat.getParcelableExtra(intent, Intent.EXTRA_STREAM, Uri::class.java))
        Intent.ACTION_SEND_MULTIPLE ->
            IntentCompat.getParcelableArrayListExtra(intent, Intent.EXTRA_STREAM, Uri::class.java).orEmpty()
        else -> emptyList()
    }
    return uris.filter { it.scheme == ContentResolver.SCHEME_CONTENT }
}

/** Each URI's name and stated size, off the main thread. Nothing is read. */
suspend fun describeImages(resolver: ContentResolver, uris: List<Uri>): List<Incoming> = withContext(Dispatchers.IO) {
    uris.map { describe(resolver, it) }
}

private fun describe(resolver: ContentResolver, uri: Uri): Incoming {
    var name = ""
    var size = -1L
    try {
        resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE), null, null, null)?.use { c ->
            if (c.moveToFirst()) {
                c.getColumnIndex(OpenableColumns.DISPLAY_NAME).takeIf { it >= 0 && !c.isNull(it) }
                    ?.let { name = c.getString(it) }
                c.getColumnIndex(OpenableColumns.SIZE).takeIf { it >= 0 && !c.isNull(it) }
                    ?.let { size = c.getLong(it) }
            }
        }
    } catch (e: Exception) { // no metadata: the laptop names it by the time, the size is found by reading
    }
    return Incoming(uri, name, size, if (size > MAX_UPLOAD_BYTES) "too big" else null)
}

/** The photo's bytes, read now, off the main thread. Throws [TooBig], or IOException when it's gone. */
suspend fun readImage(resolver: ContentResolver, photo: Incoming): ByteArray = withContext(Dispatchers.IO) {
    val input = resolver.openInputStream(photo.uri) ?: throw IOException("can't open")
    input.use { readCapped(it, MAX_UPLOAD_BYTES, photo.size) } ?: throw TooBig()
}

/** A small preview straight from the file, about [px] on its long side; null if unreadable. Off main. */
fun thumbnail(resolver: ContentResolver, uri: Uri, px: Int): Bitmap? = try {
    ImageDecoder.decodeBitmap(ImageDecoder.createSource(resolver, uri)) { d, info, _ ->
        d.setTargetSampleSize(sampleSizeFor(maxOf(info.size.width, info.size.height), px))
    }
} catch (e: Exception) { // gone, or not an image we can show
    null
}
