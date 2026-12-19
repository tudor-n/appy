package dev.tudor.appy.audio

import android.content.Context
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.os.Handler
import android.os.Looper
import java.io.File

/**
 * Plays Appy's spoken replies, one at a time: a new clip stops the one playing. Safe from any
 * thread; everything happens on the main thread, in call order.
 */
class Player(context: Context) {
    private val main = Handler(Looper.getMainLooper())
    private val file = File(context.cacheDir, "reply.wav")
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
            file.writeBytes(wav)
            mp.setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build(),
            )
            mp.setDataSource(file.path)
            mp.setOnCompletionListener { if (current === it) release() }
            mp.setOnErrorListener { p, _, _ -> if (current === p) release(); true }
            mp.prepare() // a local WAV: quick
            mp.start()
        } catch (e: Exception) { // a bad clip or a full disk: no sound this time
            release()
        }
    }

    private fun release() {
        current?.release()
        current = null
        file.delete()
    }
}
