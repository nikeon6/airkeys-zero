# Changelog

All notable changes to AirKeys Zero. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/).

## [0.3.0] - Unreleased

### Added

- **Voice dictation, offline, in Spanish or English.** Speak to the CardputerZero and AirKeys types
  it on the PC. The speech is recognized on the CardputerZero itself with Vosk, with no internet:
  the audio never leaves the device and is never written to a file, and neither the audio nor the
  recognized text is ever logged. It is **off** until you choose a language in the new menu row
  **Voice dictation** (*Off*, *Spanish* or *English*, independent of the screen's language). See
  [README](README.md#voice-dictation).
- **Ctrl+Alt+V** (only while dictation is on; otherwise it reaches the PC as before): tap it to start
  and to finish, or hold V while you speak (push-to-talk). Dictation is a mode of the main screen:
  a red microphone in the header while the microphone is on (blue: model loaded; grey: dictation on,
  model not loaded), a status line with a level meter, the last phrase typed and the words being
  heard, and a line for notes and countdowns. Only finished phrases are typed. Other keys keep going
  to the PC, in order: while a phrase is on its way they wait for it, and a key pressed while words
  are still being heard finishes that phrase first. Esc discards the unfinished phrase (or stops the
  typing); Ctrl+Alt+Esc, Ctrl+Alt+M and Ctrl+Alt+Q finish (or drop) first.
- **What gets typed**: spaces and capitals from what AirKeys typed last, `¿` and `¡` added in
  Spanish when the whole question or exclamation is in one phrase, `I` in English, numbers as words,
  no automatic period. Accents and `ñ` are typed with the Spanish (Spain) layout's own keys; with the
  US layout they are dropped (`á` → `a`) and the screen says so. Caps Lock on the PC is taken into
  account. A lone word the recognizer is unsure of (a click, a noise) is not typed.
- **Spoken commands**, on by default (menu: **Spoken commands**), in the dictation language:
  punctuation (*punto*, *coma*, *interrogación*…; *period*, *comma*, *question mark*…), quotes,
  parentheses and hyphens anywhere in a phrase; *nueva línea* / *new line*, *nuevo párrafo* / *new
  paragraph* and *punto y aparte*, which press Enter, only at the end of a phrase; and, said on their
  own, *borra eso* / *scratch that* (deletes the last dictated phrase, within 30 seconds and only if
  nothing was typed through AirKeys since), *borra palabra* / *delete word*, *borra letra* / *delete
  letter*, *deshacer eso* / *undo that* and *terminar dictado* / *stop dictation*. A command after an
  article (*el punto*, *a period*) or before *de* / *of* (*punto de vista*) is a word, and so is a
  one-word command after *este*, *that* and the like (*este punto*; but *what is this question mark*
  gives *What is this?*), and any command that presses Enter, Backspace or Ctrl when the recognizer
  is not sure of every word.
- **The Voice dictation menu**: *Dictate now*, *Dictation*, *Spoken commands*, *Pause desktop*, the
  Spanish and English models (download or delete) and *How to dictate*.
- **Speech models, downloaded once and only when you confirm**: a screen names the size (40 MB
  Spanish, 41 MB English), the source and the licence before Enter downloads it; then a progress
  screen (Esc cancels), errors with a retry, and *How to dictate* the first time. The models are the
  official Vosk small models (`vosk-model-small-es-0.42`, `vosk-model-small-en-us-0.15`, Apache-2.0,
  Alpha Cephei Inc.), unchanged, from AirKeys Zero's own GitHub release `voice-models-1`. The zip's
  size and SHA-256 and every file's are pinned in the code, the unzip refuses anything but the
  pinned files, and the model goes into `~/.local/share/airkeys-zero/models` (58 and 68 MB, only
  readable by your user), with a narrower recognizer search than the model's own (half the decoding
  memory for the same accuracy in our tests).
- **The speech process**, `/usr/lib/airkeys-zero/airkeys-zero-voice`: started by the app only while
  dictation is on, it records through PipeWire (`pw-record`) and recognizes with the Vosk library
  shipped in the package. It loads the model on the first dictation (you can speak while it loads),
  stays loaded 5 minutes after the last one, then exits and gives its memory (about 120 MB) back.
  Hardened: clean environment, fixed command line, no new privileges, not dumpable, no core dumps,
  and the first process the kernel kills if memory runs out.
- **Memory guard and HDMI desktop pause.** The model needs about 125 MB of free memory (Spanish) or
  150 MB (English), more than is free while the CardputerZero's own HDMI desktop runs; with it
  running, the text came 7 to 11 seconds after the speech in our tests, with it paused 2 to 4. New
  setting **Pause desktop**: *Always* (the default: the desktop is paused while the model is
  loaded, explained once on a screen of its own before the first pause and announced with a message
  each time), *Ask* (only when memory is short) or *Never*. Apps open on that desktop close. It is
  never paused with an HDMI screen or a VNC/RDP viewer connected, and it comes back by itself when
  the model unloads, when dictation is turned off, when AirKeys exits or crashes, when an HDMI screen
  is plugged in, and after 2 hours at most. Without enough memory, dictation does not start (*Low
  memory for dictation*) instead of freezing the CardputerZero, and while the model is loaded
  AirKeys checks every 2 seconds and stops it when memory runs short.
- **If the PC disconnects while you dictate**, the microphone goes off and what the PC never got
  stays on screen: Enter reconnects, types it and listens again.
- **airkeysd types dictated text** for the app: a new message carries up to 500 key reports, and
  `airkeysd` sends one every 12 ms (slower while the link is busy, back to 12 ms after), so no
  character is lost: around 35 to 40 characters a second. It answers only the app that sent them,
  and stops at once when any other key, mouse or media report arrives, the PC disconnects or changes,
  or pairing starts. Its status now lists `"features": ["type"]`.

### Changed

- **New permission: microphone.** AirKeys now declares the microphone. It is only on while the
  red microphone shows at the top of the screen, and only while you dictate.
- **New network use, only when you ask**: the one-time download of a speech model, from AirKeys
  Zero's GitHub release (`github.com`, which redirects to `release-assets.githubusercontent.com`),
  over HTTPS, identified only as `AirKeys-Zero/<version>`. Nothing is downloaded until you press Enter
  on the download screen, and nothing about the models is checked or downloaded afterwards.
- **New root helper, `/usr/bin/airkeys-zero-desktop`**, which the app runs through sudo (no password
  on a stock CardputerZero) to pause the HDMI desktop: it stops LightDM inside a temporary systemd
  unit whose long-lived process is unprivileged, and systemd starts LightDM again when the pause
  ends, even if AirKeys is killed. Its worst misuse equals `sudo systemctl stop lightdm`. It is not
  setuid, and no sudoers rule is shipped. Set **Pause desktop** to *Never* to keep it from running.
  See [SECURITY.md](SECURITY.md#the-desktop-pause).
- **The package is now `arm64`** (`airkeys-zero_0.3.0_arm64.deb`; before it was `all`), because it
  contains a native library: Vosk 0.3.45's `libvosk.so` for aarch64, from Vosk's official PyPI wheel,
  with three SHA-256 pins checked at build time and one documented change (its unused dependency on
  `libatomic.so.1` removed, so no new package is needed). Its licences, and those of the libraries
  inside it, are in `/usr/share/doc/airkeys-zero/THIRD-PARTY-NOTICES`. See
  [SECURITY.md](SECURITY.md#the-speech-library). Updating from 0.2.x in AirKeys' own menu works as
  before, and no package is added or removed.
- The main menu has a new row, **Voice dictation**, after **Language**; the rows above it stay where
  they were. With dictation on, the main screen's hint reads *Ctrl+Alt + V dictate · M mouse · Esc
  menu*, and Ctrl+Alt+V no longer reaches the PC.
- No update check runs, and no update notice is shown, while you dictate or on the dictation
  screens.
- Uninstalling AirKeys keeps downloaded speech models in your home folder: delete them from the menu
  first, or with `rm -r ~/.local/share/airkeys-zero` (see [README](README.md#uninstall)).

## [0.2.2] - 2026-12-04

### Changed

- **Faster in-app updates.** When every package the new version needs is already installed (the
  usual case), AirKeys now installs it with `dpkg` alone instead of `apt-get`, which skips
  `apt-get`'s two slow parts: it first read all the system's package lists (more than 20 seconds on
  a CardputerZero, while the screen said *Installing 0%*), and after the package was in place it ran
  its own follow-up jobs before ending (in the update to 0.2.1 it ended 30 seconds after the package
  was installed). When a new version needs a package that is missing or too old, or something
  installed conflicts with it (either way round), AirKeys uses `apt-get` exactly as before. Like
  `apt-get`, AirKeys first waits up to 2 minutes for another installation to finish, and decides
  between `dpkg` and `apt-get` only once it holds the package system's lock, so nothing can change
  the installed packages in between. This applies to updates installed by 0.2.2 and later: the
  update to 0.2.2 itself is still installed by your current version, the old way.
- **The update screen's bar always moves.** One bar now shows the whole update from 0 to 100 %, with
  its percentage beside it: checking the Store, starting the installer, downloading, checking the
  download, a new step *Preparing the install…*, installing and restarting. While a step has nothing
  to report, the bar keeps creeping forward slowly, and it jumps ahead when real progress arrives;
  it never goes back. If a step takes much longer than usual, or its progress has not moved for a
  while, the screen says *This can take a minute; it is normal*. The download and the installation
  still show their own percentage next to their name.

## [0.2.1] - 2026-12-04

### Fixed

- **The likely cause of the Bluetooth chip freezes, and of the air mouse's stutter and crackling sound
  while the CardputerZero's WiFi is on: WiFi/Bluetooth coexistence was off.** The CardputerZero's
  WiFi and Bluetooth are one chip (a CYW43439) with one radio and one antenna, and Raspberry Pi's
  chip settings file for the Compute Module 0 with this chip has coexistence off (`btc_mode=0`),
  unlike its files for its other 4343x/43455 boards. Without it the WiFi corrupts Bluetooth frames
  whenever it is busy, and the PC's sound playing through the CardputerZero can freeze the chip.
  AirKeys now turns coexistence on **by default** (see *Added*). Measured on a CardputerZero with
  the PC sending its sound to it and the WiFi on 2.4 GHz: 17, 117 and 1634 corrupted Bluetooth
  frames in three runs (5, 5 and 60 minutes) with it off, 0 in each with it on. With it off,
  switching the PC's sound to the CardputerZero froze the chip within 4 minutes; with it on the chip
  did not freeze in our tests, and the sound played while the keyboard and the air mouse kept
  working. The WiFi kept working normally in those runs, with the same packet loss and no
  disconnections. You can turn it off in the menu.
- **If the Bluetooth chip stops answering, AirKeys now notices it, also while connected to the PC
  (within seconds while you type, within about a minute when idle), and restarts it by itself.** A frozen chip looks like a working connection: nothing
  reaches the PC, yet an idle connection shows nothing wrong, and with keys waiting the system gives
  up on it only after about 45 seconds. Now the AirKeys service also checks the chip while a PC is
  connected (see below); when it does not answer, the service drops the dead connection, the app
  restarts the chip and AirKeys reconnects. While you type, it notices 6 to 16 seconds after the
  first key that does not arrive, and the restart and reconnection take about 10 to 15 seconds more.
  An idle connection is checked every minute, so with the app open it is usually fixed before you
  notice. Each freeze whose time is known came while the PC was playing its sound through the
  CardputerZero with the WiFi on 2.4 GHz and coexistence off (see the first entry). With
  coexistence on the chip did not freeze in our tests, but this automatic restart stays as a safety
  net.
- **No connection after an update until the CardputerZero was restarted.** Some updates found the
  CardputerZero's Bluetooth chip not answering when they restarted AirKeys' service (`command 0x0c24
  tx timeout` in the kernel log); where the logs show when, it had stopped some minutes before.
  Bluetooth and AirKeys kept running, but no PC could connect and pressing keys never reconnected.
  AirKeys now notices and restarts the chip, as described below; restarting the CardputerZero still
  fixes it too.

### Added

- **WiFi/Bluetooth coexistence, on by default**, kept on by a new small background service,
  `airkeys-zero-coex.service`, also while the app is closed: it sets the chip's `btc_mode` to 1 and
  `btc_params` 1 and 8 to 30000 and 20000 (the values Raspberry Pi uses on its other boards), checks
  them when it starts, 2 seconds after the WiFi connects or drops and every 30 seconds (every 2
  minutes once stable), and sets again only what differs. The chip keeps two of the values only when
  they are set while the WiFi is connected, so with the WiFi off it sets the mode at once and the
  rest when the WiFi connects. It acts only on the CardputerZero's own WiFi chip, leaves a chip that
  already had coexistence on alone, and re-applies at most 20 times an hour. Nothing outlasts a
  restart of the CardputerZero. See [README](README.md#wifibluetooth-coexistence).
- **A one-time screen, *WiFi/BT coexistence on***: the first time you open AirKeys with coexistence
  in effect (after the Bluetooth setup, if that is still needed), it says what was turned on, what
  it costs and that the menu turns it off. Enter, Esc or Backspace close it.
- **Menu row *WiFi/BT coexistence*** (only on the CardputerZero's built-in WiFi chip): *On*, *Off*
  or *Pending* (not in effect yet), with a line below saying why. Enter on *On* asks *Turn
  coexistence off?* and then turns it off; Enter on *Off* turns it on again; Enter on *Pending*
  starts the service again if it is not running (if it is, it keeps trying by itself and Enter only
  says so). These run through sudo like the Bluetooth setup, and are refused, with a note, while a
  chip restart or an update install runs (try again afterwards).
- `airkeys-zero-bluetooth coex-off`, `coex-on`, `coex-status` and `coex-uninstall`: turn
  coexistence off (the marker `/etc/airkeys-zero/coex-off` keeps the service from starting, and the
  chip gets its own values back) or on again, print the service's last report (any user), and the
  clean-up run on removal (which also forgets that you turned it off: a reinstall turns it on again,
  and the one-time screen says so again). They have their own lock, so they never make the chip check after an
  update skip. Exit status 6: not the CardputerZero's built-in WiFi chip, nothing changed.
- The service's *not responding* and *connected to* log lines, and the app's line for each
  automatic chip restart, end with the coexistence state (for example `WiFi/BT coexistence: on
  since 21:04 (1/30000/20000)`).
- **Hold Esc for 3 seconds on the menu to exit AirKeys**, as in other CardputerZero apps. A quick
  tap of Esc still closes the menu, now when you let go of the key. Hold it for half a second and a
  note says to keep holding; let go once the note is up, or press another key, and AirKeys stays
  on the menu.
- The AirKeys service checks that the Bluetooth chip answers (HCI *Read Local Version*, over a raw
  HCI socket, with the `CAP_NET_RAW` it already has): 5 seconds after Bluetooth is ready; every
  minute while a PC is connected; while you type or move the mouse, whenever the chip has not
  answered in the last 10 seconds; and when a reconnect, a QoS request or a Bluetooth call times
  out. At most one check every 10 seconds (a sign within that time leads to one check when it
  ends), so typing costs one tiny command every 10 seconds. Two checks in a row without an answer
  within 3 seconds mean the chip is stuck: the service drops a connected PC's link (nothing reaches
  it any more), stops paging PCs, refuses pairing and reports it to the app. An answer, a PC
  connecting, or the chip's adapter going away and coming back ends it.
- **The app restarts a stuck chip by itself**, without asking: *Restarting the Bluetooth chip…*,
  then *Bluetooth chip restarted*, and AirKeys reconnects to the last PC. It does so through
  `sudo -n` only (never a password prompt), at most twice per rolling hour, only from the main
  screen or the menu and never while an update installs (a check for updates does not delay it).
  Each automatic restart is logged with its time and result.
- When it cannot (sudo needs a password, the hour's two restarts are used up, or a restart failed),
  the status line says *Bluetooth chip not responding* with *Enter: restart the chip* below it, and
  **Restart Bluetooth chip** appears at the top of the menu. Enter restarts it, asking for the
  password only if sudo needs one. *Enter: restart the chip* waits until you have stopped typing:
  Enter does it only once the message has been on screen for 2 seconds with no other key pressed
  (in mouse mode, also no click and no pointer movement), so an Enter at the end of a line you are
  typing, or the one that only wakes a dark screen, goes to the PC as usual. After a second failure,
  or when there is no chip AirKeys can restart, it says *Restart the CardputerZero.*
- `airkeys-zero-bluetooth reset-controller` and `check-controller`: restart the Bluetooth chip by
  rebinding its UART driver (which reloads its firmware), or check it first and restart it only if
  it does not answer twice. They take no other argument; what they rebind is read from sysfs (see
  [SECURITY.md](SECURITY.md#restarting-the-bluetooth-chip)).
- After an update, the package schedules `check-controller` 45 seconds after restarting AirKeys'
  service, as a transient systemd timer (`airkeys-zero-btcheck`, created with `systemd-run`; no unit
  file is shipped). It also covers updates made while AirKeys is closed. Nothing is scheduled where
  `policy-rc.d` forbids restarting services. Removing the package, or going back to an older
  version, cancels a pending check.
- Developer knob `AIRKEYS_FAKE_STUCK=1` (see [CONTRIBUTING.md](CONTRIBUTING.md#developer-knobs-airkeysd)):
  the service ignores the chip's answers, to try the restart on a device, with or without a PC
  connected.

### Changed

- **Permissions.** The new coexistence service is not root: it runs as the same `airkeys-zero`
  user as `airkeysd`, with one capability, `CAP_NET_ADMIN` (needed for the WiFi driver's vendor
  command), and may open only netlink and local sockets (no IP network). The code lets it send only
  reads and writes of the three coexistence values, in range. `airkeysd`'s own permissions do not
  change. The service is on by default and starts with AirKeys' Bluetooth service; it does not ask
  first, but the app tells you once and the menu turns it off. Details in
  [SECURITY.md](SECURITY.md#wifibluetooth-coexistence).
- Removing AirKeys, or going back to a version without the coexistence service, stops it and gives
  the chip its own values back (if the chip cannot take them then, they come back when the
  CardputerZero restarts).
- The app ⇄ daemon protocol gains the error code `bt_stuck`. Apps older than 0.2.1 show the code
  itself in the status line.
- `airkeysd` follows its Bluetooth adapter going away and coming back (a restarted chip is a new
  adapter): it sets it up again, pages the last PC and checks the new chip.
- New per-user file `~/.config/airkeys-zero/chip.json`: the times of the automatic chip restarts,
  so that reopening AirKeys does not renew the hourly limit.
- While Bluetooth gets ready again after the Bluetooth setup or a chip restart, the status line
  says *Getting Bluetooth ready…* until the service has an adapter again.

## [0.2.0] - 2026-12-03

### Added

- **Linux PCs.** *Pair a new PC* first asks whether the new PC runs Windows or Linux, then shows
  that system's pairing steps. AirKeys remembers the system for each PC; PCs paired with an earlier
  version count as Windows, and a one-time hint (*Linux PC? Menu > PC system*) tells you where to
  change it.
- **PC system** menu item: Windows or Linux for the connected PC (or, if none is connected, the
  last one). With several PCs, the bottom line says which PC it applies to. In keyboard mode the
  main screen shows the system.
- Linux with the Spanish layout: `~` is typed with AltGr+Ñ, and **Ctrl+Alt+1-6** and
  **Ctrl+Alt+E** type `|` `@` `#` `~` `€` `¬` `€`, as they do on Windows. Other Ctrl+Alt shortcuts
  reach the PC unchanged.
- **Update check.** While AirKeys is open, at most once a day, it checks the CardputerZero Store's
  public app list for a newer AirKeys. A new version shows a green badge in the header, a one-time
  notice and **Update to X** at the top of the menu.
- **Update to X** downloads the new package from the Store's official release files over HTTPS,
  checks it and installs it (it may ask for your password, like the Bluetooth setup), then restarts
  AirKeys, which says *Updated to X*.
- **Check for updates** menu item: Enter checks now; ←→ turns the automatic check on (*Auto*, the
  default) or *Off*.
- `/usr/bin/airkeys-zero-update`, the root helper behind the update. AirKeys runs it only through
  sudo; it fetches the Store's list again itself, downloads the package from the Store's own release
  addresses and checks its size, checksums and package fields before installing it with apt-get
  (see [SECURITY.md](SECURITY.md)).
- Updates accept both `all` and `arm64` packages (an `arm64` one only on an arm64 system), and a
  newer version AirKeys cannot install itself shows *AirKeys X is in the Store* with a pointer to the
  Store app instead of *up to date*.

### Changed

- The store listing declares network access. It is used only for the update check and for
  updates: nothing you type, no account or device ID and nothing about your PC is sent. The Bluetooth
  service (`airkeysd`) still has no network access.
- `airkeysd` stores each PC's system in `/var/lib/airkeys-zero/state.json` (`"pcs"`). The list of
  PCs keeps its 0.1.x format, so going back to 0.1.1 still works (its PCs then type as Windows).
- The app ⇄ daemon protocol gains the `system` field of `pair`, the `system` command and the status
  fields `system` and `pcs`.
- **Ctrl+Alt+Esc** and the first-run menu open on *Pair a new PC*, also while an update is on
  offer. The menu keeps the selected item when items appear or disappear.
- New per-user files in `~/.config/airkeys-zero`: `update.json` (when the Store was last checked,
  the version on offer) and `hints.json` (one-time hints already shown).
- Clearer Bluetooth setup screen: it says why the setup is needed, that it is needed only once and
  that audio and BLE keyboards keep working. How to undo it stays in the menu (**Bluetooth setup**)
  and in the docs.
- The docs say that on a stock CardputerZero the Bluetooth setup and updates need no password (its
  setup wizard gives the user passwordless sudo); AirKeys still asks for one where sudo needs it.

### Fixed

- **Restart loop before the Bluetooth setup.** While `bluetoothd` still had its `input` plugin,
  the AirKeys service exited at start (the plugin holds the HID profile) and systemd restarted it
  every few seconds until the setup was done. The service now stays up and waits for the setup, and
  the app shows *Bluetooth setup needed*, also when it cannot reach the service.
- **Drags no longer let go by themselves.** While a mouse-button key is held, the keyboard can
  report it up for a fraction of a second when the finger's pressure changes (for example while
  tilting the CardputerZero), and the PC dropped what was being dragged. After a hold, AirKeys now
  releases the button on the PC 0.3 s after the key goes up and ignores such short gaps. Clicks and
  double clicks are sent at once, as before.
- **Smoother air mouse.** On a Windows PC the pointer stuttered: the PC checks the Cardputer for new
  movement only about every 25 ms, so mouse reports piled up and arrived in bursts. AirKeys now asks
  the PC to check every 10 ms (Bluetooth QoS) once it connects. Measured on a real CardputerZero:
  pauses of more than 50 ms went from 11-93 per minute to none. A PC that refuses simply keeps its
  old rate.
- If Bluetooth itself (`bluetoothd`) stops or crashes while AirKeys runs, the status line says
  *Bluetooth service stopped* instead of *Disconnected · press any key*, and **Pair a new PC** says
  so instead of waiting. The service sets itself up again when Bluetooth is back.
- If the service cannot open the Bluetooth keyboard channels for another reason, the status line
  says *HID channels unavailable* (see [Troubleshooting](docs/TROUBLESHOOTING.md)).

### Notes

- AirKeys 0.1.1 cannot update itself: install 0.2.0 from the Store app (**Installed → AirKeys
  Zero**, Enter, then **7**). Updates from inside AirKeys start with the version after 0.2.0.

## [0.1.1] - 2026-12-01

### Changed

- The Bluetooth change AirKeys needs (`bluetoothd` without its `input` plugin) is no longer made by
  the package. The first time, AirKeys explains it and applies it with your password (sudo) only if
  you accept. It can be undone from the menu (**Bluetooth setup**) and is undone on uninstall.
- Updating from 0.1.0 restarts Bluetooth once to undo 0.1.0's own change; AirKeys then asks for the
  setup the next time it opens.
- Packaging follows the CardputerZero Store install rules: the service's launcher moved to
  `/usr/lib/airkeys-zero/airkeysd`, the service runs as a new `airkeys-zero` user created by the
  install script (0.1.0's `airkeys` user is no longer used), and purging leaves
  `/var/lib/airkeys-zero` (the list of paired PCs) in place.
- Installing never starts the Bluetooth service (only updating from 0.1.0 restarts it, once). The
  AirKeys service now follows Bluetooth: it starts whenever Bluetooth starts.
- 0.1.0's `airkeys` user is taken out of the `input` group when updating.
- The package recommends `sudo`, declares its installed size and ships `md5sums`.

### Added

- `airkeys-zero-bluetooth enable|disable|status` to apply or undo the Bluetooth setup by hand. It
  checks that the setting really takes effect (another `bluetooth.service` drop-in can override
  it) and puts things back as they were if Bluetooth does not restart with it.

## [0.1.0] - 2026-12-01

First public release.

### Added

- Bluetooth Classic HID keyboard, mouse and media keys for Windows (or any PC), with no PC
  software needed.
- Every CardputerZero key: base, Sym and Fn layers (F1-F12, arrows, navigation keys, Print Screen)
  and media keys (play/pause, previous/next, volume, mute, brightness).
- Sym-layer symbols typed correctly for the PC's **Spanish (Spain)** or **English (US)** layout,
  including dead keys.
- Mouse mode (**Ctrl+Alt+M**) with three ways to point: gyroscope air mouse, tilt joystick and
  arrow keys (with acceleration and Shift for precision); left/right/middle buttons, drag, wheel.
- Pairing from the app menu, automatic reconnection to the last PC on a key press, several PCs
  remembered, *Disconnect* to switch PCs, *Forget this PC* (also tells a connected PC to drop the
  pairing).
- Screen showing the connection, the PC's Caps Lock state and the battery; English and Spanish
  interface.
- Battery saving: the screen turns off after the launcher's idle time while typing keeps working.
- Unprivileged `airkeysd` system service (`airkeys` user, two capabilities, systemd sandboxing).

[0.3.0]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.3.0
[0.2.2]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.2.2
[0.2.1]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.2.1
[0.2.0]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.2.0
[0.1.1]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.1.1
[0.1.0]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.1.0
