package dev.tudor.appy.share

import java.io.IOException
import java.io.InputStream

/** Over the size limit once actually read (the stated size was missing or wrong). */
class TooBig : IOException("too big")

/**
 * All of [input], or null when it holds more than [cap] bytes. [expected] is the stated size, or
 * -1: when it's right the bytes land in one buffer of exactly that size, with no copies. A wrong
 * stated size is survived either way (the stream is the truth).
 */
fun readCapped(input: InputStream, cap: Long, expected: Long = -1): ByteArray? {
    if (expected > cap) return null
    var buf = ByteArray(if (expected > 0) expected.toInt() else minOf(cap, 64L * 1024).toInt())
    var n = 0
    while (true) {
        if (n == buf.size) {
            // Full: either the end, or there's more and the buffer must grow (within the cap).
            val next = input.read()
            if (next < 0) return buf
            if (n >= cap) return null
            buf = buf.copyOf(minOf(cap, maxOf(2L * n, 64L * 1024)).toInt())
            buf[n++] = next.toByte()
            continue
        }
        val got = input.read(buf, n, buf.size - n)
        if (got < 0) break
        n += got
    }
    return if (n == buf.size) buf else buf.copyOf(n)
}
