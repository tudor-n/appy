# Appy on the phone

The Android app that talks to Appy over Tailscale: point the camera at the whiteboard (or
anything else), add a few words or hold 🎤 and say them, and Appy answers in the thread below the
camera, out loud too with 🔊 on. Photos from the gallery, or shared from another app, can be saved
to the laptop as they are (`~/Pictures/Appy/`) or sent to Appy like a shot.

Kotlin, Jetpack Compose, CameraX, OkHttp and DataStore; package `dev.tudor.appy`, Android 10 and
up. It talks only to Appy's phone server (`phone/`, port 8005 on the laptop's Tailscale address),
plain HTTP inside the tailnet, and only to `yeyeye` or `100.105.113.82`
(`app/src/main/res/xml/network_security_config.xml`).

## Build

Needs the Android SDK in `~/Android/Sdk` (`local.properties` points at it; it isn't committed)
and a JDK (the one from SDKMAN works). Everything else comes through the Gradle wrapper.

```sh
cd phone-app
./gradlew testDebugUnitTest      # the unit tests (API client, view model, image sizing…)
./gradlew lintDebug              # Android lint
./gradlew assembleDebug          # app/build/outputs/apk/debug/app-debug.apk
```

## Install

### Over USB

1. On the phone, once: Settings → About phone → Software information → tap **Build number** seven
   times. Then Settings → Developer options → **USB debugging** on.
2. Plug the phone into the laptop. On the phone, **Allow USB debugging** for this computer (tick
   "Always allow").
3. Check the laptop sees it, then install:

   ```sh
   ~/Android/Sdk/platform-tools/adb devices    # one line ending in "device" (not "unauthorized")
   cd phone-app && ./gradlew installDebug       # "Installed on 1 device."
   ```

`installDebug` builds first, and installing again keeps the pairing and settings.

### Wireless debugging (optional)

Same Wi-Fi as the laptop. Developer options → **Wireless debugging** on → **Pair device with
pairing code**, then:

```sh
~/Android/Sdk/platform-tools/adb pair <ip>:<pairing port>     # type the 6-digit code it shows
~/Android/Sdk/platform-tools/adb connect <ip>:<port>          # the port on the Wireless debugging screen
cd phone-app && ./gradlew installDebug
```

### If the install is refused (Samsung)

- **Auto Blocker** must be off for adb installs: Settings → Security and privacy → Auto Blocker.
  It also blocks USB debugging commands while it's on.
- **Play Protect** may stop an app it doesn't know: tap **More details → Install anyway**.

## Pair

1. Appy runs on the laptop with Tailscale up (the phone server is off without it; `[phone] off: …`
   in the log says why). The phone is on the same tailnet, in the Tailscale app.
2. Open Appy on the phone. Address: `yeyeye:8005`.
3. Say **"pair the phone"** to Appy. He says a 6-digit code and shows it in the overlay; type it
   in Code and tap **PAIR**.

If "Can't reach Appy at yeyeye:8005", the phone may not resolve `yeyeye` (MagicDNS off on the
phone): use `100.105.113.82:8005`. The full MagicDNS name (`yeyeye.<tailnet>.ts.net`) won't work:
Android only sends plain HTTP to the two addresses above, and the app says so.

To pair again (a new laptop, a lost token): ⋮ → **Unpair**, then a new code from Appy.

## Using it

- **Whiteboard** / **Photo**: what the next shot is for. Whiteboard files it under the project
  picked below the chips (General by default); Photo asks Appy about it, with the words typed or
  said.
- The shutter starts a new thread; once Appy has answered, the words box sends replies in it.
- 🎤 on: hold the mic button beside the words box and speak (up to 30 s); the laptop's Whisper
  types it in. 🔊 on: Appy's replies are spoken on the phone.
- 🖼 (or Share → Appy from another app): **Save to laptop** keeps the originals byte for byte in
  `~/Pictures/Appy/`; **Send to Appy** (one photo) sends it like a shot.
- A message that didn't go (laptop off, no signal) says "not sent · tap to retry". Photos that
  didn't save are named in a notice, and a **Retry** button stays under the shutter until they're
  sent.

Replies only arrive while the app is open: there's no background service and no notifications.
