# StreamDeck (ESP32-S3)

A homemade stream deck with 8 tiles (4×2): an ESP32-S3 with a 3.5" touchscreen that shows up on the computer as a USB keyboard and as a serial channel. Works on Windows, macOS and Linux, including behind a KVM switch.

## What can a tile do?

| Type | Example (action text) | Works without the app? |
|---|---|---|
| Key combination | `ctrl+c`, `alt+tab`, `ctrl+shift+esc`, `f5` | yes |
| Key per OS | `mod+v` = Ctrl+V on Windows/Linux, Cmd+V on a Mac | yes (without the app: always Ctrl) |
| Volume / music | `volup`, `voldown`, `mute`, `playpause`, `next`, `prev`, `stop`, `ff`, `rew` | yes |
| Mute microphone | `mic` | no |
| Program / folder / website | `open:firefox`, `open:Spotify`, `open:https://youtube.com` | no |

- The stream deck sends keys and volume/music itself, as a keyboard. Every computer understands that right away, without extra software.
- `mic` and `open:` are carried out by the app on the computer the stream deck is connected to at that moment. If the app isn't running there, the tile gets a red border when you press it.
- If you hold down a volume tile, the volume keeps changing.
- In the app you pick all of this from a list. You only need to know the action text above if you want to type it yourself.

`ff` and `rew` (fast-forward and rewind) are official media keys, but not every music player responds to them.

## Images, emoji and icons

- **Icon:** if you choose an action such as microphone, volume, play or a program, the app automatically adds a matching icon when you save. For a program that's its own icon (Firefox, Spotify, ...), for a website a globe and for a folder a folder. You can turn this off with the "Add a matching icon when saving" checkbox in the tile window, and the **Icon** button adds it later anyway.
- **Your own image or emoji:** via **Choose image…** or **Emoji…**; this replaces the icon. The tile window shows a preview of the tile on the left, and nothing is sent to the stream deck until you click **Save**. **Remove** removes the image. Transparent areas become black. A photo is cropped to a square; a logo with a transparent background fits on in its entirety.
- **Color:** a tile without an image shows its name on a colored background. In the tile window, choose a color from the row, your own color via **Custom…**, or **Default**. On a light color the text automatically turns dark. The color is stored on the stream deck and included in the local copy (firmware 12 or newer).
- **Red stripe = muted:** a "Mute microphone" or "Mute speakers" tile gets a red stripe as long as that computer's microphone or sound is off. This also works if you mute with the keyboard, via the taskbar or in another program: the app checks every second. The stripe only works if the app is running on that computer. On Windows this needs `pycaw`; the built app already includes it.

## Strip below the tiles

If you turn on **Strip** in the app, the tiles move up and this appears below them:

```
[🎤] [🔊] 60%   Song title                       [album art]
                Artist
```

If you turn it off again, or the stream deck is connected to a computer without the app, the tiles move back to the middle.

**Icons:** red when there's activity, gray when there's nothing.
- **Windows and Linux:** red as long as there's actual sound, so when you're talking or music is playing.
  - The speaker is only measured while that device is playing something.
  - The microphone is only measured while another program is using it, such as during a call or recording. So the app never listens in on its own.
- **macOS:** red as long as the device is in use, just like macOS's orange dot. Measuring live sound isn't possible there without extra software.

**Volume:** next to the speaker is your volume slider's level as a percentage. A line through the speaker means the sound is off.

**Now playing:** the title (24 px) and artist (16 px) appear next to the icons, with the 72×72 album art on the right. Accents and, for example, Japanese characters are displayed correctly. This disappears when paused or silent.
- **Scrolling like in Spotify:** if a title or artist doesn't fit, it stays still for 2 s and then scrolls left until the start is back, with a short gap. Title and artist scroll independently.
- The stream deck does this scrolling entirely by itself, without the app or USB traffic. Each line is drawn once; after that only the visible part moves.
- Linux: any player with MPRIS, such as Spotify, Firefox and VLC.
- Windows: Windows media controls.
- macOS: Spotify only. The first time, macOS asks for permission to control Spotify.
- The album art is fetched once per song and is only kept in the stream deck's working memory.

**Settings…** (next to the "Strip below the tiles" switch): choose which microphone and which speakers the strip follows, or "None" (at least one). "Default" follows your system setting. This is also where you turn "now playing" on or off.

**Resource use:** without a stream deck, 0%. When nothing is playing, almost nothing as well (measured at 0.03%). During playback, measuring on Linux costs about 0.8% of one core. Something is only sent to the stream deck when an icon changes color, the volume changes or a new song starts. On macOS it goes through CoreAudio inside the app itself, without helper programs. The helper processes (`pactl`, `parec`, `dbus-monitor`) always stop together with the app, even if it crashes.

**Tested:** everything on Linux. Windows (pycaw, winrt) and macOS (CoreAudio, Spotify) are built but not yet tried on a real machine. If something doesn't work, check the log; see "Troubleshooting".

