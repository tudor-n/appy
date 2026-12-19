package dev.tudor.appy.api

import java.util.Base64
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.Interceptor
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test

class ApiTest {
    private lateinit var server: MockWebServer

    @Before fun up() { server = MockWebServer().also { it.start() } }
    @After fun down() { server.shutdown() }

    private fun base() = "${server.hostName}:${server.port}"
    private fun api(token: String? = "tok", client: OkHttpClient = OkHttpClient()) = Api(base(), token, client)
    private fun json(body: String, code: Int = 200) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)
    private fun bodyOf(r: okhttp3.mockwebserver.RecordedRequest) =
        Json.parseToJsonElement(r.body.readUtf8()).jsonObject

    @Test fun pairPostsCodeAndReturnsToken() = runBlocking {
        server.enqueue(json("""{"token":"abc"}"""))
        assertEquals("abc", api(token = null).pair("123456", "Pixel"))
        val r = server.takeRequest()
        assertEquals("POST", r.method)
        assertEquals("/api/phone/pair", r.path)
        val b = bodyOf(r)
        assertEquals("123456", b["code"]!!.jsonPrimitive.content)
        assertEquals("Pixel", b["name"]!!.jsonPrimitive.content)
        assertNull(r.getHeader("Authorization"))
    }

    @Test fun pairWrongCodeIsRefusedWithServerText() = runBlocking {
        server.enqueue(json("""{"error":"wrong code"}""", 403))
        try { api(null).pair("0", "x"); fail() } catch (e: ApiError.Refused) {
            assertEquals(403, e.code); assertEquals("wrong code", e.msg)
        }
    }

    @Test fun bearerHeaderOnEveryCallButPair() = runBlocking {
        val a = api()
        server.enqueue(json("""{"projects":[{"slug":null,"title":"General"},{"slug":"p","title":"P"}]}"""))
        server.enqueue(json("""{"text":"hi"}"""))
        server.enqueue(json("""{"id":"i"}"""))
        server.enqueue(json("""{"messages":[],"last":5}"""))
        server.enqueue(MockResponse().setBody("x"))
        server.enqueue(json("""{"saved":"f.txt"}"""))
        assertEquals(listOf(Project(null, "General"), Project("p", "P")), a.projects())
        assertEquals("hi", a.hear(byteArrayOf(1)))
        a.send(SendMeta("text", null, "t", false, "th"), null)
        a.wait(5)
        a.audio("/api/phone/audio/x.wav")
        a.upload("f.txt", byteArrayOf(1))
        repeat(6) { assertEquals("Bearer tok", server.takeRequest().getHeader("Authorization")) }
    }

    @Test fun sendPutsPhotoAsBase64InJson() = runBlocking {
        server.enqueue(json("""{"id":"m1"}"""))
        val jpeg = byteArrayOf(-1, -40, 1, 2, 3)
        assertEquals("m1", api().send(SendMeta("photo", "proj", "look", true, "t1"), jpeg))
        val b = bodyOf(server.takeRequest())
        assertEquals("photo", b["mode"]!!.jsonPrimitive.content)
        assertEquals("proj", b["project"]!!.jsonPrimitive.content)
        assertEquals("true", b["voice"]!!.jsonPrimitive.content)
        assertEquals("t1", b["thread"]!!.jsonPrimitive.content)
        assertArrayEquals(jpeg, Base64.getDecoder().decode(b["photo"]!!.jsonPrimitive.content))
    }

    @Test fun sendTextOmitsPhotoAndSendsNullProject() = runBlocking {
        server.enqueue(json("""{"id":"m"}"""))
        api().send(SendMeta("text", null, "yo", false, "t"), null)
        val b = bodyOf(server.takeRequest())
        assertTrue("photo" !in b)
        assertTrue(b["project"] is kotlinx.serialization.json.JsonNull)
    }

    @Test fun waitParsesMessagesAndLast() = runBlocking {
        server.enqueue(json("""{"messages":[
            {"n":1700000000001,"id":"a","thread":"t","kind":"status","text":"hm","audio":null},
            {"n":1700000000002,"id":"a","thread":"t","kind":"reply","text":"ok","audio":"/api/phone/audio/a.wav"}],
            "last":1700000000002}"""))
        val (msgs, last) = api().wait(1700000000000)
        assertEquals("/api/phone/wait?since=1700000000000", server.takeRequest().path)
        assertEquals(1700000000002, last)
        assertEquals(2, msgs.size)
        assertNull(msgs[0].audio)
        assertEquals("/api/phone/audio/a.wav", msgs[1].audio)
        assertEquals(1700000000001, msgs[0].n)
    }

    @Test fun unauthorizedMapsTo401Error() = runBlocking {
        server.enqueue(json("""{"error":"no"}""", 401))
        try { api().projects(); fail() } catch (e: ApiError) { assertTrue(e is ApiError.Unauthorized) }
    }

    @Test fun otherErrorsAreRefusedWithText() = runBlocking {
        server.enqueue(json("""{"error":"too big"}""", 413))
        server.enqueue(MockResponse().setResponseCode(500).setBody("not json"))
        try { api().upload("a", byteArrayOf()); fail() } catch (e: ApiError.Refused) {
            assertEquals(413, e.code); assertEquals("too big", e.msg)
        }
        try { api().projects(); fail() } catch (e: ApiError.Refused) { assertEquals(500, e.code) }
    }

    @Test fun connectionRefusedIsUnreachable() = runBlocking {
        val a = api()
        server.shutdown()
        try { a.projects(); fail() } catch (e: ApiError) { assertTrue(e is ApiError.Unreachable) }
    }

    @Test fun droppedConnectionIsUnreachable() = runBlocking {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AT_START))
        try { api().projects(); fail() } catch (e: ApiError) { assertTrue(e is ApiError.Unreachable) }
    }

    @Test fun audioFetchesBytes() = runBlocking {
        val wav = ByteArray(1000) { it.toByte() }
        server.enqueue(MockResponse().setBody(okio.Buffer().write(wav)))
        assertArrayEquals(wav, api().audio("/api/phone/audio/a.wav"))
        assertEquals("/api/phone/audio/a.wav", server.takeRequest().path)
    }

    @Test fun uploadSendsNameAndBase64() = runBlocking {
        val timeouts = mutableListOf<Int>()
        val spy = OkHttpClient.Builder().addInterceptor(Interceptor {
            timeouts += it.readTimeoutMillis(); it.proceed(it.request())
        }).build()
        val data = ByteArray(3_000_000) { (it * 31).toByte() }
        server.enqueue(json("""{"saved":"big.bin"}"""))
        assertEquals("big.bin", api(client = spy).upload("big.bin", data))
        val b = bodyOf(server.takeRequest())
        assertEquals("big.bin", b["name"]!!.jsonPrimitive.content)
        assertArrayEquals(data, Base64.getDecoder().decode(b["data"]!!.jsonPrimitive.content))
        assertEquals(listOf(120_000), timeouts)
    }

    @Test fun timeoutsPerCall() = runBlocking {
        val timeouts = mutableListOf<Int>()
        val spy = OkHttpClient.Builder().addInterceptor(Interceptor {
            timeouts += it.readTimeoutMillis(); it.proceed(it.request())
        }).build()
        val a = api(client = spy)
        server.enqueue(json("""{"projects":[]}"""))
        server.enqueue(json("""{"id":"i"}"""))
        server.enqueue(json("""{"messages":[],"last":0}"""))
        a.projects(); a.send(SendMeta("text", null, "", false, "t"), null); a.wait(0)
        assertEquals(listOf(15_000, 60_000, 35_000), timeouts)
    }

    @Test fun baseUrlNormalisation() {
        assertEquals("http://yeyeye:8005", normalizeBaseUrl("yeyeye:8005"))
        assertEquals("http://100.105.113.82:8005", normalizeBaseUrl(" http://100.105.113.82:8005/ "))
        assertEquals("http://yeyeye:8005", normalizeBaseUrl("HTTP://yeyeye:8005//"))
    }

    @Test fun badAddressIsRefusedNotThrown() = runBlocking {
        for (bad in listOf("", "http://", "yeyeye:80 05")) {
            try { Api(bad, "t").projects(); fail(bad) } catch (e: ApiError.Refused) {
                assertEquals(0, e.code); assertEquals("That address doesn't look right.", e.msg)
            }
        }
    }

    @Test fun oddBodiesAreRefused() = runBlocking {
        for (body in listOf("<html>portal</html>", "{}", """{"projects":"x"}""")) {
            server.enqueue(json(body))
            try { api().projects(); fail(body) } catch (e: ApiError.Refused) {
                assertEquals(200, e.code); assertEquals("Appy sent something odd.", e.msg)
            }
        }
        server.enqueue(json("{}"))
        try { api().wait(0); fail() } catch (e: ApiError.Refused) { assertEquals(200, e.code) }
    }

    @Test fun cancelAbortsHalfReadBody() = runBlocking {
        server.enqueue(MockResponse().setBody(okio.Buffer().write(ByteArray(2000))).throttleBody(10, 100, java.util.concurrent.TimeUnit.MILLISECONDS))
        val job = async(kotlinx.coroutines.Dispatchers.Default) { api().audio("/api/phone/audio/a.wav") }
        server.takeRequest()
        kotlinx.coroutines.delay(500)
        val t0 = System.nanoTime()
        job.cancel()
        try { job.await(); fail() } catch (e: kotlinx.coroutines.CancellationException) {}
        assertTrue((System.nanoTime() - t0) / 1_000_000 < 2000)
    }

    @Test fun uploadNameIsJsonEscaped() = runBlocking {
        server.enqueue(json("""{"saved":"x"}"""))
        val name = "a\"b\\c é 日本.txt"
        api().upload(name, ByteArray(100_001) { it.toByte() })
        val r = server.takeRequest()
        assertEquals("application/json", r.getHeader("Content-Type"))
        val b = bodyOf(r)
        assertEquals(name, b["name"]!!.jsonPrimitive.content)
        assertEquals(100_001, Base64.getDecoder().decode(b["data"]!!.jsonPrimitive.content).size)
    }

    @Test fun aHostAndroidWontTalkPlainHttpToNamesTheAddressesThatWork() = runBlocking {
        // Android refuses cleartext to a host the network security config doesn't list (the full
        // MagicDNS name, say) with UnknownServiceException; the JVM never does, so it's thrown here.
        val blocked = OkHttpClient.Builder().addInterceptor(Interceptor {
            throw java.net.UnknownServiceException("CLEARTEXT communication to yeyeye.tail1234.ts.net not permitted")
        }).build()
        try { api(client = blocked).projects(); fail() } catch (e: ApiError.Refused) {
            assertEquals(0, e.code); assertEquals("Use yeyeye:8005 or 100.105.113.82:8005.", e.msg)
        }
        try { api(token = null, client = blocked).pair("123456", "A36"); fail() } catch (e: ApiError.Refused) {
            assertEquals("Use yeyeye:8005 or 100.105.113.82:8005.", e.msg)
        }
    }
}
