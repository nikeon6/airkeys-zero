# Changelog

All notable changes to AirKeys Zero. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/).

## [0.2.1] - Unreleased

### Fixed

- **No connection after an update until the CardputerZero was restarted.** Twice, right when an
  update restarted AirKeys' service, the CardputerZero's Bluetooth chip stopped answering
  (`command 0x0c24 tx timeout` in the kernel log). Bluetooth and AirKeys kept running, but no PC
  could connect and pressing keys never reconnected. AirKeys now notices and restarts the chip, as
  described below; restarting the CardputerZero still fixes it too.

### Added

- The AirKeys service checks that the Bluetooth chip answers (HCI *Read Local Version*, over the
  raw HCI socket it already uses for QoS) 5 seconds after Bluetooth is ready, and when a reconnect,
  a QoS request or a Bluetooth call times out (at most every 30 seconds; such a sign within that
  time leads to one check when it ends). Two checks in a row without an answer within 3 seconds
  mean the chip is stuck: the service stops paging PCs, refuses pairing and reports it to the app.
  An answer, a PC connecting, or the chip's adapter going away and coming back ends it.
- **The app restarts a stuck chip by itself**, without asking: *Restarting the Bluetooth chip…*,
  then *Bluetooth chip restarted*, and AirKeys reconnects to the last PC. It does so through
  `sudo -n` only (never a password prompt), at most twice per rolling hour, only from the main
  screen or the menu and never during an update. Each automatic restart is logged with its time
  and result.
- When it cannot (sudo needs a password, the hour's two restarts are used up, or a restart failed),
  the status line says *Bluetooth chip not responding* with *Enter: restart the chip* below it, and
  **Restart Bluetooth chip** appears at the top of the menu. Enter restarts it, asking for the
  password only if sudo needs one (not the Enter that only wakes a dark screen). After a second
  failure, or when there is no chip AirKeys can restart, it says *Restart the CardputerZero.*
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
  the service ignores the chip's answers, to try the restart on a device.

### Changed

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

[0.2.1]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.2.1
[0.2.0]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.2.0
[0.1.1]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.1.1
[0.1.0]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.1.0
