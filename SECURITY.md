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
- **Unprivileged service.** `airkeysd` runs as the `airkeys` system user with only
  `CAP_NET_BIND_SERVICE` (to listen on the Bluetooth HID channels) and `CAP_NET_RAW` (to set the
  Bluetooth device class), under systemd sandboxing (`ProtectSystem=strict`, `NoNewPrivileges`).
- **Who can send keystrokes.** The local socket `/run/airkeys-zero/hid.sock` is accessible only to
  members of the `input` group. Those users can already read the keyboard, so this does not widen
  access, but be aware that any process running as such a user can type on the paired PC.
- **No network access.** AirKeys Zero uses Bluetooth only; it opens no network sockets.

## Things to know

- Pairing uses Bluetooth "Just Works" (no PIN), like most keyboards without a screen prompt.
  Pair in a place where you trust the nearby devices.
- While AirKeys Zero is installed, `bluetoothd` runs without its `input` plugin, so classic
  Bluetooth keyboards/gamepads cannot connect *to* the CardputerZero. Uninstalling restores it.

## Reporting a vulnerability

Please report security problems privately through
[GitHub's private vulnerability reporting](https://github.com/nikeon6/airkeys-zero/security/advisories/new)
rather than in a public issue. You will get an answer as soon as possible.
