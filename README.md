<p align="center"><img src="assets/icon-256.png" width="128" alt="AirKeys Zero icon"></p>

<h1 align="center">AirKeys Zero</h1>

<p align="center">Turn the <a href="https://docs.m5stack.com/en/CardputerZero">M5Stack CardputerZero</a> into a
wireless <b>Bluetooth keyboard, media remote and air mouse</b> for Windows (or any PC).</p>

<p align="center"><a href="README.es.md">Leer en español</a></p>

<p align="center">
  <img src="screenshot/en/keyboard.png" width="320" alt="Keyboard mode">
  <img src="screenshot/en/mouse.png" width="320" alt="Mouse mode">
</p>

---

## Features

- **Bluetooth Classic HID** keyboard + mouse + media keys. Windows pairs with it like any
  Bluetooth keyboard: no driver or PC software needed.
- **Every key on the CardputerZero**: letters, digits, the Sym layer symbols, Fn layer
  (F1-F12, arrows, Home/End, PgUp/PgDn, Insert/Delete, Print Screen) and media keys
  (play/pause, previous/next, volume, mute, brightness).
- **PC keyboard layout aware**: Sym-layer symbols are typed correctly whether Windows uses the
  **Spanish** or **US** layout (selectable in the menu).
- **Mouse mode** with three ways to point:
  - **Air mouse** with the BMI270 gyroscope: turn the device left/right and tilt it up/down.
  - **Tilt joystick** with the accelerometer, or plain **arrow keys** (with acceleration).
- Reconnects to the last PC when you press a key, like a real Bluetooth keyboard.
- Shows the connection state, Caps Lock state from the PC and the battery level.
- **English and Spanish** user interface (follows the system language; change it in the menu).
- Saves battery: the screen turns off after the launcher's idle time (30 s by default) and any key
  wakes it; keys and the mouse keep working while it is dark.

> **Bonus:** once your PC is paired, Windows may also offer the CardputerZero as a Bluetooth
> **speaker**. That is the CardputerZero's own Bluetooth audio (A2DP), not AirKeys. If Windows switches
> its sound output to it, pick your usual output again from the speaker icon in the taskbar.

## Install

On the CardputerZero (official image, Debian 13 + APPLaunch), from the Store or with the package:

```sh
sudo apt install ./airkeys-zero_0.1.0_all.deb
```

Then open **AirKeys Zero** from APPLaunch.

> **Note:** to act as a keyboard, `bluetoothd` must run without its `input` plugin. The package
> installs a systemd drop-in for that (`/usr/lib/systemd/system/bluetooth.service.d/airkeys-zero.conf`).
> While AirKeys Zero is installed, *classic* Bluetooth keyboards/gamepads cannot connect **to** the
> CardputerZero (BLE ones still can). Uninstalling removes the drop-in.

## Pair with Windows

1. In AirKeys Zero press **Ctrl+Alt+Esc** → **Pair a new PC** → Enter (the first launch opens this menu).
2. On Windows: **Settings → Bluetooth & devices → Add device → Bluetooth**.
3. Pick **AirKeys Zero**. Done: the screen shows *Connected to &lt;PC&gt;*.

## Controls

| Where | Keys | Action |
| --- | --- | --- |
| Keyboard or mouse mode | **Ctrl+Alt+M** | Switch keyboard ⇄ mouse mode |
| Keyboard or mouse mode | **Ctrl+Alt+Esc** | Menu (pair, reconnect, disconnect, motion, sensitivity, layout, language, forget, exit) |
| Keyboard or mouse mode | **Ctrl+Alt+Q** | Exit AirKeys Zero |
| Mouse mode | Move the device | Air mouse / tilt (if enabled in the menu) |
| Mouse mode | Arrows (Fn+F/Z/X/C) or plain **F Z X C** | Move the pointer (hold Shift for precision) |
| Mouse mode | **Space** / **Enter** | Left button (hold to drag) |
| Mouse mode | **V** / **B** | Right / middle button |
| Mouse mode | **E** / **D** | Scroll up / down |
| Mouse mode | **R** | Recenter / recalibrate the motion sensor |
| Mouse mode | **Esc** | Back to keyboard mode |
| Menu | ↑↓ (Fn+F/X or F/X) · ←→ · Enter · Esc | Navigate, change values, select, back |

## Documentation

- [Troubleshooting](docs/TROUBLESHOOTING.md): pairing, reconnecting, wrong symbols, mouse drift, logs.
- [Contributing](CONTRIBUTING.md): development setup, testing on the device, releasing.
- [Security](SECURITY.md): pairing model, privileges and how to report a vulnerability.
- [Changelog](CHANGELOG.md).

## How it works

```
 CardputerZero                                                   Windows PC
┌───────────────────────────────────────────────┐   Bluetooth   ┌─────────────┐
│ airkeys-zero (APPLaunch app, user)            │   Classic HID │ HID keyboard│
│  keyboard (evdev, grabbed) ─┐                 │  ───────────▶ │ HID mouse   │
│  BMI270 IMU (IIO sysfs) ────┼─▶ HID reports ─┐│               │ media keys  │
│  LCD UI (framebuffer, PIL)  ┘                ││               └─────────────┘
│                                              ▼│
│ airkeysd (systemd service, user airkeys)      │
│  BlueZ D-Bus: SDP record, pairing agent       │
│  L2CAP PSM 17/19 (HID control/interrupt) ─────┘
└───────────────────────────────────────────────┘
```

- `airkeys/app.py`: screen app. Grabs the built-in keyboard, draws on the LCD, reads the IMU and
  sends HID reports to the daemon over `/run/airkeys-zero/hid.sock` (group `input`).
- `airkeys/daemon.py`: registers the HID SDP record and a pairing agent (only while pairing mode is
  on) with BlueZ and owns the HID L2CAP channels.
- `airkeys/keymap.py`: CardputerZero key codes → HID usages, including the Sym layer and the
  Spanish/US layout translation. `airkeys/hidp.py`: report descriptor, SDP record, HIDP protocol.
  `airkeys/motion.py`: air mouse and tilt algorithms.

## Build

```sh
python3 -m unittest discover -s tests     # tests (run anywhere)
bash scripts/build-deb.sh                 # dist/airkeys-zero_<version>_all.deb (needs dpkg-deb)
```

From Windows, `scripts/deploy.ps1` copies the source to the device, builds the package there and
installs it. GitHub Actions builds the `.deb` on every push.

## Licence

MIT. See [LICENSE](LICENSE).

