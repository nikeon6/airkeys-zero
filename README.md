<p align="center"><img src="assets/icon-256.png" width="128" alt="AirKeys Zero icon"></p>

<h1 align="center">AirKeys Zero</h1>

<p align="center">Turn the <a href="https://docs.m5stack.com/en/CardputerZero">M5Stack CardputerZero</a> into a
wireless <b>Bluetooth keyboard, media remote and air mouse</b> for Windows and Linux PCs (macOS not yet).</p>

<p align="center"><a href="README.es.md">Leer en español</a></p>

<p align="center">
  <img src="screenshot/en/keyboard.png" width="320" alt="Keyboard mode">
  <img src="screenshot/en/mouse.png" width="320" alt="Mouse mode">
</p>

---

## Features

- **Bluetooth Classic HID** keyboard + mouse + media keys. Windows and Linux PCs pair with it like
  any Bluetooth keyboard: no driver or PC software needed.
- **Every key on the CardputerZero**: letters, digits, the Sym layer symbols, Fn layer
  (F1-F12, arrows, Home/End, PgUp/PgDn, Insert/Delete, Print Screen) and media keys
  (play/pause, previous/next, volume, mute, brightness).
- **PC keyboard layout aware**: Sym-layer symbols are typed correctly whether the PC uses the
  **Spanish** or **US** layout (selectable in the menu), on Windows or on Linux. When you pair a PC
  you say which system it runs, and AirKeys remembers it for each PC (menu: **PC system**).
- **Mouse mode** with three ways to point:
  - **Air mouse** with the BMI270 gyroscope: turn the device left/right and tilt it up/down.
  - **Tilt joystick** with the accelerometer, or plain **arrow keys** (with acceleration).