## Spotify mode (music controls)

The "now playing" box in the strip always has a border: it's a button. Tap it and the stream deck becomes a music controller, like CarPlay or the Spotify Car Thing:

```
 (<)
 +--------+   Title (large)
 | album  |   Artist
 +--------+
 1:23  ========o-----------------------------  3:45
 [sound off] [-]   [previous] [ ▶ / ❚❚ ] [next]   [+]  45%
```

- **Background:** a color gradient based on the album art.
- **Paused:** the song stays on screen, at the correct position. In the normal strip it disappears when paused.
- **Buttons:** play/pause, previous, next, sound on/off, volume down/up (holding repeats). These go straight to the computer as regular media keys, so they work the same everywhere.
- **Timeline:** the position advances on its own. Swipe or tap it to jump to that point in the song.
  - Linux: via MPRIS.
  - Windows: via the media controls.
  - macOS: via Spotify.
- **Back** (top left): back to the tiles.

**Efficient:** Spotify mode only does anything while it's open.
- Outside it, the stream deck draws nothing extra, no timeline runs, and the app reads no position and creates no large album art.
- Measured in normal mode: 0% CPU.
- Even in Spotify mode it's very little. The position advances on the stream deck itself, and the app only sends something on a new song, play/pause or a jump. On Windows and macOS the app checks once per second, only while the mode is open.

## Separate tiles per computer

Every computer with the app gets its own set of 8 tiles: labels, actions and images.

### Every deck works right away

Every computer also keeps its own tiles locally, in the `tegels` folder next to the log. That local copy is what counts. When you connect a stream deck, even a different or new one, the app compares the deck with the copy and only writes what's different. If everything already matches, that takes only a fraction of a second. With a new deck it takes a few seconds.

- **First time:** if a computer doesn't have a local copy yet, the app takes over the tiles from the first deck they're already on. It then also reads back the images; this requires firmware 9.
- **Empty deck:** an empty deck is never taken over. Otherwise the app would then wipe another deck.
- **Changes:** whatever you change in the app about your own tiles goes to the deck and to the local copy.
- **Editing another computer:** if you edit another computer's tiles via "Tiles of", only the deck changes. If that computer has the app itself, it restores its own copy when it connects. So it's better to edit them on that computer itself.
- **Default:** that set exists only on the deck itself and doesn't belong to any computer.

### Profiles on the deck

- **Default**: the set for computers without the app. The stream deck also shows it right after switching the KVM, until the app on the new computer checks in (usually 1 to 2 seconds).
- **New computer**: the first time the app checks in, that computer gets a copy of Default. After that you edit it separately from the rest.
- **Space**: there's room for 5 computers plus Default. A sixth computer uses Default; the app tells you so. Even with all images filled in (48 of 112×112, about 1.8 MB), everything fits in the 3.4 MB of storage.
- **Editing other sets**: under "Tiles of" in the app, choose Default or another computer. The stream deck shows those tiles while the window is open.
- **Removing an old computer**: choose it under "Tiles of" and click **Remove**.
- **Recognition**: the stream deck recognizes a computer by a fixed ID that the app creates on first launch (stored in `instellingen.json`). So a different computer name or a moved app folder doesn't matter.

## Installing the app

Install the app on every computer the stream deck is connected to (including behind the KVM). After that it starts automatically when you log in and connects to the stream deck as soon as it's there.

### Windows 10/11

