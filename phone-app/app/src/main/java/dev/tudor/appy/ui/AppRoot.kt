package dev.tudor.appy.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.SnackbarResult
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.lifecycle.compose.collectAsStateWithLifecycle

/**
 * Nothing until the settings are read (so a paired phone never flashes the pairing screen, nor a
 * new one the main screen), then pairing or the main screen. Notices show as snackbars.
 */
@Composable
fun AppRoot(app: AppViewModel, deviceName: String) {
    val vm = app.main
    val loaded by vm.loaded.collectAsStateWithLifecycle()
    val needsPairing by vm.needsPairing.collectAsStateWithLifecycle()
    val prefs by vm.prefs.collectAsStateWithLifecycle()
    val notice by vm.notice.collectAsStateWithLifecycle()
    val localNotice by app.localNotice.collectAsStateWithLifecycle()
    val snackbar = remember { SnackbarHostState() }

    LaunchedEffect(notice) {
        val text = notice ?: return@LaunchedEffect
        // "Saved 2 of 3. Tap to retry": the snackbar's Retry sends the ones that failed.
        val retry = vm.uploads.value?.failed?.isNotEmpty() == true && text.endsWith("Tap to retry")
        val result = snackbar.showSnackbar(
            text,
            actionLabel = if (retry) "Retry" else null,
            withDismissAction = retry,
            duration = if (retry) SnackbarDuration.Indefinite else SnackbarDuration.Short,
        )
        if (result == SnackbarResult.ActionPerformed) vm.retryUploads()
        vm.clearNotice()
    }
    LaunchedEffect(localNotice) {
        val text = localNotice ?: return@LaunchedEffect
        snackbar.showSnackbar(text)
        app.clearLocalNotice()
    }

    Scaffold(snackbarHost = { SnackbarHost(snackbar) }) { inner ->
        Box(Modifier.fillMaxSize().padding(inner).consumeWindowInsets(inner).imePadding()) {
            when {
                !loaded -> Unit
                needsPairing -> PairScreen(prefs.address, notice) { address, code ->
                    vm.clearNotice() // so the same failure twice still ends the attempt on screen
                    vm.pair(address, code, deviceName)
                }
                else -> MainScreen(app)
            }
        }
    }
}
