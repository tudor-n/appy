package dev.tudor.appy.api

import java.io.IOException
import java.net.UnknownServiceException
import java.util.Base64
import java.util.concurrent.TimeUnit
import kotlin.coroutines.cancellation.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.decodeFromJsonElement
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.long
import kotlinx.serialization.json.put
import okhttp3.Call
import okhttp3.Callback
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okio.BufferedSink
import java.io.OutputStream
import okhttp3.Response

/** What Tudor types (`yeyeye:8005`, maybe with `http://`) -> `http://host:port`. Cleartext only. */
fun normalizeBaseUrl(input: String): String {
    val host = input.trim().replace(Regex("^https?://", RegexOption.IGNORE_CASE), "").trimEnd('/')
    return "http://$host"
}

class Api(
    baseUrl: String,
    private val token: String?,
    private val client: OkHttpClient = OkHttpClient(),
) : ApiPort {
    private val base = normalizeBaseUrl(baseUrl)
    private val json = Json { ignoreUnknownKeys = true }
    private val b64 = Base64.getEncoder()

    override suspend fun pair(code: String, name: String): String = guard {
        post("/api/phone/pair", 15, auth = false) {
            buildJsonObject { put("code", code); put("name", name) }
        }["token"]!!.jsonPrimitive.content
    }

    override suspend fun projects(): List<Project> = guard {
        json.decodeFromJsonElement(get("/api/phone/projects", 15)["projects"]!!)
    }

    override suspend fun hear(wav: ByteArray): String = guard {
        post("/api/phone/hear", 15) { buildJsonObject { put("audio", b64.encodeToString(wav)) } }["text"]!!
            .jsonPrimitive.content
    }

    override suspend fun send(meta: SendMeta, jpeg: ByteArray?): String = guard {
        post("/api/phone/send", 60) {
            buildJsonObject {
                put("mode", meta.mode)
                put("project", meta.project?.let { JsonPrimitive(it) } ?: JsonNull)
                put("text", meta.text)
                put("voice", meta.voice)
                put("thread", meta.thread)
                if (jpeg != null) put("photo", b64.encodeToString(jpeg))
            }
        }["id"]!!.jsonPrimitive.content
    }

    override suspend fun wait(since: Long): Pair<List<Message>, Long> = guard {
        val r = get("/api/phone/wait?since=$since", 35)
        val msgs = r["messages"]!!.jsonArray.map { json.decodeFromJsonElement<Message>(it) }
        msgs to r["last"]!!.jsonPrimitive.long
    }

    override suspend fun audio(path: String): ByteArray = guard { call(request(path).get().build(), 15).bytes }

    /** Streams `{"name":..,"data":"<base64>"}` so a big file is never held as a second copy. */
    override suspend fun upload(name: String, bytes: ByteArray): String = guard {
        val reply = parse(call(request("/api/phone/upload").post(Base64JsonBody(name, bytes)).build(), 120))
        reply["saved"]!!.jsonPrimitive.content
    }

    /** Every failure leaving the client is an [ApiError]; cancellation passes through untouched. */
    private inline fun <T> guard(block: () -> T): T = try {
        block()
    } catch (e: ApiError) {
        throw e
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        throw ApiError.Refused(200, "Appy sent something odd.")
    }

    private fun request(path: String, auth: Boolean = true) = Request.Builder().apply {
        // "http://" + "/api/.." would parse with the first path segment as host, so check the base alone.
        if (base.toHttpUrlOrNull() == null) throw ApiError.Refused(0, "That address doesn't look right.")
        try { url(base + path) } catch (e: IllegalArgumentException) {
            throw ApiError.Refused(0, "That address doesn't look right.")
        }
        if (auth && token != null) header("Authorization", "Bearer $token")
    }


    private suspend fun get(path: String, readSecs: Long): JsonObject = parse(call(request(path).get().build(), readSecs))

    /** [body] (a photo's or a recording's base64, megabytes of it) is built off the main thread. */
    private suspend fun post(path: String, readSecs: Long, auth: Boolean = true, body: () -> JsonObject): JsonObject {
        val req = request(path, auth)
        val payload = withContext(Dispatchers.Default) { body().toString().toRequestBody(JSON.toMediaType()) }
        return parse(call(req.post(payload).build(), readSecs))
    }

    private class Reply(val bytes: ByteArray)

    private fun parse(r: Reply): JsonObject = json.parseToJsonElement(r.bytes.decodeToString()).jsonObject

    /**
     * Runs the call on OkHttp's threads and reads the body inside the callback, so cancelling
     * the coroutine (which cancels the call) also aborts a half-read body; nothing leaks.
     */
    private suspend fun call(req: Request, readSecs: Long): Reply = suspendCancellableCoroutine { cont ->
        val call = client.newBuilder().readTimeout(readSecs, TimeUnit.SECONDS).build().newCall(req)
        cont.invokeOnCancellation { call.cancel() }
        call.enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) = cont.resumeWith(Result.failure(
                // Android won't send plain HTTP to a host the network security config doesn't list.
                if (e is UnknownServiceException) ApiError.Refused(0, CLEARTEXT_HOSTS) else ApiError.Unreachable,
            ))
            override fun onResponse(call: Call, response: Response) {
                val r = try {
                    response.use {
                        val bytes = it.body.bytes()
                        when {
                            it.code == 401 -> throw ApiError.Unauthorized
                            !it.isSuccessful -> throw ApiError.Refused(it.code, errorText(bytes, it.code, it.message))
                            else -> Result.success(Reply(bytes))
                        }
                    }
                } catch (e: ApiError) {
                    Result.failure(e)
                } catch (e: IOException) {
                    Result.failure(ApiError.Unreachable)
                }
                cont.resumeWith(r)
            }
        })
    }

    private fun errorText(bytes: ByteArray, code: Int, fallback: String): String = try {
        json.parseToJsonElement(bytes.decodeToString()).jsonObject["error"]?.jsonPrimitive?.contentOrNull
    } catch (e: Exception) { null } ?: fallback.ifBlank { "HTTP $code" }
}

private const val JSON = "application/json"

/** For an address Android won't talk plain HTTP to (the full MagicDNS name, say). */
private const val CLEARTEXT_HOSTS = "Use yeyeye:8005 or 100.105.113.82:8005."

/** `{"name":<escaped>,"data":"<base64 of bytes>"}`, written in chunks straight to the socket. */
private class Base64JsonBody(name: String, private val bytes: ByteArray) : RequestBody() {
    private val head = """{"name":${JsonPrimitive(name)},"data":""""
    private val tail = "\"}"

    override fun contentType() = JSON.toMediaType()
    override fun contentLength() =
        head.toByteArray().size + 4L * ((bytes.size + 2) / 3) + tail.length

    override fun writeTo(sink: BufferedSink) {
        sink.writeUtf8(head)
        val raw = sink.outputStream()
        // Closing the encoder writes the padding; the wrapper keeps the sink itself open.
        val enc = Base64.getEncoder().wrap(object : OutputStream() {
            override fun write(b: Int) = raw.write(b)
            override fun write(b: ByteArray, off: Int, len: Int) = raw.write(b, off, len)
            override fun close() {}
        })
        var i = 0
        while (i < bytes.size) {
            val n = minOf(CHUNK, bytes.size - i)
            enc.write(bytes, i, n)
            i += n
        }
        enc.close()
        sink.writeUtf8(tail)
    }

    private companion object { const val CHUNK = 48 * 1024 }
}
