package dev.tudor.appy.audio

import java.io.ByteArrayInputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import javax.sound.sampled.AudioFormat
import javax.sound.sampled.AudioSystem
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Test

class WavTest {
    @Test
    fun wavHeaderIsValid() {
        val pcm = shortArrayOf(0, 1, -1, Short.MAX_VALUE, Short.MIN_VALUE, 1234)
        val bytes = wav(pcm)

        assertEquals(44 + pcm.size * 2, bytes.size)
        val le = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
        assertEquals("RIFF", String(bytes, 0, 4, Charsets.US_ASCII))
        assertEquals(36 + pcm.size * 2, le.getInt(4))
        assertEquals("WAVE", String(bytes, 8, 4, Charsets.US_ASCII))
        assertEquals("fmt ", String(bytes, 12, 4, Charsets.US_ASCII))
        assertEquals("data", String(bytes, 36, 4, Charsets.US_ASCII))
        assertEquals(pcm.size * 2, le.getInt(40))

        val stream = AudioSystem.getAudioInputStream(ByteArrayInputStream(bytes))
        val f = stream.format
        assertEquals(AudioFormat.Encoding.PCM_SIGNED, f.encoding)
        assertEquals(16000f, f.sampleRate)
        assertEquals(1, f.channels)
        assertEquals(16, f.sampleSizeInBits)
        assertEquals(false, f.isBigEndian)
        assertEquals(pcm.size.toLong(), stream.frameLength)

        val data = stream.readAllBytes()
        val back = ShortArray(pcm.size) { ByteBuffer.wrap(data).order(ByteOrder.LITTLE_ENDIAN).getShort(it * 2) }
        assertArrayEquals(pcm, back)
    }

    @Test
    fun theRateIsWrittenAsGiven() {
        val bytes = wav(ShortArray(8), rate = 8000)
        val le = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
        assertEquals(8000, le.getInt(24))
        assertEquals(16000, le.getInt(28)) // byte rate: 8000 × 1 channel × 2 bytes
    }
}
