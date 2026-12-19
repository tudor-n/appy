package dev.tudor.appy.settings

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.MutablePreferences
import androidx.datastore.preferences.core.emptyPreferences
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import java.io.IOException
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.map

/**
 * Everything the app remembers between runs. [mode] is `photo` or `whiteboard`; [project] null = General.
 * [thread] and [lastN] are where the conversation was, so a reply that came while Android had
 * killed the app still shows when it's opened again.
 */
data class Prefs(
    val address: String = "",
    val token: String? = null,
    val hearing: Boolean = false,
    val voice: Boolean = false,
    val mode: String = "photo",
    val project: String? = null,
    val thread: String? = null,
    val lastN: Long = 0,
)

interface SettingsStore {
    val prefs: Flow<Prefs>
    suspend fun update(f: (Prefs) -> Prefs)
}

private val Context.appyStore: DataStore<Preferences> by preferencesDataStore(name = "appy")

/** [SettingsStore] on DataStore Preferences. A thin adapter; not unit-tested. */
class DataStoreSettings(context: Context) : SettingsStore {
    private val store = context.applicationContext.appyStore

    override val prefs: Flow<Prefs> = store.data
        .catch { if (it is IOException) emit(emptyPreferences()) else throw it }
        .map(::read)

    override suspend fun update(f: (Prefs) -> Prefs) {
        store.edit { p -> write(p, f(read(p))) }
    }

    private fun read(p: Preferences) = Prefs(
        address = p[ADDRESS] ?: "",
        token = p[TOKEN],
        hearing = p[HEARING] ?: false,
        voice = p[VOICE] ?: false,
        mode = p[MODE] ?: "photo",
        project = p[PROJECT],
        thread = p[THREAD],
        lastN = p[LAST_N] ?: 0,
    )

    private fun write(p: MutablePreferences, v: Prefs) {
        p[ADDRESS] = v.address
        if (v.token != null) p[TOKEN] = v.token else p.remove(TOKEN)
        p[HEARING] = v.hearing
        p[VOICE] = v.voice
        p[MODE] = v.mode
        if (v.project != null) p[PROJECT] = v.project else p.remove(PROJECT)
        if (v.thread != null) p[THREAD] = v.thread else p.remove(THREAD)
        p[LAST_N] = v.lastN
    }

    private companion object {
        val ADDRESS = stringPreferencesKey("address")
        val TOKEN = stringPreferencesKey("token")
        val HEARING = booleanPreferencesKey("hearing")
        val VOICE = booleanPreferencesKey("voice")
        val MODE = stringPreferencesKey("mode")
        val PROJECT = stringPreferencesKey("project")
        val THREAD = stringPreferencesKey("thread")
        val LAST_N = longPreferencesKey("last_n")
    }
}
