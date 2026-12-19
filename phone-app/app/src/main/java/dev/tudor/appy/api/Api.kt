package dev.tudor.appy.api

import java.io.IOException
import java.util.Base64
import java.util.concurrent.TimeUnit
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
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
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

    override suspend fun pair(code: String, name: String): String =
        post("/api/phone/pair", 15, auth = false, body = buildJsonObject {
            put("code", code); put("name", name)
        })["token"]!!.jsonPrimitive.content

    override suspend fun projects(): List<Project> =
        json.decodeFromJsonElement(get("/api/phone/projects", 15)["projects"]!!)

    override suspend fun hear(wav: ByteArray): String =
        post("/api/phone/hear", 15, body = buildJsonObject { put("audio", b64.encodeToString(wav)) })["text"]!!
            .jsonPrimitive.content

    override suspend fun send(meta: SendMeta, jpeg: ByteArray?): String =
        post("/api/phone/send", 60, body = buildJsonObject {
            put("mode", meta.mode)
            put("project", meta.project?.let { JsonPrimitive(it) } ?: JsonNull)
            put("text", meta.text)
            put("voice", meta.voice)
            put("thread", meta.thread)
            if (jpeg != null) put("photo", b64.encodeToString(jpeg))
        })["id"]!!.jsonPrimitive.content

    override suspend fun wait(since: Long): Pair<List<Message>, Long> {
        val r = get("/api/phone/wait?since=$since", 35)
        val msgs = r["messages"]!!.jsonArray.map { json.decodeFromJsonElement<Message>(it) }
        return msgs to r["last"]!!.jsonPrimitive.long
    }

    override suspend fun audio(path: String): ByteArray = call(request(path).get().build(), 15).bytes

    override suspend fun upload(name: String, bytes: ByteArray): String =
        post("/api/phone/upload", 120, body = buildJsonObject {
            put("name", name); put("data", b64.encodeToString(bytes))
        })["saved"]!!.jsonPrimitive.content

    private fun request(path: String, auth: Boolean = true) = Request.Builder().url(base + path).apply {
        if (auth && token != null) header("Authorization", "Bearer $token")
    }

    private suspend fun get(path: String, readSecs: Long): JsonObject = parse(call(request(path).get().build(), readSecs))

    private suspend fun post(path: String, readSecs: Long, auth: Boolean = true, body: JsonObject): JsonObject =
        parse(call(
            request(path, auth).post(body.toString().toRequestBody("application/json".toMediaType())).build(),
            readSecs,
        ))

    private class Reply(val bytes: ByteArray)

    private fun parse(r: Reply): JsonObject = json.parseToJsonElement(r.bytes.decodeToString()).jsonObject

    /** Runs the call off the caller's thread; cancelling the coroutine cancels the HTTP call. */
    private suspend fun call(req: Request, readSecs: Long): Reply = withContext(Dispatchers.IO) {
        val c = client.newBuilder().readTimeout(readSecs, TimeUnit.SECONDS).build()
        val resp = try {
            suspendCancellableCoroutine<Response> { cont ->
                val call = c.newCall(req)
                cont.invokeOnCancellation { call.cancel() }
                call.enqueue(object : Callback {
                    override fun onFailure(call: Call, e: IOException) = cont.resumeWith(Result.failure(e))
                    override fun onResponse(call: Call, response: Response) = cont.resumeWith(Result.success(response))
                })
            }
        } catch (e: IOException) {
            throw ApiError.Unreachable
        }
        resp.use {
            val bytes = try { it.body.bytes() } catch (e: IOException) { throw ApiError.Unreachable }
            when {
                it.code == 401 -> throw ApiError.Unauthorized
                !it.isSuccessful -> throw ApiError.Refused(it.code, errorText(bytes, it.code, it.message))
                else -> Reply(bytes)
            }
        }
    }

    private fun errorText(bytes: ByteArray, code: Int, fallback: String): String = try {
        json.parseToJsonElement(bytes.decodeToString()).jsonObject["error"]?.jsonPrimitive?.contentOrNull
    } catch (e: Exception) { null } ?: fallback.ifBlank { "HTTP $code" }
}
