package dev.tudor.appy.audio

import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.Handler
import android.os.Looper
import kotlin.concurrent.thread

/**
 * Hold-to-talk: [start] on press, [stop] on release. The recording (16 kHz mono 16-bit WAV, at most
 * 30 s: it stops by itself then) goes to [onDone] on the main thread. Main-thread only.
 */
class Recorder(private val onDone: (ByteArray) -> Unit) {
    private val main = Handler(Looper.getMainLooper())
    private var worker: Thread? = null

    @Volatile private var recording = false
    @Volatile private var discard = false

    /** A recording is under way or still being wrapped up; [start] waits for it. */
    val busy: Boolean get() = worker != null

    /** Starts listening; false when the mic can't be opened (no permission, or another app has it). */
    fun start(): Boolean {
        check(worker == null) { "still recording" }
        val min = AudioRecord.getMinBufferSize(RATE, CHANNEL, ENCODING)
        val rec = try {
            AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE, CHANNEL, ENCODING, maxOf(min, RATE))
        } catch (e: SecurityException) {
            return false
        } catch (e: IllegalArgumentException) {
            return false
        }
        if (rec.state != AudioRecord.STATE_INITIALIZED) {
            rec.release()
            return false
        }
        try {
            rec.startRecording()
        } catch (e: IllegalStateException) {
            rec.release()
            return false
        }
        if (rec.recordingState != AudioRecord.RECORDSTATE_RECORDING) {
            rec.release()
            return false
        }
        recording = true
        discard = false
        worker = thread(name = "appy-mic") {
            val pcm = ShortArray(RATE * MAX_SECONDS)
            var n = 0
            while (recording && n < pcm.size) {
                val got = rec.read(pcm, n, minOf(CHUNK, pcm.size - n))
                if (got < 0) break
                n += got
            }
            rec.stop()
            rec.release()
            val bytes = wav(pcm.copyOf(n), RATE)
            main.post {
                worker = null
                if (!discard) onDone(bytes)
            }
        }
        return true
    }

    /** Finishes the recording and hands it over. */
    fun stop() {
        recording = false
    }

    /** Stops and throws the recording away (the screen is going). */
    fun cancel() {
        discard = true
        recording = false
    }

    private companion object {
        const val RATE = 16000
        const val MAX_SECONDS = 30
        const val CHUNK = RATE / 10 // 100 ms: a release is heard within that
        const val CHANNEL = AudioFormat.CHANNEL_IN_MONO
        const val ENCODING = AudioFormat.ENCODING_PCM_16BIT
    }
}
