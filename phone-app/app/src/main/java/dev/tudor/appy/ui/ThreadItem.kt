package dev.tudor.appy.ui

enum class SendState { Sending, Sent, NotSent }

/** One line of the phone's thread: what Tudor sent, or what Appy answered. */
sealed interface ThreadItem {
    /** [thumb] is the sent photo (the whole JPEG; the screen scales it down), null for a text turn. */
    data class Mine(val localId: Long, val text: String, val thumb: ByteArray?, val state: SendState) : ThreadItem

    /** [kind] is `status`, `reply` or `error`; [audio] is the reply's voice path, if any. */
    data class Appy(val n: Long, val kind: String, val text: String, val audio: String?) : ThreadItem
}
