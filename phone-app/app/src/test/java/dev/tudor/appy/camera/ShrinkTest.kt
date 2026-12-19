package dev.tudor.appy.camera

import org.junit.Assert.assertEquals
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
}
