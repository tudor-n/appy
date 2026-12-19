package dev.tudor.appy.ui

import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.provider.Settings
import androidx.activity.compose.LocalActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect

/** A runtime permission: whether it's [granted], and [ask] to ask for it. */
@Stable
class Permission internal constructor(granted: Boolean) {
    var granted by mutableStateOf(granted)
        internal set
    internal var request: () -> Unit = {}

    /** Asks Android; once Android won't show the question any more, opens the app's settings. */
    fun ask() = request()
}

/**
 * [permission]'s state, re-checked whenever the app comes back to the front (it may have been
 * granted in Settings). [onResult] hears the answer to each [Permission.ask].
 */
@Composable
fun rememberPermission(permission: String, onResult: (Boolean) -> Unit = {}): Permission {
    val context = LocalContext.current
    val activity = LocalActivity.current
    val state = remember { Permission(isGranted(context, permission)) }
    val answered by rememberUpdatedState(onResult)
    var refusedForGood by remember { mutableStateOf(false) }
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok ->
        state.granted = ok
        // Refused, and Android says not to explain again: further asks wouldn't show a dialog.
        refusedForGood = !ok && activity?.shouldShowRequestPermissionRationale(permission) == false
        answered(ok)
    }
    state.request = {
        if (refusedForGood) {
            context.startActivity(
                Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", context.packageName, null)),
            )
        } else {
            launcher.launch(permission)
        }
    }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { state.granted = isGranted(context, permission) }
    return state
}

private fun isGranted(context: Context, permission: String) =
    ContextCompat.checkSelfPermission(context, permission) == PackageManager.PERMISSION_GRANTED
