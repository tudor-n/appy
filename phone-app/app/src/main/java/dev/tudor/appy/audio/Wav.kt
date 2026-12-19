package dev.tudor.appy.audio

import java.nio.ByteBuffer
import java.nio.ByteOrder

/** [pcm] (mono, 16-bit) as a WAV file: the 44-byte RIFF header, then the samples, little-endian. */
fun wav(pcm: ShortArray, rate: Int = 16000): ByteArray {
    val dataSize = pcm.size * 2
    val b = ByteBuffer.allocate(44 + dataSize).order(ByteOrder.LITTLE_ENDIAN)
    b.put("RIFF".toByteArray(Charsets.US_ASCII)).putInt(36 + dataSize).put("WAVE".toByteArray(Charsets.US_ASCII))
    b.put("fmt ".toByteArray(Charsets.US_ASCII)).putInt(16)
        .putShort(1) // PCM
        .putShort(1) // mono
        .putInt(rate)
        .putInt(rate * 2) // bytes per second
        .putShort(2) // bytes per frame
        .putShort(16) // bits per sample
    b.put("data".toByteArray(Charsets.US_ASCII)).putInt(dataSize)
    pcm.forEach { b.putShort(it) }
    return b.array()
}