1. Download **StreamDeck-Setup.exe** from the [latest release](https://github.com/Mikaas111/streamdeck/releases/latest).
2. Run the file.
   - The program isn't signed, so Windows may warn you with "Windows protected your PC".
   - If so, choose **More info** → **Run anyway**.

Administrator rights aren't needed. The app appears in the Start menu. Uninstall via **Settings → Apps**.

### macOS and Linux

Paste this into the Terminal:
```
curl -fsSL https://raw.githubusercontent.com/Mikaas111/streamdeck/main/installeer.sh | sh
```
The script downloads the latest version and puts it in its usual place:

| | Where |
|---|---|
| macOS (Apple silicon and Intel) | `~/Applications/StreamDeck.app` (Launchpad, Spotlight) |
| Linux (x86_64) | `~/.local/share/streamdeck-app/` (app menu) |

It also turns on launch at login.

- **Linux:** the stream deck is a serial port. If the script says you need to be in the `dialout` group, run `sudo usermod -aG dialout $USER` once and log in again.
- **macOS:** the first time you plug it in, macOS may ask you to identify the keyboard. Just close that window.

### Usage

If you close the window, the app keeps running in the background. You bring the window back by launching the app again, via the menu, the Start menu or the Dock. To stop it completely, use **Quit**.

After that, updating is done with the **Updates** button in the app (see below).

### Building it yourself (for developers)

In the `app/` folder:
```
python3 bouw_app.py
```
On Windows that's `py bouw_app.py`. The script creates its own build environment with PyInstaller and the packages from `requirements.txt`, builds the app for this operating system and installs it in the locations above.

You can also run it directly with Python: `python3 streamdeck_app.py`, after `pip install -r requirements.txt`. On Linux you also need `python3-tk` and `fonts-noto-color-emoji`.

A few more things per operating system:

- **Muting the microphone:**
  - Windows: via `pycaw`.
  - macOS: the input volume goes to 0, and back when pressed again.
  - Linux: via PipeWire (`wpctl`), PulseAudio (`pactl`) or ALSA.
- **`open:` tiles:**
  - macOS: enter the app's name, for example `open:Spotify`.
  - Linux: `open:spotify` also finds Flatpak and Snap apps.

## Updates

Click **Updates** in the app. The app checks the latest release on GitHub and updates whatever you tick:

- **App:** the new version is unpacked next to the current one. The app then quits, swaps the folders and starts the new version. This only works for the installed app. If you run it from source, use `git pull`.
- **Firmware:** the currently connected stream deck goes into flash mode. The app writes the new firmware to it and the stream deck restarts. This takes about 25 seconds; don't unplug it during that time. Tiles, images and calibration are kept. With "flash again" you can also write the same version again, for example to a second deck.

**Releasing a new version:**

1. Increase `APP_VERSIE` in `app/versie.py`. If the firmware changed, also increase `FIRMWARE_VERSIE` and the number after `OK STREAMDECK` in `src/main.cpp`.
2. Commit and push.
3. Create a tag and push it:
   ```
   git tag v<APP_VERSIE>
   git push --tags
   ```

GitHub Actions then builds the app for Linux, Windows and macOS (Apple silicon and Intel) plus the firmware, and puts everything in a release. See `.github/workflows/release.yml`.

## Resource use

The app is almost always waiting and only wakes up when something happens. Measured on Linux:

| Situation | CPU |
|---|---|
| Stream deck connected, nothing happening | ~0.05% of one core |
| With a microphone or sound tile (red stripe) | ~0.1% |
| Stream deck not connected or KVM on another computer | ~0% |

Memory is about 40 MB.

- **Without a stream deck:** the app checks the list of serial ports twice per second. That costs almost nothing. Only when something new appears there does it search more thoroughly.
- **Red stripe:** this follows system notifications (Linux: PipeWire/PulseAudio, macOS: one small helper process) instead of checking constantly. On Windows the app checks every second; that costs almost nothing there.

## KVM switch

- Until the app on that computer has loaded everything, a loading animation plays: its own profile, the strip, the red stripes and what's playing. That usually takes 1 to 2 seconds. Then the tiles appear all at once, so you never see the screen half built. The same happens when you return from Spotify mode. Without the app, or with an old app, the Default tiles appear automatically after 3 seconds. If you tap the screen while it's loading, they appear immediately.
- Plug the stream deck into a KVM port that **passes USB through as-is**. This is often called "USB 2.0" or "hub". A port for an "emulated" keyboard or mouse only passes through a simple keyboard; then the app actions, and sometimes the media keys too, don't work.
- After switching, the stream deck connects to the new computer and first shows Default. As soon as the app there has connected, usually within 1 to 2 seconds, it switches to that computer's tiles and `mic` and `open:` work too.
- `mod` becomes Cmd as soon as the app on a Mac has checked in. Without the app, or on Windows/Linux, `mod` is Ctrl.

## Troubleshooting

- **Red border when pressed:** the action had nowhere to go. For `mic` or `open:`, the app isn't running on this computer. For other actions, the stream deck isn't connected to any computer.
- **A program tile does nothing:** check the log. On Linux it's in `~/.config/streamdeck/streamdeck.log`, on macOS in `~/Library/Application Support/StreamDeck/` and on Windows in `%APPDATA%\StreamDeck\`.
- **"Port in use":** another program has the serial port open, for example the PlatformIO/CLion serial monitor, or a second (old) app.

## Firmware

You set the grid with `TILE_KOLOMMEN` and `TILE_RIJEN` in `src/config.h` (currently 4×2). The tiles are always square and as large as fits on the screen. The app picks up the grid automatically. After a change, the stream deck rescales all existing square images to the new size on first start; there's no need to upload them again.

Current firmware version: 13.

- **Since 9:** the firmware can read back images (`IMGR`) and reports checksums of all images (`IMGH`). This lets the app quickly see whether a deck matches its local copy. The app also works with firmware 8, but taking over such a deck isn't possible then.
- **Since 10:** the app reports when it's loading and when everything is on the deck (`LICHT:0` / `LICHT:1`).
- **Since 11:** a loading animation plays while loading. The tiles are built in memory and appear all at once.
- **Since 12:** a custom color per tile (`TKLEUR:<i>:<rrggbb|->`, `TKLEUREN`). The default colors are calmer and match those in the app.
- **Since 13:** on-screen text in English ("Music", calibration).

PlatformIO, board `esp32-s3-devkitc-1`. Flash via the UART port (the CH343 port on the dev board):
```
pio run -t upload --upload-port /dev/ttyACM1
```
