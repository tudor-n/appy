package dev.tudor.appy.share

import android.content.ContentResolver
import android.content.Intent
import android.net.Uri
import android.provider.OpenableColumns
import androidx.core.content.IntentCompat
import java.io.ByteArrayOutputStream
import java.io.InputStream
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** The most "Save to laptop" sends in one file (the laptop's own limit). */
const val MAX_UPLOAD_BYTES = 25_000_000L

/**
 * A photo handed to the app, from the photo picker or another app's Share. [bytes] is null when it
 * was left out; [problem] says why ("too big", "can't open").
 */
class Incoming(val name: String, val bytes: ByteArray?, val problem: String?)

/** The image URIs of a Share (`ACTION_SEND` / `ACTION_SEND_MULTIPLE`); empty for any other intent. */
fun sharedImages(intent: Intent?): List<Uri> {
    if (intent == null || intent.type?.startsWith("image/") != true) return emptyList()
    return when (intent.action) {
        Intent.ACTION_SEND ->
            listOfNotNull(IntentCompat.getParcelableExtra(intent, Intent.EXTRA_STREAM, Uri::class.java))
        Intent.ACTION_SEND_MULTIPLE ->
            IntentCompat.getParcelableArrayListExtra(intent, Intent.EXTRA_STREAM, Uri::class.java).orEmpty()
        else -> emptyList()
    }
}

/** Reads each URI's name and bytes, off the main thread. A file over 25 MB isn't read at all. */
suspend fun readImages(resolver: ContentResolver, uris: List<Uri>): List<Incoming> = withContext(Dispatchers.IO) {
    uris.map { read(resolver, it) }
}

private fun read(resolver: ContentResolver, uri: Uri): Incoming {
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
    if (size > MAX_UPLOAD_BYTES) return Incoming(name, null, "too big")
    return try {
        val bytes = resolver.openInputStream(uri)?.use(::readCapped) ?: return Incoming(name, null, "can't open")
        if (bytes.size > MAX_UPLOAD_BYTES) Incoming(name, null, "too big") else Incoming(name, bytes, null)
    } catch (e: Exception) { // gone, or no permission any more
        Incoming(name, null, "can't open")
    }
}

/** The stream's bytes, stopping one byte past the limit (the stated size may be missing or wrong). */
private fun readCapped(input: InputStream): ByteArray {
    val out = ByteArrayOutputStream()
    val buf = ByteArray(64 * 1024)
    while (out.size() <= MAX_UPLOAD_BYTES) {
        val n = input.read(buf, 0, minOf(buf.size.toLong(), MAX_UPLOAD_BYTES + 1 - out.size()).toInt())
        if (n < 0) break
        out.write(buf, 0, n)
    }
    return out.toByteArray()
}
