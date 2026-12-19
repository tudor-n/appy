package dev.tudor.appy.share

import java.io.ByteArrayInputStream
import java.io.InputStream
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertNull
import org.junit.Test

class CappedReadTest {
    private val cap = 300_000L
    private fun bytes(n: Int) = ByteArray(n) { (it * 31).toByte() }

    /** Hands out at most 1000 bytes a read, as a real stream may. */
    private fun dribble(data: ByteArray): InputStream = object : ByteArrayInputStream(data) {
        override fun read(b: ByteArray, off: Int, len: Int) = super.read(b, off, minOf(len, 1000))
    }

    @Test
    fun unknownSizeReadsItAll() {
        val data = bytes(200_000)
        assertArrayEquals(data, readCapped(dribble(data), cap, expected = -1))
    }

    @Test
    fun aStatedSizeTooSmallStillReadsItAll() {
        val data = bytes(150_000)
        assertArrayEquals(data, readCapped(dribble(data), cap, expected = 10))
    }

    @Test
    fun aStatedSizeTooBigGivesWhatsThere() {
        val data = bytes(10)
        assertArrayEquals(data, readCapped(dribble(data), cap, expected = 5_000))
    }

    @Test
    fun theExactStatedSize() {
        val data = bytes(12_345)
        assertArrayEquals(data, readCapped(dribble(data), cap, expected = 12_345))
    }

    @Test
    fun exactlyTheCapIsKept() {
        val data = bytes(cap.toInt())
        assertArrayEquals(data, readCapped(dribble(data), cap, expected = -1))
        assertArrayEquals(data, readCapped(dribble(data), cap, expected = cap))
    }

    @Test
    fun oneByteOverTheCapIsTooBig() {
        val data = bytes(cap.toInt() + 1)
        assertNull(readCapped(dribble(data), cap, expected = -1))
        assertNull(readCapped(dribble(data), cap, expected = cap)) // stated wrong: it's one more
        assertNull(readCapped(dribble(data), cap, expected = 100))
    }

    @Test
    fun aStatedSizeOverTheCapIsTooBigWithoutReading() {
        assertNull(readCapped(object : InputStream() {
            override fun read() = error("shouldn't read")
        }, cap, expected = cap + 1))
    }

    @Test
    fun anEmptyFile() {
        assertArrayEquals(ByteArray(0), readCapped(dribble(ByteArray(0)), cap, expected = -1))
    }
}
