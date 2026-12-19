package dev.tudor.appy.ui

import android.app.Application
import android.net.Uri
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import dev.tudor.appy.api.Api
import dev.tudor.appy.audio.Player
import dev.tudor.appy.camera.fileForAppy
import dev.tudor.appy.settings.DataStoreSettings
import dev.tudor.appy.share.Incoming
import dev.tudor.appy.share.TooBig
import dev.tudor.appy.share.describeImages
import dev.tudor.appy.share.readImage
import kotlin.coroutines.cancellation.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient

/**
 * Holds what outlives a screen rotation: [main] (the conversation), the [player] and the photos
 * waiting in the upload sheet.
 */
class AppViewModel(app: Application) : AndroidViewModel(app) {
    val player = Player()
    private val http = OkHttpClient() // one pool for every request; Api tunes timeouts per call

    val main: MainViewModel = MainViewModel(
        api = { main.prefs.value.let { Api(it.address, it.token, http) } },
        settings = DataStoreSettings(app),
        player = player::play,
        stopVoice = player::stop,
        scope = viewModelScope,
    )

    private val _sheet = MutableStateFlow<List<Incoming>?>(null)

    /** The photos the upload sheet shows; null when it's closed. */
    val sheet: StateFlow<List<Incoming>?> = _sheet.asStateFlow()

    private val resolver get() = getApplication<Application>().contentResolver

    /** Photos picked or shared: the sheet opens with their names and sizes. Nothing is read or sent. */
    fun offer(uris: List<Uri>) {
        if (uris.isEmpty()) return
        viewModelScope.launch { _sheet.value = describeImages(resolver, uris) }
    }

    fun closeSheet() {
        _sheet.value = null
    }

    /** "Save to laptop": every photo not left out, as it is, each read only when its turn comes. */
    fun saveToLaptop() {
        val files = _sheet.value.orEmpty().filter { it.problem == null }.map { p ->
            Outgoing(p.name) { readImage(resolver, p) }
        }
        closeSheet()
        if (files.isNotEmpty()) main.upload(files)
    }

    /** "Send to Appy": the one photo, scaled like a camera shot, through the current mode. */
    fun sendToAppy(words: String) {
        val photo = _sheet.value?.singleOrNull()?.takeIf { it.problem == null } ?: return
        closeSheet()
        player.stop()
        viewModelScope.launch {
            val jpeg = try {
                val bytes = readImage(resolver, photo)
                withContext(Dispatchers.Default) { fileForAppy(bytes) }
            } catch (e: CancellationException) {
                throw e
            } catch (e: TooBig) {
                notify("That photo is too big.")
                return@launch
            } catch (e: Throwable) { // gone, not an image, or out of memory
                notify("That photo can't be opened.")
                return@launch
            }
            main.shoot(jpeg, words)
        }
    }

    private val _localNotice = MutableStateFlow<String?>(null)

    /** A line from the app itself (not the conversation): a refused permission, a failed shot. */
    val localNotice: StateFlow<String?> = _localNotice.asStateFlow()

    fun notify(text: String) {
        _localNotice.value = text
    }

    fun clearLocalNotice() {
        _localNotice.value = null
    }

    override fun onCleared() {
        player.stop()
    }
}
