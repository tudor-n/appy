package dev.tudor.appy.audio

import android.media.AudioAttributes
import android.media.MediaDataSource
import android.media.MediaPlayer
import android.os.Handler
import android.os.Looper

/**
 * Plays Appy's spoken replies, one at a time: a new clip stops the one playing. Safe from any
 * thread; every player call happens on the main thread, in call order, and none of them waits on
 * the clip (it's prepared in the background, straight from memory).
 */
class Player {
    private val main = Handler(Looper.getMainLooper())
    private var current: MediaPlayer? = null

    fun play(wav: ByteArray) {
        main.post { start(wav) }
    }

    fun stop() {
        main.post { release() }
    }

    private fun start(wav: ByteArray) {
        release()
        val mp = MediaPlayer()
        current = mp
        try {
            mp.setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build(),
            )
            mp.setDataSource(Clip(wav))
            // Callbacks come back on the main thread (the player was made here); a stopped or
            // replaced clip is ignored.
            mp.setOnPreparedListener { if (current === it) it.start() }
            mp.setOnCompletionListener { if (current === it) release() }
            mp.setOnErrorListener { p, _, _ -> if (current === p) release(); true }
            mp.prepareAsync()
        } catch (e: Exception) { // a bad clip: no sound this time
            release()
        }
    }

    private fun release() {
        current?.release()
        current = null
    }

    /** The WAV bytes as a data source, read by the media framework on its own thread. */
    private class Clip(private val bytes: ByteArray) : MediaDataSource() {
        override fun getSize() = bytes.size.toLong()

        override fun readAt(position: Long, buffer: ByteArray, offset: Int, size: Int): Int {
            if (position >= bytes.size) return -1
            val n = minOf(size.toLong(), bytes.size - position).toInt()
            System.arraycopy(bytes, position.toInt(), buffer, offset, n)
            return n
        }

        override fun close() {}
    }
}
