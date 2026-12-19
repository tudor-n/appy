package dev.tudor.appy.camera

import android.content.Context
import android.graphics.ImageFormat
import androidx.camera.core.ImageCapture
import androidx.camera.core.ImageCaptureException
import androidx.camera.core.ImageProxy
import androidx.camera.view.CameraController
import androidx.camera.view.LifecycleCameraController
import androidx.camera.view.PreviewView
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.LocalLifecycleOwner
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.asExecutor

/** The back camera, bound while the screen is on show: a still-capture use case behind the preview. */
@Composable
fun rememberCamera(): LifecycleCameraController {
    val context = LocalContext.current
    val owner = LocalLifecycleOwner.current
    val controller = remember {
        LifecycleCameraController(context).apply { setEnabledUseCases(CameraController.IMAGE_CAPTURE) }
    }
    DisposableEffect(owner) {
        controller.bindToLifecycle(owner)
        onDispose { controller.unbind() }
    }
    return controller
}

/** The live preview. Tap to focus (and pinch to zoom) come with the controller. */
@Composable
fun CameraPane(controller: LifecycleCameraController, modifier: Modifier = Modifier) {
    AndroidView(
        factory = { ctx ->
            PreviewView(ctx).apply {
                // The whole frame, as it'll be sent (a filled preview would crop what Appy gets).
                scaleType = PreviewView.ScaleType.FIT_CENTER
                // A TextureView: plays well with Compose drawing and clipping around it.
                implementationMode = PreviewView.ImplementationMode.COMPATIBLE
                this.controller = controller
            }
        },
        modifier = modifier,
    )
}

/**
 * Takes a still and makes it ready for Appy (upright, ≤ 3000 px, JPEG q90, less if huge) off the
 * main thread. [onJpeg] or [onFail] runs on the main thread. Call on the main thread.
 */
fun LifecycleCameraController.shoot(context: Context, onJpeg: (ByteArray) -> Unit, onFail: () -> Unit) {
    val main = ContextCompat.getMainExecutor(context)
    takePicture(Dispatchers.Default.asExecutor(), object : ImageCapture.OnImageCapturedCallback() {
        override fun onCaptureSuccess(image: ImageProxy) {
            val jpeg = try {
                image.use(::forAppy)
            } catch (e: Exception) { // out of memory is an Error, and is left to crash loudly
                null
            }
            main.execute { if (jpeg != null) onJpeg(jpeg) else onFail() }
        }

        override fun onError(exception: ImageCaptureException) {
            main.execute(onFail)
        }
    })
}

private fun forAppy(image: ImageProxy): ByteArray {
    val rotation = image.imageInfo.rotationDegrees
    if (image.format != ImageFormat.JPEG) return shotForAppy(image.toBitmap(), rotation)
    val buffer = image.planes[0].buffer
    val jpeg = ByteArray(buffer.remaining()).also { buffer.get(it) }
    return shotForAppy(jpeg, rotation)
}