- Reconnects to the last PC when you press a key, like a real Bluetooth keyboard.
- If the CardputerZero's Bluetooth chip stops answering, AirKeys notices within seconds while you
  type (within about a minute on an idle connection), also while a PC is connected, and restarts it
  by itself, at most twice an hour, or offers to ([Troubleshooting](docs/TROUBLESHOOTING.md#airkeys-stops-typing-or-cant-connect-bluetooth-chip-not-responding)).
- **WiFi/Bluetooth coexistence, on by default**: the CardputerZero's WiFi and Bluetooth share one
  radio, and AirKeys has them take turns on it, so Bluetooth is much steadier while the WiFi is on
  ([details](#wifibluetooth-coexistence)). You can turn it off in the menu.
- Shows the connection state, Caps Lock state from the PC and the battery level.
- **English and Spanish** user interface (follows the system language; change it in the menu).
- Saves battery: the screen turns off after the launcher's idle time (30 s by default) and any key
  wakes it; keys and the mouse keep working while it is dark.
- Tells you when the Store has a new version and installs it for you, if you want
  (see [Updates and privacy](#updates-and-privacy)).

> **Bonus:** once your PC is paired, it may also offer the CardputerZero as a Bluetooth
> **speaker**. That is the CardputerZero's own Bluetooth audio (A2DP), not AirKeys. If the PC switches
> its sound output to it, pick your usual output again (Windows: the speaker icon in the taskbar;
> Linux: the sound settings). That sound shares the CardputerZero's radio chip with AirKeys and the
> WiFi. With [WiFi/Bluetooth coexistence](#wifibluetooth-coexistence) off, the PC's sound playing
> through the CardputerZero froze the Bluetooth chip within minutes in our tests; with it on (the
> default) it did not.

## Install

On the CardputerZero (official image, Debian 13 + APPLaunch), from the Store or with the package:

```sh
sudo apt install ./airkeys-zero_0.2.2_all.deb
```

Then open **AirKeys Zero** from APPLaunch.

Installing or updating also turns on [WiFi/Bluetooth coexistence](#wifibluetooth-coexistence) in the
CardputerZero's radio chip; AirKeys tells you once, on a screen, the first time you open it with
coexistence in effect.

Coming from 0.1.1? Update it in the Store app (**Installed → AirKeys Zero**, Enter, then **7**):
0.1.1 cannot update itself. Later versions can also be installed from AirKeys' own menu.

### One-time Bluetooth setup

To work as your PC's keyboard, AirKeys needs the classic Bluetooth keyboard (HID) channels, but
`bluetoothd`'s own `input` plugin (the part that lets keyboards and mice connect **to** the
CardputerZero) keeps them. The package does not change your Bluetooth by itself: the first time you
open AirKeys, its **Bluetooth setup** screen explains this, and if you press Enter AirKeys applies
the change through sudo. It is needed only once.

- Password: on a stock CardputerZero the image's setup wizard lets your user run sudo without a
  password, so AirKeys asks for nothing. If your user needs a password for sudo, AirKeys asks for
  your CardputerZero user's password.
- What changes: `bluetoothd` runs with `--noplugin=input` (a systemd drop-in,
  `/etc/systemd/system/bluetooth.service.d/airkeys-zero.conf`). While it is on, *classic* Bluetooth
  keyboards, mice and gamepads cannot connect to the CardputerZero; BLE ones still can, and
  Bluetooth audio is not affected.
- Until the setup is done, the AirKeys service waits for it, and the app shows *Bluetooth setup
  needed*.
- Undo it from AirKeys' menu (**Bluetooth setup**), with `sudo airkeys-zero-bluetooth disable`, or
  by uninstalling AirKeys Zero.
- To apply it by hand (e.g. over SSH): `sudo airkeys-zero-bluetooth enable`.

## Pair with a PC

1. Open AirKeys Zero and accept the one-time Bluetooth setup. Then press **Ctrl+Alt+Esc** →
   **Pair a new PC** → Enter (the first time, this menu opens by itself).
2. Choose the system the new PC runs, **Windows** or **Linux** (↑↓, then Enter). AirKeys shows that
   system's steps and stays visible for 3 minutes. If you choose wrong, fix it later in the menu
   (**PC system**).
3. On the PC, add a Bluetooth device as shown below and pick **AirKeys Zero**. Done: the screen
   shows *Connected to &lt;PC&gt;* and, in keyboard mode, the PC's system.

### Windows

**Settings → Bluetooth & devices → Add device → Bluetooth**, then **AirKeys Zero**.

### Linux

- **GNOME** (Ubuntu, Fedora, Debian…): **Settings → Bluetooth**. AirKeys Zero appears in the list
  while that page is open; click it.
- **KDE Plasma**: **System Settings → Bluetooth → Pair Device…** (Plasma 5: **Add New Device**),
  then **AirKeys Zero**.
- Desktops that use **Blueman** (Xfce, MATE…): **Bluetooth Manager → Search**, then right-click
  **AirKeys Zero** → **Pair**, and **Trust** it.
- In a terminal, with `bluetoothctl`. Start it and type:

  ```
  power on
  agent on
  default-agent
  scan on
  ```

  Wait until `AirKeys Zero` appears with its address (shown here as `XX:XX:XX:XX:XX:XX`), then:

  ```
  scan off
  pair XX:XX:XX:XX:XX:XX
  trust XX:XX:XX:XX:XX:XX
  connect XX:XX:XX:XX:XX:XX
  ```

  Answer `yes` if it asks you to confirm. `trust` lets AirKeys reconnect by itself later (GNOME
  and KDE trust it for you).

Then check that **PC keyboard layout** in AirKeys' menu matches the PC: see
[Keyboard layouts](#keyboard-layouts).

### Dual boot (Windows and Linux on one PC)

Both systems use the PC's Bluetooth address, but each keeps its own pairing, so AirKeys can be
paired with only one of them at a time. To switch: while the current system is connected, choose
**Forget this PC** in AirKeys' menu (that system drops its pairing too), start the other system and
pair again with **Pair a new PC**, choosing its system. Do this each time you switch.

## Keyboard layouts

Set **PC keyboard layout** in AirKeys' menu to the layout the PC types with: **Spanish (Spain)** or
**English (US)**. It is one setting for all your PCs. Letters and digits work with any layout; only
the Sym-layer symbols depend on it.

On Linux:

- **Spanish (Spain)** in AirKeys is the Linux layout *Spanish* or *Spanish (Windows)*. With
  *Spanish (dead tilde)* or *Spanish (no dead keys)*, `~` comes out with an extra space after it,
  and with *Spanish (no dead keys)* so do `^` and `` ` ``.
- **English (US)** is *English (US)*. *English (US, intl., with dead keys)* is not supported, as
  on Windows.
- AltGr must stay on the right Alt key, as it is by default: with an option such as *Right Alt
  never chooses 3rd level*, the symbols that need AltGr come out wrong.

### € and other AltGr symbols

The CardputerZero has no AltGr key. With the Spanish layout, **Ctrl+Alt** works as AltGr: Windows
does this itself, and on Linux AirKeys does it for these keys.

| Keys | Types |
| --- | --- |
| Ctrl+Alt+E or Ctrl+Alt+5 | `€` |
| Ctrl+Alt+6 | `¬` |
| Ctrl+Alt+1 | `\|` |
| Ctrl+Alt+2 | `@` |
| Ctrl+Alt+3 | `#` |
| Ctrl+Alt+4 | `~` (a dead key: press Space after it) |

`€` and `¬` are not on the Sym layer; the others are. Other Ctrl+Alt shortcuts (Ctrl+Alt+T,
Ctrl+Alt+Del, Ctrl+Alt+arrows…) reach the PC unchanged.

## Controls

| Where | Keys | Action |
| --- | --- | --- |
| Keyboard or mouse mode | **Ctrl+Alt+M** | Switch keyboard ⇄ mouse mode |
| Keyboard or mouse mode | **Ctrl+Alt+Esc** | [Menu](#menu) |
| Keyboard or mouse mode | **Ctrl+Alt+Q** | Exit AirKeys Zero |
| Mouse mode | Move the device | Air mouse / tilt (if enabled in the menu) |
| Mouse mode | Arrows (Fn+F/Z/X/C) or plain **F Z X C** | Move the pointer (hold Shift for precision) |
| Mouse mode | **Space** / **Enter** | Left button (hold to drag) |
| Mouse mode | **V** / **B** | Right / middle button |
| Mouse mode | **E** / **D** | Scroll up / down |
| Mouse mode | **R** | Recenter / recalibrate the motion sensor |
| Mouse mode | **Esc** | Back to keyboard mode |
| Menu | ↑↓ (Fn+F/X or F/X) · ←→ · Enter · Esc | Navigate, change values, select, back |
| Menu | Hold **Esc** for 3 s | Exit AirKeys Zero |

### Menu

| Item | What it does |
| --- | --- |
| **Update to X** | Only while a newer AirKeys is on offer: installs it ([Updates and privacy](#updates-and-privacy)) |
| **Restart Bluetooth chip** | Only while the Bluetooth chip is not responding and AirKeys could not restart it by itself |
| **Pair a new PC** | Choose Windows or Linux, then pair a PC |
| **Reconnect** | Connect to the last PC again |
| **Motion mouse** | How mouse mode points: Air (gyroscope), Tilt, or Off (keys only) |
| **Sensitivity** | Pointer speed, 1-10 |
| **Invert axes** | No, X, Y or X+Y |
| **PC keyboard layout** | Spanish (Spain) or English (US): the layout your PCs type with (one setting for all) |
| **PC system** | Windows or Linux, for the connected PC (or else the last one); each PC keeps its own |
| **Language** | English or Spanish |
| **Disconnect** | Lets another remembered PC connect |
| **Forget this PC** | Removes the connected (or else the last) PC; a connected PC drops its pairing too |
| **Check for updates** | Enter checks now; ←→ sets the automatic check to *Auto* or *Off* |
| **WiFi/BT coexistence** | Only on a CardputerZero's built-in WiFi chip: *On* (the default), *Off* or *Pending* (not in effect yet). Enter turns it off (it asks first) or on again ([WiFi/Bluetooth coexistence](#wifibluetooth-coexistence)) |
| **Bluetooth setup** | Apply or undo the one-time Bluetooth setup |
| **Exit AirKeys** | Close AirKeys Zero (holding Esc for 3 s anywhere in the menu does the same) |

## WiFi/Bluetooth coexistence

The CardputerZero's WiFi and Bluetooth are one chip (a CYW43439), with one radio and one antenna.
*Coexistence* is the chip's own setting that makes the two take turns on that radio. Raspberry Pi's
chip settings file (NVRAM) for the Compute Module 0 with this chip, which the CardputerZero uses,
has it off (`btc_mode=0`), unlike its files for Raspberry Pi's other boards with 4343x/43455 chips,
which turn it on. With it off, Bluetooth frames get corrupted on the air while the WiFi is busy: the
air mouse stutters, sound sent to the CardputerZero crackles, and the Bluetooth chip can freeze.

What we measured on a CardputerZero (December 2026), with the PC sending its sound to the
CardputerZero and the built-in WiFi connected on 2.4 GHz:

- **Corrupted Bluetooth frames**: 17 and 117 in two 5-minute runs, and 1634 in a 60-minute run,
  with coexistence off; 0 in each of the same runs with it on.
- **Freezes**: with it off, switching the PC's sound output to the CardputerZero froze the Bluetooth
  chip within 4 minutes. With it on, the chip did not freeze in our tests, and the PC's sound
  played through the CardputerZero while the keyboard and the air mouse kept working.
- **WiFi**: it kept working normally in those runs, with the same packet loss and no WiFi
  disconnections.

So AirKeys turns it on by itself, and says so once, on a screen the first time you open it with
coexistence in effect. A small background service, `airkeys-zero-coex`, keeps it on, also while the
app is closed: it checks when it starts, about 2 seconds after the WiFi connects or drops, and every
30 seconds to 2 minutes, and sets again only what differs. It is not root: it runs as the same
`airkeys-zero` user as the Bluetooth service, with a single capability (`CAP_NET_ADMIN`), and its
code only reads and sets three of the chip's values: `btc_mode` = 1, `btc_params` 1 = 30000 and
`btc_params` 8 = 20000 (the values Raspberry Pi uses on its other boards). The WiFi stays connected
while they change, and nothing is written that lasts: the chip forgets them when the CardputerZero
restarts, and the service sets them again. How it is locked down:
[SECURITY.md](SECURITY.md#wifibluetooth-coexistence).

- **Only the built-in WiFi.** The service acts only on the CardputerZero's own WiFi chip (a
  CYW43439 on the `brcmfmac` driver, on SDIO). On other hardware it does nothing and the menu row
  is hidden. A USB WiFi adapter is never touched.
- **While the WiFi is off or not connected** the menu says *On* with *Applies when the built-in
  WiFi connects.*: the chip keeps two of the values only when they are set while the WiFi is
  connected, so the service sets them as soon as it connects. (If the WiFi is connected and the
  chip still does not take them, the row says *Pending* with *Not in effect yet: it keeps trying.*)
- **If the chip already has coexistence on** (set by hand, or a future chip settings file), AirKeys
  leaves it alone, and the menu says *The WiFi chip already has it on.*
- **Turn it off** in the menu: **WiFi/BT coexistence** → Enter → *Turn coexistence off?* → Enter.
  Like the Bluetooth setup, it runs through sudo (no password on a stock CardputerZero). The chip
  gets its own values back at once and the service no longer starts. Enter on the row (now *Off*)
  turns it on again. If the chip cannot take its own values back at that moment, AirKeys says *Off;
  fully once the Cardputer restarts*: the service is off from then on, and the chip's own values
  come back when the CardputerZero restarts.
- In a terminal: `sudo airkeys-zero-bluetooth coex-off` and `sudo airkeys-zero-bluetooth coex-on`.
  `airkeys-zero-bluetooth coex-status` (no sudo) shows what the service last reported, for example
  `WiFi/BT coexistence: on since 21:04 (1/30000/20000)`.
- Uninstalling AirKeys, or going back to a version before 0.2.1, also gives the chip its own values
  back, and forgets that you turned it off: reinstalling (or updating again later) turns it on
  again, and AirKeys then tells you once more.

AirKeys still watches the Bluetooth chip and restarts it by itself if it freezes
([Troubleshooting](docs/TROUBLESHOOTING.md#airkeys-stops-typing-or-cant-connect-bluetooth-chip-not-responding)):
with coexistence on, the chip did not freeze in our tests, but that safety net stays.

## Updates and privacy

AirKeys can tell you when the CardputerZero Store has a newer version, and install it for you.

- **Automatic check** (**Check for updates**: *Auto*, the default): while AirKeys is open, at most
  once a day, it looks at the Store's public app list. If there is a newer AirKeys, the header shows
  a green **↑ X** badge, a notice appears once and **Update to X** appears at the top of the menu.
  Nothing is checked while AirKeys is closed.
- **Check now**: Enter on **Check for updates** (also works when the automatic check is *Off*).
- **Update**: Enter on **Update to X**, then Enter again. AirKeys checks the Store again, downloads
  the package, checks it and installs it, then restarts by itself and says *Updated to X*. If sudo
  needs your password, AirKeys asks for your CardputerZero user's password, as for the Bluetooth
  setup (on a stock CardputerZero it does not need one). One bar shows how far the whole update
  is, with its percentage, and what it is doing above it. Meanwhile you can't type on the PC; keep
  the CardputerZero switched on. Below 15 % battery (and not charging) it asks you to charge it
  first.
- **Turn it off**: select **Check for updates** and press ← or → until it says *Off*. AirKeys then
  never connects to the internet by itself.
- You can always update from the Store app instead: **Installed → AirKeys Zero**, Enter, then **7**.
  If the Store has a newer AirKeys that AirKeys cannot install by itself, the menu shows
  **AirKeys X is in the Store** instead of **Update to X**: update it there.

**Privacy.** Internet is only used to check the CardputerZero Store for a newer AirKeys: it
downloads the Store's public app list (about 0.3 MB) over HTTPS from the Store's servers (or its
China mirror), at most once a day while AirKeys is open (a check that fails is tried again an hour
later), or when you check by hand. When you choose to update, it reads the app list again, downloads
the new AirKeys package from the Store's official release files (on GitHub, or its China mirror) and
checks it before installing. Nothing you type, no account or device ID, and nothing about your PC is
sent. You can turn the check off in the menu, and the code is open.

In detail: the app list comes from `https://cardputer.cc/generated/registry.json`, or from the
Store's China mirror (tried first when the CardputerZero's time zone is in China, otherwise only if
the first one fails); the package comes from the Store's release files on GitHub or from the same
mirror. Each request is an ordinary HTTPS download that identifies itself only as
`AirKeys-Zero/<version>`; like any download, those servers see your IP address. The Bluetooth
service (`airkeysd`) has no network access at all. How the package is checked before it is
installed, and why you should not add a sudoers rule that lets `airkeys-zero-update` run without a
password: [SECURITY.md](SECURITY.md#in-app-updates).

## Uninstall

- From the Store app: **Installed → AirKeys Zero**, Enter, then **8** (remove).
- Or in a terminal: `sudo apt remove airkeys-zero`.

If the one-time Bluetooth setup was applied, removing AirKeys undoes it (classic Bluetooth keyboards
and mice can connect to the CardputerZero again) and restarts Bluetooth once, so other Bluetooth
devices drop for a moment. These stay behind, even after `sudo apt purge airkeys-zero`:
`/var/lib/airkeys-zero` (the PCs paired through AirKeys and their system), `~/.config/airkeys-zero`
(your settings and the update check's notes) and the `airkeys-zero` system user (Debian keeps the
system users of removed packages). To delete the first two: `sudo rm -r /var/lib/airkeys-zero` and
`rm -r ~/.config/airkeys-zero`. Remove **AirKeys Zero** from your PCs' Bluetooth settings too.

Removing AirKeys also stops its coexistence service, gives the radio chip its own WiFi/Bluetooth
coexistence values back (if the chip cannot take them at that moment, they come back when the
CardputerZero restarts) and deletes the service's files, including the *off* marker
`/etc/airkeys-zero/coex-off` if you had turned coexistence off.

## Documentation

- [Troubleshooting](docs/TROUBLESHOOTING.md): pairing (Windows and Linux), reconnecting, wrong
  symbols, the Bluetooth chip, WiFi/Bluetooth coexistence, updates, mouse drift, logs.
- [Contributing](CONTRIBUTING.md): development setup, testing on the device, releasing.
- [Security](SECURITY.md): pairing model, privileges, updates and how to report a vulnerability.
- [Changelog](CHANGELOG.md).

## How it works

```
 CardputerZero                                                 Windows/Linux PC
┌───────────────────────────────────────────────┐   Bluetooth   ┌─────────────┐
│ airkeys-zero (APPLaunch app, user)            │   Classic HID │ HID keyboard│
│  keyboard (evdev, grabbed) ─┐                 │  ───────────▶ │ HID mouse   │
│  BMI270 IMU (IIO sysfs) ────┼─▶ HID reports ─┐│               │ media keys  │
│  LCD UI (framebuffer, PIL)  ┘                ││               └─────────────┘
│                                              ▼│
│ airkeysd (systemd service, user airkeys-zero) │
│  BlueZ D-Bus: SDP record, pairing agent       │
│  L2CAP PSM 17/19 (HID control/interrupt) ─────┘
└───────────────────────────────────────────────┘
```

- `airkeys/app.py`: screen app. Grabs the built-in keyboard, draws on the LCD, reads the IMU and
  sends HID reports to the daemon over `/run/airkeys-zero/hid.sock` (group `input`).
- `airkeys/daemon.py`: registers the HID SDP record and a pairing agent (only while pairing mode is
  on) with BlueZ and owns the HID L2CAP channels. It remembers the paired PCs and each one's system.
- `airkeys/keymap.py`: CardputerZero key codes → HID usages, including the Sym layer, the
  Spanish/US layout translation and the few things Linux types differently. `airkeys/hidp.py`:
  report descriptor, SDP record, HIDP protocol. `airkeys/motion.py`: air mouse and tilt algorithms.
- `airkeys/btsetup.py` + `airkeys-zero-bluetooth`: the one-time Bluetooth setup. The app reads
  `bluetoothd`'s command line to see whether it is needed and, only when the user asks, runs the
  helper through sudo to apply or undo it.
- `airkeys/btcoex.py` + `airkeys-zero-coex.service`: WiFi/Bluetooth coexistence. The service (not
  root, `CAP_NET_ADMIN` only, no IP network) reads and sets the chip's three coexistence values
  through the WiFi driver's vendor command over netlink (what `iw dev wlan0 vendor` sends) and
  reports in `/run/airkeys-zero-coex/status.json`. The app and `airkeysd` only read that report;
  `airkeys-zero-bluetooth coex-off` / `coex-on` turn it off and on as root.
- `airkeys/store.py` + `airkeys/updater.py`: the update check. The screen app (never the daemon)
  reads the Store's public app list over HTTPS. `airkeys/update_root.py` +
  `airkeys-zero-update`: the root helper the app runs through sudo to update; it fetches, checks
  and installs the package itself.

## Build

```sh
python3 -m unittest discover -s tests     # tests (run anywhere)
bash scripts/build-deb.sh                 # dist/airkeys-zero_<version>_all.deb (needs dpkg-deb)
```

From Windows, `scripts/deploy.ps1` copies the source to the device, builds the package there and
installs it. GitHub Actions builds the `.deb` on every push.

## Licence

MIT. See [LICENSE](LICENSE).
