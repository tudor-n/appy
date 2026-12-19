package dev.tudor.appy.camera

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.ImageDecoder
import android.graphics.Matrix
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer

/** The long side of every photo sent to Appy, at most. */
const val MAX_SIDE = 3000

/** The size [w]×[h] scaled down (never up) so its long side is at most [max], aspect kept. */
fun fitLongSide(w: Int, h: Int, max: Int = MAX_SIDE): Pair<Int, Int> {
    val long = maxOf(w, h)
    if (long <= max) return w to h
    val scale = max.toDouble() / long
    return if (w >= h) max to Math.round(h * scale).toInt() else Math.round(w * scale).toInt() to max
}

/** The biggest power-of-two decode step that still leaves the long side at least [target]. */
fun sampleSizeFor(long: Int, target: Int): Int {
    var s = 1
    while (long / (s * 2) >= target) s *= 2
    return s
}

/**
 * The biggest JPEG sent to Appy. The laptop takes at most 8,000,000 bytes of JSON for a photo turn,
 * and base64 makes the photo a third bigger: 5.5 MB leaves room for the rest.
 */
const val MAX_JPEG_BYTES = 5_500_000

/**
 * [encode]d at quality 90, the quality every photo goes to Appy at; a very detailed one over
 * [MAX_JPEG_BYTES] is done again at 80, then 70 (kept even if still over: the laptop says so).
 */
fun jpegUnderCap(encode: (quality: Int) -> ByteArray): ByteArray {
    var jpeg = encode(90)
    for (q in intArrayOf(80, 70)) {
        if (jpeg.size <= MAX_JPEG_BYTES) break
        jpeg = encode(q)
    }
    return jpeg
}

/** [bitmap] as a JPEG at quality 90, or less if that's over [MAX_JPEG_BYTES] ([jpegUnderCap]). */
fun toJpeg(bitmap: Bitmap): ByteArray = jpegUnderCap { q ->
    val out = ByteArrayOutputStream(2 shl 20)
    bitmap.compress(Bitmap.CompressFormat.JPEG, q, out)
    out.toByteArray()
}

/**
 * A camera still as Appy gets it: [jpeg] as the camera wrote it, turned by [rotation] degrees to
 * stand upright, the long side brought down to 3000 px. Never decodes more than it needs.
 */
fun shotForAppy(jpeg: ByteArray, rotation: Int): ByteArray {
    val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size, bounds)
    val opts = BitmapFactory.Options().apply {
        inSampleSize = sampleSizeFor(maxOf(bounds.outWidth, bounds.outHeight), MAX_SIDE)
    }
    val raw = BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size, opts) ?: error("the camera's JPEG didn't decode")
    return shotForAppy(raw, rotation)
}

/** [raw] turned by [rotation] degrees, scaled to fit 3000 px, as JPEG ([toJpeg]). Recycles [raw]. */
fun shotForAppy(raw: Bitmap, rotation: Int): ByteArray {
    val (w, h) = fitLongSide(raw.width, raw.height)
    val m = Matrix().apply {
        postScale(w / raw.width.toFloat(), h / raw.height.toFloat())
        postRotate(rotation.toFloat())
    }
    val upright = Bitmap.createBitmap(raw, 0, 0, raw.width, raw.height, m, true)
    if (upright !== raw) raw.recycle()
    return try { toJpeg(upright) } finally { upright.recycle() }
}

/**
 * A photo file (JPEG, HEIC, PNG…) as Appy gets it, like a camera shot: upright (EXIF honoured), the
 * long side at most 3000 px, JPEG ([toJpeg]). Throws when it isn't an image Android can read.
 */
fun fileForAppy(bytes: ByteArray): ByteArray {
    val bitmap = ImageDecoder.decodeBitmap(ImageDecoder.createSource(ByteBuffer.wrap(bytes))) { d, info, _ ->
        val (w, h) = fitLongSide(info.size.width, info.size.height)
        d.setTargetSize(w, h)
        d.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
    }
    return try { toJpeg(bitmap) } finally { bitmap.recycle() }
}

/** A small preview of an image file, about [px] on its long side or a little more; null if unreadable. */
fun thumbnail(bytes: ByteArray, px: Int): Bitmap? = try {
    ImageDecoder.decodeBitmap(ImageDecoder.createSource(ByteBuffer.wrap(bytes))) { d, info, _ ->
        d.setTargetSampleSize(sampleSizeFor(maxOf(info.size.width, info.size.height), px))
    }
} catch (e: Exception) { // IOException / DecodeException: not an image we can show
    null
}
