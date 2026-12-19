package dev.tudor.appy.api

import kotlinx.serialization.Serializable

sealed class ApiError : Exception() {
    /** Network failure: no route, refused, dropped, timed out. */
    object Unreachable : ApiError() {
        private fun readResolve(): Any = Unreachable
        override val message get() = "unreachable"
    }

    /** 401: the token is missing or no longer valid. */
    object Unauthorized : ApiError() {
        private fun readResolve(): Any = Unauthorized
        override val message get() = "unauthorized"
    }

    /** Any other 4xx/5xx; [msg] is the server's `error` text, ready to show. */
    data class Refused(val code: Int, val msg: String) : ApiError() {
        override val message get() = msg
    }
}

@Serializable data class Project(val slug: String?, val title: String)

@Serializable
data class Message(
    val n: Long, // wall-clock-seeded, > Int range
    val id: String,
    val thread: String,
    val kind: String, // status|reply|error
    val text: String,
    val audio: String? = null,
)

@Serializable
data class SendMeta(
    val mode: String, // whiteboard|photo|text
    val project: String?,
    val text: String,
    val voice: Boolean,
    val thread: String,
)

/** The view model's seam. */
interface ApiPort {
    suspend fun pair(code: String, name: String): String
    suspend fun projects(): List<Project>
    suspend fun hear(wav: ByteArray): String
    suspend fun send(meta: SendMeta, jpeg: ByteArray?): String
    suspend fun wait(since: Long): Pair<List<Message>, Long>
    suspend fun audio(path: String): ByteArray
    suspend fun upload(name: String, bytes: ByteArray): String
}
