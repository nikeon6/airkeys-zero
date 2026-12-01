# Changelog

All notable changes to AirKeys Zero. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/).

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

[0.1.1]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.1.1
[0.1.0]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.1.0
