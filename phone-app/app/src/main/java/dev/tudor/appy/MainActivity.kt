package dev.tudor.appy

import android.content.Intent
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import dev.tudor.appy.share.sharedImages
import dev.tudor.appy.ui.AppRoot
import dev.tudor.appy.ui.AppViewModel
import dev.tudor.appy.ui.AppyTheme

class MainActivity : ComponentActivity() {
    private val app: AppViewModel by viewModels()

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        // Photos shared into a cold start. Not on a rotation's re-creation (already offered), nor
        // when Recents relaunches the app with the old Share intent.
        val fromRecents = intent.flags and Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY != 0
        if (savedInstanceState == null && !fromRecents) app.offer(sharedImages(intent))
        setContent {
            AppyTheme { AppRoot(app, deviceName = Build.MODEL) }
        }
    }

    // singleTask: a Share while the app is running lands here.
    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        app.offer(sharedImages(intent))
    }

    // Long-poll only while the app is in front.
    override fun onStart() {
        super.onStart()
        app.main.onStart()
    }

    override fun onStop() {
        app.main.onStop()
        super.onStop()
    }
}
