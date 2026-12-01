# Security

AirKeys Zero types on, and moves the mouse of, the PC it is paired with, so its security model
matters.

## How it is protected

- **Pairing only on request.** AirKeys makes the CardputerZero discoverable as "AirKeys Zero" only
  while *Pair a new PC* is open in the app (3 minutes at most, enforced by BlueZ itself even if
  AirKeys stops).
- **Only AirKeys' own PCs receive keystrokes.** The keyboard channels accept only computers that
  paired through AirKeys' pairing mode (a list kept in `/var/lib/airkeys-zero/state.json`).
  Devices paired with the CardputerZero for other reasons (headphones, a phone using it as a
  speaker) are refused, even if trusted. *Forget this PC* removes the PC from that list and from
  Bluetooth; if that PC is connected at that moment it is also told to drop its pairing (otherwise
  remove AirKeys Zero in the PC's Bluetooth settings too).
- **The system's Bluetooth settings are left alone.** Outside pairing mode AirKeys does not change
  whether the CardputerZero is pairable or visible for other uses.
- **Unprivileged service.** `airkeysd` runs as the `airkeys-zero` system user with only
  `CAP_NET_BIND_SERVICE` (to listen on the Bluetooth HID channels) and `CAP_NET_RAW` (to set the
  Bluetooth device class), under systemd sandboxing (`ProtectSystem=strict`, `NoNewPrivileges`).
- **Who can send keystrokes.** The local socket `/run/airkeys-zero/hid.sock` is accessible only to
  members of the `input` group. Those users can already read the keyboard, so this does not widen
  access, but be aware that any process running as such a user can type on the paired PC.
- **No network access.** AirKeys Zero uses Bluetooth only; it opens no network sockets.

## Things to know

- Pairing uses Bluetooth "Just Works" (no PIN), like most keyboards without a screen prompt.
  Pair in a place where you trust the nearby devices.
- Installing the package creates the `airkeys-zero` system user (in the `input` group) and enables
  its service, hooked to `bluetooth.service` so that it starts whenever Bluetooth starts. It never
  starts Bluetooth itself (updating from 0.1.0 restarts it once, to undo 0.1.0's own change). The
  only change to the system's Bluetooth is the one-time Bluetooth setup, made only when you accept
  it in the app:
  `/usr/bin/airkeys-zero-bluetooth`, run through `sudo`, makes `bluetoothd` run without its `input`
  plugin, so classic Bluetooth keyboards/gamepads cannot connect *to* the CardputerZero. Undo it
  from the menu (also while Bluetooth is stopped) or by uninstalling. Applying or undoing it
  restarts Bluetooth, which drops its connections for a moment; a Bluetooth service that had
  failed is started again, since the setting may be what made it fail. If another
  `bluetooth.service` drop-in decides the command line (for example from
  `systemctl edit bluetooth`), the helper says so instead of restarting Bluetooth for nothing.
- The password typed for that setup goes straight to `sudo` on its standard input: it is never
  shown, logged, stored or put on a command line, and sudo is told not to remember it (`-k`).
- Purging the package leaves `/var/lib/airkeys-zero/state.json` (the Bluetooth addresses of the
  PCs paired through AirKeys); delete that folder by hand if you want it gone.

## Reporting a vulnerability

Please report security problems privately through
[GitHub's private vulnerability reporting](https://github.com/nikeon6/airkeys-zero/security/advisories/new)
rather than in a public issue. You will get an answer as soon as possible.
