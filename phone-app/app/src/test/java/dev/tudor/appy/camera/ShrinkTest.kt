package dev.tudor.appy.camera

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ShrinkTest {
    @Test
    fun aBigLandscapeShotComesDownTo3000() {
        assertEquals(3000 to 2250, fitLongSide(4080, 3060))
    }

    @Test
    fun aSmallShotStaysTheSame() {
        assertEquals(2000 to 1500, fitLongSide(2000, 1500))
    }

    @Test
    fun aBigPortraitShotComesDownTo3000() {
        assertEquals(2250 to 3000, fitLongSide(3060, 4080))
    }

    @Test
    fun exactly3000StaysTheSame() {
        assertEquals(3000 to 1000, fitLongSide(3000, 1000))
    }

    @Test
    fun sampleSizeHalvesOnlyWhileStillAtLeastTheTarget() {
        assertEquals(1, sampleSizeFor(4080, 3000)) // 2040 would be too small: decode whole, then scale
        assertEquals(2, sampleSizeFor(8160, 3000))
        assertEquals(4, sampleSizeFor(12000, 3000))
        assertEquals(1, sampleSizeFor(2000, 3000))
        assertEquals(8, sampleSizeFor(4080, 480))
    }

    @Test
    fun aSmallEnoughJpegStaysAtQuality90() {
        val tried = mutableListOf<Int>()
        val out = jpegUnderCap { q -> tried += q; ByteArray(MAX_JPEG_BYTES) }
        assertEquals(listOf(90), tried)
        assertEquals(MAX_JPEG_BYTES, out.size)
    }

    @Test
    fun anOversizedJpegIsRedoneAt80Then70() {
        val tried = mutableListOf<Int>()
        val sizes = mapOf(90 to 6_500_000, 80 to 5_600_000, 70 to 4_800_000)
        val out = jpegUnderCap { q -> tried += q; ByteArray(sizes.getValue(q)) }
        assertEquals(listOf(90, 80, 70), tried)
        assertEquals(4_800_000, out.size)

        tried.clear()
        assertEquals(5_400_000, jpegUnderCap { q -> tried += q; ByteArray(if (q == 90) 6_000_000 else 5_400_000) }.size)
        assertEquals(listOf(90, 80), tried)
    }

    @Test
    fun q70IsTheLastTryEvenIfStillOver() {
        val tried = mutableListOf<Int>()
        val out = jpegUnderCap { q -> tried += q; ByteArray(5_600_000 + q) }
        assertEquals(listOf(90, 80, 70), tried)
        assertEquals(5_600_070, out.size)
    }

    @Test
    fun theCapLeavesRoomUnderTheServersSendLimit() {
        // phone/server.py: /api/phone/send takes 8,000,000 bytes of JSON, the photo as base64 in it.
        assertEquals(5_500_000, MAX_JPEG_BYTES)
        assertTrue(4L * ((MAX_JPEG_BYTES + 2) / 3) + 10_000 < 8_000_000)
    }
}
