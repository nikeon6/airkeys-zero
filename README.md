<p align="center"><img src="assets/icon-256.png" width="128" alt="AirKeys Zero icon"></p>

<h1 align="center">AirKeys Zero</h1>

<p align="center">Turn the <a href="https://docs.m5stack.com/en/CardputerZero">M5Stack CardputerZero</a> into a
wireless <b>Bluetooth keyboard, media remote and air mouse</b> for Windows, Linux and Android (macOS not yet),
with <b>offline voice dictation</b>.</p>

<p align="center"><a href="README.es.md">Leer en español</a></p>

<p align="center">
  <img src="screenshot/en/keyboard.png" width="320" alt="Keyboard mode">
  <img src="screenshot/en/mouse.png" width="320" alt="Mouse mode">
  <img src="screenshot/en/voice.png" width="320" alt="Voice dictation">
</p>

---

## Features

- **Bluetooth Classic HID** keyboard + mouse + media keys. Windows and Linux PCs and Android phones
  pair with it like any Bluetooth keyboard: no driver or software to install on them.
- **Nothing to set up**: install it, open it and pair, on the official image and on
  [Gh0st OS](#gh0st-os).
- **Every key on the CardputerZero**: letters, digits, the Sym layer symbols, Fn layer
  (F1-F12, arrows, Home/End, PgUp/PgDn, Insert/Delete, Print Screen) and media keys
  (play/pause, previous/next, volume, mute, brightness).
- **PC keyboard layout aware**: Sym-layer symbols are typed correctly whether the PC uses the
  **Spanish** or **US** layout (selectable in Menu > PC keyboard), on Windows, Linux or Android. When
  you pair a device you say which system it runs, and AirKeys remembers it for each one (Menu >
  General > **PC system**).
- **Mouse mode** with three ways to point:
  - **Air mouse** with the BMI270 gyroscope: turn the device left/right and tilt it up/down.
  - **Tilt joystick** with the accelerometer, or plain **arrow keys** (with acceleration).
- **Voice dictation, offline** (optional, off until you turn it on): press **Ctrl+Alt+V**, speak in
  Spanish or English, and AirKeys types it on the PC, with spoken punctuation. The speech is
  recognized on the CardputerZero itself, by the speech engine you choose (*Accurate* or *Light*);
  your voice never leaves it ([details](#voice-dictation)).
- Reconnects to the last PC when you press a key, like a real Bluetooth keyboard (if you
  disconnected it yourself, only when you press Enter).
- Remembers several devices: Menu > Devices shows which one is connected, and Enter on another one
  switches to it ([details](#switch-between-devices)).
- If the CardputerZero's Bluetooth chip stops answering, AirKeys notices within seconds while you
  type (within about a minute on an idle connection), also while a PC is connected, and restarts it
  by itself, at most twice an hour, or offers to ([Troubleshooting](docs/TROUBLESHOOTING.md#airkeys-stops-typing-or-cant-connect-bluetooth-chip-not-responding)).
- **WiFi/Bluetooth coexistence, on by default**: the CardputerZero's WiFi and Bluetooth share one
  radio, and AirKeys has them take turns on it, so Bluetooth is much steadier while the WiFi is on
  ([details](#wifibluetooth-coexistence)). You can turn it off in Menu > Devices.
- Shows the connection state, Caps Lock state from the PC and the battery level.
- **English and Spanish** user interface (follows the system language; change it in Menu >
  General).
- Saves battery: the screen turns off after the launcher's idle time (30 s by default) and any key
  wakes it; keys and the mouse keep working while it is dark.
- Tells you when the Store has a new version and installs it for you, if you want
  (see [Updates and privacy](#updates-and-privacy)).

> **Bonus:** once your PC or phone is paired, it can also play its sound on the CardputerZero, as on
> a Bluetooth **speaker**. That is the CardputerZero's own Bluetooth audio (A2DP), not AirKeys. If
> its sound goes there and you do not want it, pick your usual output again (Windows: the speaker
> icon in the taskbar; Linux: the sound settings; [Android](#android): the device's settings). That sound shares the CardputerZero's radio chip with AirKeys and the
> WiFi. With [WiFi/Bluetooth coexistence](#wifibluetooth-coexistence) off, the PC's sound playing
> through the CardputerZero froze the Bluetooth chip within minutes in our tests; with it on (the
> default) it did not.

## Install

On the CardputerZero (official image, Debian 13 + APPLaunch, or [Gh0st OS](#gh0st-os)), from the Store
or with the package:

```sh
sudo apt install ./airkeys-zero_0.3.1_arm64.deb
```

Then open **AirKeys Zero** and [pair](#pair-with-a-pc-or-phone). There is nothing to set up first.

Since 0.3.0 the package is built for the CardputerZero's processor (`arm64`, before it was `all`),
because it contains the native speech recognition libraries: it is about 11 MB to download and
38 MB installed. The speech models are not in it: each one is downloaded only when you ask for it.
Updating from 0.2.x in AirKeys' own menu works as before.

Installing or updating also turns on [WiFi/Bluetooth coexistence](#wifibluetooth-coexistence) in the
CardputerZero's radio chip; AirKeys tells you once, on a screen, the first time you open it with
coexistence in effect.

Coming from 0.1.1? Update it in the Store app (**Installed → AirKeys Zero**, Enter, then **7**):
0.1.1 cannot update itself. Later versions can also be installed from AirKeys' own menu.

### Bluetooth: nothing to set up

Your PC opens the classic Bluetooth keyboard (HID) channels, and `bluetoothd`'s own `input` plugin
(the part that lets keyboards and mice connect **to** the CardputerZero) listens on them too. A PC
gets to whoever opened them first, so AirKeys' service starts just before `bluetoothd`. Installing
AirKeys restarts Bluetooth once for that (its connections drop for a moment).

*Classic* Bluetooth keyboards, mice and gamepads of the CardputerZero itself then come to AirKeys
too when they reconnect. AirKeys asks `bluetoothd` to connect them instead, which works with the
ones that can be called. One that only connects by itself may no longer connect; if yours does not
come back, see [Troubleshooting](docs/TROUBLESHOOTING.md#my-bluetooth-keyboardgamepad-no-longer-connects-to-the-cardputerzero).
BLE ones and Bluetooth audio are not affected.

If you did the **Bluetooth setup** that earlier versions needed, nothing changes for you. You may undo
it: AirKeys works without it.

In two cases the app still says *Bluetooth setup needed* and offers that setup: such a keyboard,
mouse or gamepad is paired with the CardputerZero, and no PC with AirKeys yet (so you decide); or
AirKeys' service could not start before `bluetoothd` (normally restarting the CardputerZero is
enough then). If you press Enter, AirKeys applies it through sudo, once (on Gh0st OS it shows the
command to type instead):

- Password: on a stock CardputerZero the image's setup wizard lets your user run sudo without a
  password, so AirKeys asks for nothing. If your user needs a password for sudo, AirKeys asks for
  your CardputerZero user's password.
- What changes: `bluetoothd` runs with `--noplugin=input` (a systemd drop-in,
  `/etc/systemd/system/bluetooth.service.d/airkeys-zero.conf`). While it is on, *classic* Bluetooth
  keyboards, mice and gamepads cannot connect to the CardputerZero; BLE ones still can, and
  Bluetooth audio is not affected.
- Undo it from AirKeys' menu (Menu > Devices > **Bluetooth setup**), with
  `sudo airkeys-zero-bluetooth disable`, or by uninstalling AirKeys Zero.
- To apply it by hand (e.g. over SSH): `sudo airkeys-zero-bluetooth enable`. It also enables and
  starts AirKeys' own service if it is not running.

### Gh0st OS

AirKeys works on Gh0st OS (tried with 0.6.0) as on the official image, voice dictation too, with
nothing to type in a terminal. If Bluetooth is off, turn it on first in the system's **Settings** app.
What is different there:

- **Updates**: apps never get administrator rights on Gh0st OS, so AirKeys cannot install its own
  updates. Update it from the Store app: the menu says **AirKeys X is in the Store**.
- Turning [WiFi/Bluetooth coexistence](#wifibluetooth-coexistence) off or on shows the command to type
  in the Terminal app. If the Bluetooth chip stops answering, AirKeys asks you to restart the
  CardputerZero.
- Dictation pauses neither a desktop nor other apps, so the Voice dictation menu does not have those
  two rows.
- **Screen**: while AirKeys is in front, Gh0st OS does not darken or lock the device by itself.
  AirKeys turns its own screen off and keeps working, as on the official image.

## Pair with a PC or phone

1. Open AirKeys Zero. Press **Ctrl+Alt+Esc** →
   **Pair a new PC** → Enter (the first time, this menu opens by itself).
2. Choose the system the new PC or phone runs, **Windows**, **Linux** or **Android** (↑↓, then
   Enter). The first time, AirKeys also asks which keyboard it has (see
   [Keyboard layouts](#keyboard-layouts)). Then it shows that system's steps and stays visible for 3
   minutes. If you choose wrong, fix it later in Menu > General > **PC system** and Menu >
   **PC keyboard**.
3. On the PC or phone, add a Bluetooth device as shown below and pick **AirKeys Zero**. If it is
   already in its list from before, remove it there first.
4. The screen follows the PC by itself: *Paired with &lt;PC&gt;* and *Opening the keyboard…*, and
   then the main screen, with *Connected to &lt;PC&gt;* and, in keyboard mode, the PC's system. If
   something is in the way, the screen says what: the PC
   [has an old pairing of AirKeys Zero](docs/TROUBLESHOOTING.md#the-pc-has-an-old-pairing-of-airkeys-zero),
   it paired but
   [its keyboard did not open](docs/TROUBLESHOOTING.md#it-paired-but-its-keyboard-did-not-open), or
   the CardputerZero's
   [Bluetooth is off](docs/TROUBLESHOOTING.md#airkeys-says-bluetooth-is-off-turn-it-on-in-settings).
5. Check that **PC keyboard layout** in AirKeys (Menu > PC keyboard) matches the PC or phone: see
   [Keyboard layouts](#keyboard-layouts).

The new device is the one AirKeys uses from then on. The others stay in
[Menu > Devices](#switch-between-devices).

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

### Android

**Settings → Connected devices → Pair new device**, then **AirKeys Zero** → **Pair**. Names change a
little between brands. Typing, the pointer, the media keys and dictation work.

- **Layout**: use the same one on both sides, or the symbols come out wrong. With AirKeys connected,
  look in the phone's settings for **Physical keyboard** (usually under **System → Keyboard**, or
  **System → Languages & input**), choose *Spanish* or *English (US)* there, and the same in AirKeys
  (Menu > PC keyboard).
- With *Spanish*, `~`, `^` and the backtick come out as the similar `˜`, `ˆ` and `ˋ`: no key of
  Android's Spanish layout types the plain ones. If you need them (passwords, code), use
  *English (US)* on both sides.
- **Sound**: the phone can play its sound on the CardputerZero. If you do not want that, open AirKeys
  Zero's settings in the phone's Bluetooth list and turn off **Media audio** (and **Phone calls**, if
  it is there).

iPhone and iPad have not been tested.

### Switch between devices

<img src="screenshot/en/devices.png" width="320" alt="The Devices page">

AirKeys remembers every device you pair and types on one at a time. **Ctrl+Alt+Esc** → **Devices**
→ Enter lists them, with *Connected* next to the one connected:

- **Enter** on another one switches to it: AirKeys lets go of the current one and the main screen
  says *Connecting to …*. If it does not work, a message says why ([what they
  mean](docs/TROUBLESHOOTING.md#switching-to-another-device)).
- **Enter** on the one connected disconnects it. Then no key calls it again by accident: the main
  screen says *Disconnected*, **Enter** connects it and **Esc** opens the menu.
- **→** (the arrow at the end of the row) opens a device's own page: connect or disconnect it, or
  **Forget this device**.

### Dual boot (Windows and Linux on one PC)

Both systems use the PC's Bluetooth address, but each keeps its own pairing, so AirKeys can be
paired with only one of them at a time. To switch: while the current system is connected, open
Menu > Devices in AirKeys, press → on that PC and choose **Forget this device** (that system drops
its pairing too), start the other system and pair again with **Pair a new PC**, choosing its system.
Do this each time you switch.

## Keyboard layouts

In AirKeys, set Menu > PC keyboard > **PC keyboard layout** to the layout the PC types with:
**Spanish (Spain)** or **English (US)**. It is one setting for all your PCs and phones. Letters and digits work
with any layout; only the Sym-layer symbols depend on it. Until you change a setting it follows the
CardputerZero's own language, and AirKeys asks for it once, the first time you pair a PC: on a
system with no language set it would always be English (US). For a phone, see also
[Android](#android).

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
does this itself, and on Linux and Android AirKeys does it for these keys.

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
| Keyboard or mouse mode | **Ctrl+Alt+V** | Only with [voice dictation](#voice-dictation) on: press to start dictating, and again to finish |
| Mouse mode | Move the device | Air mouse / tilt (if enabled in Menu > Mouse) |
| Mouse mode | Arrows (Fn+F/Z/X/C) or plain **F Z X C** | Move the pointer (hold Shift for precision) |
| Mouse mode | **Space** / **Enter** | Left button (hold to drag) |
| Mouse mode | **V** / **B** | Right / middle button |
| Mouse mode | **E** / **D** | Scroll up / down |
| Mouse mode | **R** | Recenter / recalibrate the motion sensor |
| Mouse mode | **Esc** | Back to keyboard mode |
| Menu | ↑↓ (Fn+F/X or F/X) · Enter · ←→ · Esc | Select · do what the row says, or open a group (›; → too) · change a value (‹ ›) · back |
| Menu | Hold **Esc** for 3 s, or **Ctrl+Alt+Q** | Exit AirKeys Zero (on the main menu and its pages, the Voice dictation page too) |

### Menu

**Ctrl+Alt+Esc** opens it on **Pair a new PC**, so Ctrl+Alt+Esc, Enter always pairs. The settings
are in groups, one page each, and every row follows one rule:

- **›** at the end: → opens its page. On the main menu Enter opens it too; on a device (Menu >
  Devices) Enter connects or disconnects it. A page's header says where you are, for example
  *Menu › Mouse*.
- **‹ value ›**: ← and → change it (Enter too).
- No mark: Enter does what the row, or the bottom line, says.

**Esc** goes back: from a page to the main menu, on that page's row (from a device's page, where ←
does the same, to the list of devices); from the main menu it closes the menu. Each page always
opens on the same row (its first; **Dictation** on the Voice dictation page), so the keys to reach a
row are always the same: for example **Ctrl+Alt+Esc, ↓, Enter, Enter** disconnects the PC (or, with
none connected, calls the last one). Holding **Esc** for 3 s, or **Ctrl+Alt+Q**, exits AirKeys from
the main menu or any of its pages, the Voice dictation page too (not from a screen a row opens, such
as pairing: there Esc goes back). When a list has more rows than fit, a thin bar at the right edge
says so.

| Main menu | What it does |
| --- | --- |
| **Update to X** | Only while a newer AirKeys is on offer: installs it ([Updates and privacy](#updates-and-privacy)). Not on Gh0st OS |
| **AirKeys X is in the Store** | Only while a newer AirKeys is in the Store that only the Store app may install: update it there |
| **Restart Bluetooth chip** | Only while the Bluetooth chip is not responding and AirKeys could not restart it by itself |
| **Pair a new PC** | Choose Windows, Linux or Android (and, the first time, its keyboard), then pair a PC or phone |
| **Devices ›** | Opens the Devices page. The bottom line says which device is connected (in green) or being called (in yellow), and, first of all, if something keeps Bluetooth from working |
| **Mouse ›** | Opens the Mouse page: how mouse mode points |
| **PC keyboard ›** | Opens the PC keyboard page: the layout your PCs type with |
| **Voice dictation ›** | Opens its own page ([The Voice dictation menu](#the-voice-dictation-menu)), or the model download if the chosen speech engine has no model for that language yet ([Voice dictation](#voice-dictation)) |
| **General ›** | Opens the General page: language, PC system, updates and the installed version |
| **Exit AirKeys** | Close AirKeys Zero (**Ctrl+Alt+Q**, or holding Esc for 3 s on the main menu or one of its pages, does the same) |

The first three rows are alerts: they only show, at the top, when there is something to do.

| Devices | What it does |
| --- | --- |
| A row per device, by its name | The one connected (*Connected*, or *Connecting…* while it is being called), or else the last one, comes first. **Enter** connects to it, letting go of the current one; on the one connected (or being called), Enter disconnects it. **→** opens its page: **Connect** or **Disconnect**, and **Forget this device**, which removes its pairing (one that is connected drops its own too; on any other, remove AirKeys Zero in its Bluetooth settings) |
| **None yet: pair one** | Only without any device: the same as **Pair a new PC** |
| **Bluetooth setup** | Apply or undo the Bluetooth setup. Only shown where it is needed, or was done |
| **WiFi/BT coexistence** | Only on a CardputerZero's built-in WiFi chip: *On* (the default), *Off* or *Pending* (not in effect yet). Enter turns it off (it asks first) or on again ([WiFi/Bluetooth coexistence](#wifibluetooth-coexistence)) |

| Mouse | What it does |
| --- | --- |
| **Motion mouse** | How mouse mode points: Air (gyroscope), Tilt, or Off (keys only) |
| **Sensitivity** | Pointer speed, 1-10 |
| **Invert axes** | No, X, Y or X+Y |

| PC keyboard | What it does |
| --- | --- |
| **PC keyboard layout** | Spanish (Spain) or English (US): the layout your PCs type with (one setting for all) |

| General | What it does |
| --- | --- |
| **Language** | English or Spanish |
| **PC system** | Windows, Linux or Android, for the connected PC (or else the last one); each PC keeps its own. It only changes how a few symbols are typed |
| **Check for updates** | Enter checks now; ←→ sets the automatic check to *Auto* or *Off* |
| **Version** | The installed version. Enter checks for a newer one |

## Voice dictation

Speak to the CardputerZero and AirKeys types what you say on the PC, in **Spanish** or **English**.
The speech is recognized on the CardputerZero itself, with no internet, by one of two speech
engines: [Moonshine Voice](https://github.com/moonshine-ai/moonshine) (*Accurate*, the default) or
[Vosk](https://github.com/alphacep/vosk-api) (*Light*). Your voice never leaves the device. It is
**off** until you turn it on.

### Turn it on

1. Press **Ctrl+Alt+Esc**, select **Voice dictation**, press Enter, and on **Dictation** press ← or
   → to choose **Spanish** or **English**. That is the language you will speak, and it can differ
   from the screen's.
2. The first time, AirKeys needs the speech model for that language and the chosen engine
   (*Accurate*, unless you change **Voice engine** in the Voice dictation menu). The line at the
   bottom then says *Enter: download the model (27 MB)*. Press Enter right there, or on **Download
   the voice model** at the top of the page: a screen says what dictation does, the model and its size (*The Spanish (Accurate) model: 27 MB,
   once.*), and where it comes from (*From GitHub (AirKeys Zero) · MIT.*, or *Apache-2.0* for the
   *Light* models). **Enter** downloads it; **Esc** leaves it for later and opens the Voice
   dictation menu on **Voice engine**, to choose the other engine instead (its model may already be
   there). Nothing is downloaded before you press Enter.
3. The download screen shows its progress, then checks and installs the model. Esc cancels it. The
   first time, *How to dictate* follows, then *Model ready · Ctrl+Alt+V to dictate*.

| Engine | Language | Model | Download | On the SD card | Free space to install it | Free memory it needs |
| --- | --- | --- | --- | --- | --- | --- |
| *Accurate* | Spanish | `moonshine-tiny-streaming-es-26_08_24` | 27 MB | 31 MB | 71 MB | about 140 MB |
| *Accurate* | English | `moonshine-tiny-streaming-en-26_11_02` | 39 MB | 44 MB | 96 MB | about 175 MB |
| *Light* | Spanish | `vosk-model-small-es-0.42` | 40 MB | 58 MB | 110 MB | about 125 MB |
| *Light* | English | `vosk-model-small-en-us-0.15` | 41 MB | 68 MB | 122 MB | about 150 MB |

Each model is downloaded once and then works offline (see [Voice privacy](#voice-privacy)). Each
engine has its own model for each language: changing the engine downloads nothing by itself and
deletes nothing. Setting Menu > Voice dictation > **Dictation** back to *Off* stops any dictation
and unloads the model: AirKeys no longer uses the microphone, and Ctrl+Alt+V reaches the PC again.
Downloaded models stay until you delete them from the Voice dictation menu.

### The voice engine: Accurate or Light

**Voice engine** in the Voice dictation menu chooses what recognizes your speech. The line below the
row sums it up: *More accurate, but uses the whole processor* or *Lighter and faster, but makes
more mistakes*.

| | *Accurate* (the default) | *Light* |
| --- | --- | --- |
| Speech engine | Moonshine Voice, tiny streaming models (MIT) | Vosk, small models (Apache-2.0) |
| Words right, in our Spanish test | about 95 % | 85 to 90 % |
| Processor while you dictate | all four cores | about half of one core |
| Free memory it needs (Spanish / English) | about 140 / 175 MB | about 125 / 150 MB |
| Loading the model | 3.5 to 7 seconds | 7 to 10 seconds |
| Text after the end of a phrase, in our tests | about 2 seconds (at most about 4) | about 1.3 seconds (up to 5 when two phrases run together) |

- **Accurate** makes far fewer mistakes, gets accents and names right more often, and keeps your
  phrases apart. It needs the whole processor while you speak, and only just keeps up with your
  voice: the speech process runs at a lower priority, so the keyboard, the mouse and the screen come
  first, but when other programs keep the processor busy, recognition falls behind (see
  [When recognition falls behind](#when-recognition-falls-behind)).
- **Light** leaves most of the processor free and needs a little less memory, but makes more
  mistakes, sometimes drops an accent, and joins two phrases into one when you pause only briefly
  between them.

Start with *Accurate*. Choose *Light* when dictation stops with *It fell behind: try the Light
engine*, when other programs on the CardputerZero need the processor while you dictate, or when
there is not enough memory for *Accurate* (for example with an HDMI screen connected, when the
desktop is not paused).

Changing the engine unloads a loaded model at once (a paused desktop stays paused). The next
Ctrl+Alt+V loads the other engine's model, and if it is not there yet, offers to download it.

### Dictate

With a PC connected, in keyboard or mouse mode:

- **Press Ctrl+Alt+V** to start, speak, and press it again to finish. Each phrase is typed when you
  pause. How long you hold the keys does not matter.
- Or choose **Dictate now** in the Voice dictation menu.

If the PC is paired but not connected, AirKeys calls it first (*Connecting to …*); the microphone
opens only once it is connected.

The first dictation after AirKeys opens, or after the model unloaded itself (5 minutes after your
last dictation), loads the model: several seconds (3.5 to 7 with *Accurate*, 7 to 10 with *Light*,
in our tests). The status line says *Listening · loading… 6 s*: the microphone is already on, so you
can start speaking; it is typed once the model is ready. About 30 seconds of speech can wait like
this; if loading takes longer, the screen says *What you said while loading was lost*. With
*Accurate*, which only just keeps up with your voice, that text arrives late at first and catches up
only gradually: if you want each phrase right away, wait for *Listening in …* before you speak.

The screen while dictating:

- **The microphone in the header**: red while the microphone is on, blue while the model is loaded
  (ready, microphone off), grey while dictation is on but the model is not loaded.
- **The status line**: *Listening in Spanish*, with a level meter that moves with your voice (after
  the [automatic level](#microphone-level)); *Finishing the phrase…* and *Typing on the PC…*;
  *Connecting to …*; *Pausing the desktop…*.
- **The text**: the last phrase typed, in white, and what is being heard, in grey (with *Accurate*
  it changes about once a second). Only finished phrases are typed, never the grey words.
- **The line below** shows notes and countdowns, and the bottom line the keys.

AirKeys types through the Bluetooth keyboard, as key presses on the **PC keyboard layout** you chose
(Menu > PC keyboard), at around 35 to 40 characters a second.

| Keys while dictating | Action |
| --- | --- |
| **Ctrl+Alt+V** | Finish: the last phrase is typed and dictation ends |
| **Esc** | Discard the unfinished phrase (or stop the typing in progress) and end |
| **Ctrl+Alt+Esc** / **Ctrl+Alt+M** | Finish, then open the menu / switch between keyboard and mouse mode |
| **Ctrl+Alt+Q** | Discard and exit AirKeys Zero |
| Any other key | Goes to the PC as usual. While a phrase is being finished or typed, it waits and goes right after it, in order. A key other than Shift, Ctrl or Alt pressed while grey words are on screen first finishes that phrase: say it, then press Enter, and Enter comes after the text |

Dictation started from mouse mode keeps the pointer still (keys are keyboard keys meanwhile) and
goes back to mouse mode when it ends. While dictation is on, Ctrl+Alt+V no longer reaches the PC
(for example Paste Special in Office); set Menu > Voice dictation > **Dictation** to *Off* when you
need it there.

Dictation ends by itself:

- after 15 seconds without new words (the last 5 seconds count down on screen): *Dictation
  stopped: no speech heard*;
- after 3 minutes in any case (the last 10 seconds count down): start it again to go on;
- when memory runs short, or when an HDMI screen is plugged in while the desktop is paused (see
  [below](#memory-and-the-hdmi-desktop));
- when recognition falls very far behind your voice, about 24 seconds (see
  [below](#when-recognition-falls-behind)).

If the PC disconnects (or another PC connects) while you dictate, the microphone goes off and the
screen says *Paused: PC disconnected*. What the PC never got stays on screen as *Not typed: "…"*:
**Enter** reconnects, types it (within 60 seconds) and listens again; **Esc** ends. *Cut off: check
the PC* means a phrase was cut halfway: check what arrived.

**What gets typed:**

- Spaces and capitals are added for you, from what AirKeys itself typed last: a capital at the
  start, after `.` `?` `!` and after a new line; a space between words and between phrases, but not
  after a new line or an opening mark. AirKeys cannot see what is already on the PC: after you click
  somewhere else there, the first phrase may need its capital or space fixed.
- No period is added when you pause: say it.
- In Spanish, `¿` and `¡` are added when the whole question or exclamation is in one phrase
  (*hola coma qué tal interrogación* → `Hola, ¿qué tal?`). In English, *i* becomes `I`.
- Numbers come as words (*veintitrés*, *twenty three*).
- *Accurate* writes its own punctuation and capitals. AirKeys removes its `.` `,` `;` `:` `!` `?`
  `¿` `¡` `…` (except between two digits, as in `9:30`) and the capital it puts at the start of each
  phrase, so that only your spoken commands punctuate and the capitals follow the rules above.
  Capitals inside a phrase, as in names (*Íñigo*), are kept.
- *Cardputer*, *AirKeys* and *M5Stack* are put right when the recognizer gets them wrong (see
  [Product names](#product-names)).
- With *Light*, a phrase of one single word the recognizer is unsure of (usually a click or a
  noise) is not typed. *Accurate* does not say how sure it is of each word, so with it a lone word
  is always typed.
- With **PC keyboard layout** set to *Spanish (Spain)*, accents, `ñ`, `ü`, `¿` and `¡` are typed with
  the layout's own keys. *English (US)* has no accents: Spanish dictation then types `a` for `á`,
  `n` for `ñ` and leaves out `¿` `¡`, and the screen says so. The Latin American Spanish layout is
  not supported. Caps Lock on the PC is taken into account.
- In our tests (one speaker, 135 Spanish words) *Accurate* got about 95 % of the words right and
  *Light* 85 to 90 %. Short words and names are the usual mistakes; *scratch that* / *borra eso*
  deletes a phrase that came out wrong.

### Spoken commands

On by default (**Spoken commands** in the Voice dictation menu turns them off, and then every word
is typed as it is). They follow the dictation language, not the screen's.

Punctuation and new lines, anywhere in a phrase:

| Types | Spanish | English |
| --- | --- | --- |
| `.` | *punto*, *punto y seguido*, *punto final* | *period*, *full stop* |
| `,` | *coma* | *comma* |
| `;` | *punto y coma* | *semicolon* |
| `:` | *dos puntos* | *colon* |
| `...` | *puntos suspensivos* | *ellipsis*, *dot dot dot* |
| `¿` | *abre interrogación*, *abrir interrogación* | |
| `?` | *cierra interrogación*, *cerrar interrogación*, *signo de interrogación*, *interrogación* | *question mark* |
| `¡` | *abre exclamación*, *abrir exclamación*, *abre admiración*, *abrir admiración* | |
| `!` | *cierra exclamación*, *cerrar exclamación*, *cierra admiración*, *cerrar admiración*, *signo de exclamación*, *signo de admiración*, *exclamación* | *exclamation mark*, *exclamation point* |
| `(` | *abre paréntesis*, *abrir paréntesis* | *open parenthesis* |
| `)` | *cierra paréntesis*, *cerrar paréntesis* | *close parenthesis* |
| `"` | *abre comillas*, *abrir comillas*, *cierra comillas*, *cerrar comillas* | *open quote*, *close quote*, *unquote* |
| `-` (no spaces) | *guion*, *guión* | *hyphen*, *dash* |
| **Enter** | *nueva línea*, *salto de línea* | *new line* |
| **Enter** twice | *nuevo párrafo* | *new paragraph* |
| `.` then **Enter** | *punto y aparte* | |

> **Careful: *nueva línea* / *new line* presses Enter.** In chat apps and many message boxes that
> sends the message, and in a terminal it runs the command. That is why these commands only count
> at the **end** of a phrase: say them last, then pause. In the middle of a phrase they are typed
> as words.

Editing commands, only when they are the whole phrase (pause before and after):

| Spanish | English | What it does |
| --- | --- | --- |
| *borra eso*, *borrar eso* | *scratch that*, *delete that* | Deletes the last phrase you dictated, with as many Backspaces as characters it typed |
| *borra palabra*, *borrar palabra* | *delete word* | Ctrl+Backspace (deletes the word before the cursor) |
| *borra letra*, *borrar letra* | *delete letter* | Backspace |
| *deshacer eso* | *undo that* | Ctrl+Z (in a Linux terminal this suspends the running program) |
| *terminar dictado*, *parar dictado*, *fin del dictado* | *stop dictation*, *stop listening* | Finish dictating, like Ctrl+Alt+V |

- *Borra eso* / *scratch that* only deletes the last phrase of this dictation, typed in the last
  30 seconds, and only if nothing else was typed or clicked through AirKeys after it. Otherwise the
  screen says *Nothing to delete: you typed since* and nothing is sent. AirKeys cannot see the PC's
  own keyboard and mouse: if you used them in between, do not use it.
- A command right after an article or a similar word (*el*, *la*, *un*, *a*, *en*…; *the*, *a*…),
  or right before *de* / *of*, is an ordinary word: *a punto*, *en punto*, *punto de vista*, *que
  coma*, *a period of time*. After words that can also end a sentence (*este*, *ese*, *otro*…;
  *this*, *that*, *one*…) only a one-word command, or one that presses Enter, is a word: *este
  punto*, *that period*, but *what is this question mark* gives *What is this?*.
- With *Light*, when the recognizer is not sure of every word of a command that presses Enter,
  Backspace or Ctrl, the words are typed instead: the safe way to get it wrong. *Accurate* does not
  say how sure it is, so with it such a command always counts where it is allowed: say it
  deliberately, and use *scratch that* / *borra eso* if a phrase came out wrong.

### Product names

Both engines get *Cardputer* and *AirKeys* wrong (in our tests *Light* even turned *Cardputer*
into a rude word), and *M5Stack* can come out split into words. AirKeys puts the usual wrong forms
right, in both languages and
with both engines, before anything else is done with the phrase: on screen (also the grey words
being heard), and in what is typed.

| Heard as, for example | Typed |
| --- | --- |
| *carputer*, *card puter*, *carpulter*, *carputter* | `Cardputer` |
| *air keys*, *airkeys*, *aire kiss*, *airkis* | `AirKeys` |
| *m5 stack*, *eme cinco stack* | `M5Stack` |

Only whole words count (*my car keys* stays as it is), and a name keeps its own capitals at the
start of a sentence (`AirKeys`), after a spoken command and in the middle of a phrase. Its words are
never read as a command. In English, *air kiss* is typed as `AirKeys` too.

### Microphone level

The CardputerZero's microphone records speech quietly (in our recordings it peaked about 35 dB
below full scale), and quiet audio makes the recognizers make more mistakes. So the speech process
sets the level by itself, before the recognizer, with both engines: it follows the loudest sound of
the last 2.5 seconds and aims speech at about half of full scale, with a gain of 1 to 16 times that
changes smoothly. It never raises the gain on silence or faint noise, and the sound never clips.
Each dictation starts afresh: a loud end of the previous one (such as the stop key's click) does
not hold its level down.

This happens only in the speech process's memory: AirKeys never changes the microphone's volume in
the system. The level meter on the dictation screen shows the level after this gain. In our tests
it took *Accurate* from 12 to 7 wrong words in 135; *Light* made about as many mistakes either way.

### The Voice dictation menu

**Voice dictation** in the main menu (Enter or →) opens it, always on **Dictation**:

| Row | What it does |
| --- | --- |
| **Download the voice model** | Only while dictation is on and its model is not there yet. Enter on **Dictation** and on **Voice engine** does the same then |
| **Dictate now** | Only while dictation is on and its model is there: closes the menu and starts dictating, like pressing Ctrl+Alt+V |
| **Dictation** | *Off*, *Spanish* or *English*: the language you speak |
| **Voice engine** | *Accurate* (the default) or *Light*: see [The voice engine](#the-voice-engine-accurate-or-light). Changing it unloads a loaded model |
| **Spoken commands** | *On* (the default) or *Off* |
| **Pause desktop** | *Always* (the default), *Ask* or *Never*: see [Memory and the HDMI desktop](#memory-and-the-hdmi-desktop) |
| **Also pause other apps** | *On* (the default) or *Off*, as you chose before the first pause: see [Also pause other apps](#also-pause-other-apps) |
| **Spanish model (Accurate)**, **English model (Accurate)**… | The chosen engine's two models, and the other engine's while they are installed (so you can delete them). Each shows its size on the SD card, or *—* if it is not there. Enter downloads it, or deletes it (it asks first, *Delete the English (Light) model*; a loaded model is unloaded) |
| **How to dictate** | A short reminder of the keys and commands |

Screens that Ctrl+Alt+V can open (the offer to download a model, the desktop pause questions,
deleting a model) ignore Enter (and D, on the pause questions) for their first second, so a key
meant for the PC never starts a download or pauses the desktop.

### Memory and the HDMI desktop

The speech model needs a lot of the CardputerZero's memory while it is loaded: about 140 MB free for
*Accurate* in Spanish and 175 MB in English, 125 and 150 MB for *Light*. The CardputerZero also runs
its own desktop for an HDMI screen (LightDM, with labwc, the panel and the file manager), even when
no screen is connected. In our measurements there were about 96 MB free with that desktop running
and about 142 MB with it paused. With the desktop running, the text arrived 7 to 11 seconds after
the speech in our first tests (with *Light*); with it paused, 2 to 4 seconds.

So, by default, **AirKeys pauses that HDMI desktop from your first dictation until you close
AirKeys, and tells you**:

- The first time, before anything is paused, a screen asks what to pause (*What pauses while you
  dictate?*): **Enter** pauses the desktop and also *other apps' services, which may not work until
  you exit* (the screen sends you to this README for their list: it is in [Also pause other
  apps](#also-pause-other-apps), with what stops while each one is paused), **D** pauses only the
  desktop, and either one starts dictating;
  **Esc** goes back without dictating and without choosing, and the screen comes back at your next
  dictation. Your choice is kept as **Also pause other apps** (you can change it in the menu), and
  the screen does not come back. With **Pause desktop** on *Ask*, the *Pause the HDMI desktop?*
  screen asks the same the first time (Enter: with the other apps, D: the desktop only), so there is
  never a second screen. With *Never*, or while an HDMI screen or a VNC/RDP viewer is connected,
  nothing is paused and nothing is asked. If the pause then fails, your choice is kept for the next
  one.
- Each pause shows *HDMI desktop paused for dictation*. While it lasts, the dictation screen says
  *HDMI desktop paused until you exit AirKeys*, and the menu's **Pause desktop** row *Paused now · back
  when you exit AirKeys*.
- **What it closes**: LightDM and the desktop session it started by itself, with **every app open
  on that desktop**: they are closed, not frozen, so unsaved work in them is lost. The
  CardputerZero's own screen (APPLaunch and AirKeys) is not part of that desktop.
- **It comes back by itself** (*HDMI desktop resumed*) when you exit AirKeys (also when it updates
  or crashes); when you set **Pause desktop** to *Never*; when an HDMI screen is plugged in; and if
  AirKeys stops responding for about 5 minutes. There is no time limit: it stays paused for as long
  as AirKeys is open, between dictations too, also when the model unloads (5 minutes after your
  last dictation) or when you turn dictation off or change its language or engine: you do not need
  the desktop while AirKeys is open, and each restart of it takes time and memory. systemd itself
  starts LightDM again, so it also comes back if AirKeys is killed, and nothing is changed for
  good: a restart of the CardputerZero starts the desktop as always.
- **It is never paused** while an HDMI screen is connected, while a VNC or RDP viewer is connected to
  that desktop, or on a system without LightDM. Dictation then works without the pause, more slowly
  if memory is short (*HDMI screen in use: desktop not paused*, or *Desktop in use over VNC/RDP: not
  paused*).
- **Esc (or Ctrl+Alt+V) while the screen says *Pausing the desktop…*** cancels the dictation, not
  the pause: the desktop still pauses (*HDMI desktop paused for dictation*) and stays paused until
  you exit AirKeys. Set **Pause desktop** to *Never* to bring it back.
- **Plugging in an HDMI screen** while it is paused ends dictation and unloads the model first,
  then the desktop comes back (*HDMI plugged in: dictation stopped*). What you said is kept: the
  dictation you are in finishes as with Ctrl+Alt+V (what it heard is typed, and the desktop comes
  back a few seconds later, more if recognition had fallen behind), text being typed is never
  cut, and if the PC had gone away, Enter still types what it missed. Only while the model is
  still loading does it stop at once.
- When the desktop comes back under a loaded model (AirKeys stopped responding, `sudo
  airkeys-zero-desktop resume`, or **Pause desktop** set to *Never*), the model stays loaded only if
  it would also have loaded with the desktop running; if not, the dictation you are in finishes
  (what you said is still typed: *Dictation stopped: low memory*; if the PC had gone away, Enter
  still types what it missed), the model is unloaded, and it loads again at your next dictation.
  Only if memory is already critically low, or the model is still loading, does it stop at once.
  After `resume` (or a pause that ended without AirKeys), AirKeys pauses the desktop again at your
  next dictation (unless an HDMI screen or a VNC/RDP viewer is connected).
- **Right after AirKeys starts** (opened again just after closing it, or after an update), the last
  pause may still be ending: the first dictation waits for the desktop (*Waiting for the desktop…*,
  up to 15 seconds) and then pauses it as usual. If the desktop takes longer, that dictation runs
  without the pause and the next one pauses it. AirKeys cannot tell that from LightDM simply not
  running (stopped by hand, or failed): in its first 15 seconds a dictation waits then too, except
  with **Pause desktop** on *Never*, which never waits for it.
- It runs through sudo, like the Bluetooth setup: on a stock CardputerZero no password is needed;
  otherwise AirKeys asks for your CardputerZero user's password (*To pause the HDMI desktop
  (sudo).*). How it is done: [SECURITY.md](SECURITY.md#the-desktop-pause).

**Pause desktop** in the Voice dictation menu:

| Value | What happens |
| --- | --- |
| *Always* (default) | Paused at your first dictation, whenever a pause is possible, also when memory would be enough (recognition keeps up better), until AirKeys closes. |
| *Ask* | Only when memory is short, a screen (*Pause the HDMI desktop?*) says how much is free and how much dictation needs. Enter pauses; Esc goes on without the pause (more slowly) or, when memory is not enough at all, cancels. The answer is kept until AirKeys closes. |
| *Never* | Never paused; choosing it while the desktop is paused brings it back at once. With little memory, the screen says *Low free RAM: it will be slower*; with too little, dictation does not start (*Low memory for dictation*). |

Before it loads the model, AirKeys checks the free memory, the swap and the memory pressure against
what that model needs, and with too little it does not load it (*Low memory for dictation*) instead
of letting the CardputerZero freeze; when the other engine's model would load with that memory, the
screen says so (*Or try the Light engine in the menu.*). While the model is loaded it checks again
every 2 seconds, and
stops dictation and unloads the model (*Dictation stopped: low memory*) when the SD card's swap
starts to fill, the system stalls on memory, or less than 24 MB are free. If the system still runs
out of memory, the kernel stops the speech process first, before AirKeys, its Bluetooth service or
APPLaunch.

### Also pause other apps

**Also pause other apps** in the Voice dictation menu (*On* by default, but you choose it before
the first pause, see [above](#memory-and-the-hdmi-desktop); the line below it says *Other apps'
services until you exit (see README)*) adds a few background services of other apps to the desktop
pause. Dictation does not need them, and pausing them as well gave up to about 12 MB
more free memory and about 50 MB less swap in our measurements (with the desktop paused, before the
model loaded); it frees memory, not processor time. Only those that are installed and running are
paused, and not one that other running services need (stopping it would stop them too, and they
would not come back): that one keeps running, and AirKeys' log says so.

This is the list the screens point to: they only say *other apps' services*, and this table names
each one and what stops while it is paused.

| Service | What it is | While it is paused |
| --- | --- | --- |
| RaspyJack (`raspyjack-webui`, `raspyjack-device`) | RaspyJack's web page and its background service | RaspyJack's web page does not open, and a task it was running in the background stops |
| Caddy (`caddy`) | A web server (RaspyJack uses it) | Web pages served by the CardputerZero do not open |
| Desk Mode (`cz-desk-mode`) | Starts Desk Mode's desktop when an HDMI screen is plugged in | Nothing: there is no pause while an HDMI screen is connected, and plugging one in ends it |
| lldpd (`lldpd`) | Announces the CardputerZero to the switch of a wired network (LLDP) | After a while the switch no longer lists the CardputerZero; the network connection itself does not depend on it |

- **They come back by themselves**, together with the HDMI desktop and in all the same cases: when
  AirKeys closes or crashes, when **Pause desktop** is set to *Never*, when an HDMI screen is
  plugged in, if AirKeys stops responding for about 5 minutes, and at the next start of the
  CardputerZero. Changing this
  setting while they are paused applies to the next pause. systemd
  starts again exactly the services that were paused, in reverse order, and tries once more if one
  fails to start. Nothing is changed on disk: they are never disabled. A dictation started while
  they are still coming back waits for them (*Waiting for the desktop…*, up to 15 seconds) before
  anything is paused again.
- **Only with the desktop pause**: never with **Pause desktop** set to *Never*, never while an HDMI
  screen or a VNC/RDP viewer is connected, and with *Ask* only when you accept the pause. With
  **Pause desktop** on *Never*, the line below the setting says *Only when Pause desktop is not
  Never*.
- When any of them was paused, the messages say *HDMI desktop and other apps paused* and *HDMI
  desktop and other apps resumed*, and the dictation screen *HDMI desktop and other apps paused*;
  when none was running, they name the desktop only. The one-time choice says *other apps'
  services, which may not work until you exit* and points to the list above (on *Pause the
  HDMI desktop?*, the first time: *Enter also pauses other apps' services until you exit (the list
  is in the README)*), and later *Pause the HDMI desktop?* says *other apps' services stop*
  whenever the setting is on. No screen names the services.
- A service that does not stop (or takes longer than 4 seconds) does not stop dictation: it keeps
  running, or comes back with the others. With this setting on, AirKeys waits up to 55 seconds for
  the pause instead of 30. What systemctl said goes to AirKeys' log, and each service's own log
  (`journalctl -u <service>`) says why it failed.
- AirKeys never pauses Bluetooth audio, PipeWire (the microphone), the network, SSH, Avahi or the
  launcher.
- With it on, AirKeys runs `sudo airkeys-zero-desktop pause extra alive` instead of `pause alive`.
  How it is done: [SECURITY.md](SECURITY.md#also-pause-other-apps).

### When recognition falls behind

While you dictate, AirKeys also watches how far recognition is behind your voice. Being behind does
not stop dictation: recognition catches up in the pauses between your sentences.

- With *Accurate*, from 2.5 seconds behind the screen says *Falling behind: pause a moment so it
  catches up*. *Accurate* recognizes in 1-second steps, so up to about a second behind is normal for
  it. While it is behind (also with what you said while the model loaded), it takes longer steps, up
  to 2 seconds of speech at a time, which costs less processor per second of speech, and goes back
  to 1-second steps once it has caught up. It falls behind when you speak for a long time without a
  pause, or when other programs keep the processor busy: see
  [Troubleshooting](docs/TROUBLESHOOTING.md#falling-behind-pause-a-moment-so-it-catches-up).
- With *Light*, which falls behind mostly when memory is short, from 1.5 seconds the screen says
  *Slow: the Cardputer is short of memory*.
- Only when recognition is 24 seconds behind does AirKeys end the dictation, as Ctrl+Alt+V does,
  well before the speech process would have to drop what you said: the microphone closes and what
  it already heard is still typed (*It fell behind: try the Light engine* with *Accurate*,
  *Dictation stopped: low memory* with *Light*). The model stays loaded.

What you said while the model loaded does not count as falling behind while recognition catches up
with it; if it does not catch up at all, the screen says so within about 15 seconds of the model
being ready (about 25 seconds with *Accurate*, whose longer steps while catching up make its delay
vary more).

### Voice privacy

- **Off by default.** While dictation is off there is no speech process, no model in memory, AirKeys
  never opens the microphone, and Ctrl+Alt+V goes to the PC.
- **The microphone** is on only while the red microphone shows at the top of the screen: from the
  moment you start dictating (also while the model loads) until the phrase is finished. The screen
  stays lit meanwhile. AirKeys records through PipeWire (`pw-record`) and never changes the
  microphone's volume in the system (the [automatic level](#microphone-level) only amplifies the
  audio inside the speech process). Other apps on the CardputerZero can use the microphone on their
  own: this only describes AirKeys.
- **The audio** goes from the recorder through a pipe into the speech process's memory and the
  recognizer. It is never written to a file, logged or sent.
- **The recognized text** is only typed on your PC. The last phrase and the words being heard are
  shown on screen and kept in memory only (text the PC never got, at most 60 seconds, to type it
  again); they are never saved or logged. The log only says what failed (error codes and the speech
  engine's own messages) and numbers about memory and the model (free memory and swap, what the
  model needs and uses, how long it took to load), never what you said.
- **Internet** is used only to download a model, once per model, and only after you press Enter on
  its download screen. It comes from AirKeys Zero's own GitHub releases over HTTPS (`voice-models-2`
  for *Accurate*, `voice-models-1` for *Light*; `github.com`, which redirects the download to
  `release-assets.githubusercontent.com`), and the request identifies itself only as
  `AirKeys-Zero/<version>`; like any download, GitHub sees your IP address. The *Accurate* models
  are Moonshine Voice's official tiny streaming models, by Moonshine AI (Useful Sensors, Inc.),
  under the MIT licence, zipped together with their licence; the *Light* models are the official
  Vosk small models of Alpha Cephei Inc., under the Apache-2.0 licence. Both are unchanged. AirKeys'
  code fixes their exact size and SHA-256, and those of every file inside, and refuses anything
  else. After that, nothing about the models is downloaded or checked again, and recognition never
  uses the network.
- **The models** are kept in `~/.local/share/airkeys-zero/models`, readable only by your user.
  Delete them from the Voice dictation menu.

How the speech process is isolated, and how the models and the speech libraries are checked:
[SECURITY.md](SECURITY.md#voice-dictation).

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
- **Turn it off**: Menu > Devices > **WiFi/BT coexistence** → Enter → *Turn coexistence off?* →
  Enter. Like the Bluetooth setup, it runs through sudo (no password on a stock CardputerZero). The
  chip gets its own values back at once and the service no longer starts. Enter on the row (now
  *Off*) turns it on again. If the chip cannot take its own values back at that moment, AirKeys says
  *Off; fully once the Cardputer restarts*: the service is off from then on, and the chip's own
  values come back when the CardputerZero restarts.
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

- **Automatic check** (Menu > General > **Check for updates**: *Auto*, the default): while
  AirKeys is open, at most once a day, it looks at the Store's public app list. If there is a newer
  AirKeys, the header shows a green **↑ X** badge, a notice appears once and **Update to X** appears
  at the top of the menu. Nothing is checked while AirKeys is closed.
- **Check now**: Enter on **Check for updates** or on **Version** (also works when the automatic
  check is *Off*). If it finds a newer AirKeys, the menu jumps to **Update to X** at its top (or to
  **AirKeys X is in the Store**, when only the Store app may install it).
- **Update** (not on Gh0st OS): Enter on **Update to X**, then Enter again. AirKeys checks the Store again, downloads
  the package, checks it and installs it, then restarts by itself and says *Updated to X*. If sudo
  needs your password, AirKeys asks for your CardputerZero user's password, as for the Bluetooth
  setup (on a stock CardputerZero it does not need one). One bar shows how far the whole update
  is, with its percentage, and what it is doing above it. Meanwhile you can't type on the PC; keep
  the CardputerZero switched on. Below 15 % battery (and not charging) it asks you to charge it
  first.
- **Turn it off**: in Menu > General, select **Check for updates** and press ← or → until it says
  *Off*. AirKeys then never connects to the internet by itself.
- You can always update from the Store app instead: **Installed → AirKeys Zero**, Enter, then **7**.
  If the Store has a newer AirKeys that AirKeys cannot install by itself (on
  [Gh0st OS](#gh0st-os), always), the menu shows **AirKeys X is in the Store** instead of
  **Update to X**: update it there.

**Privacy.** Apart from the one-time download of a voice dictation model that you ask for (see
[Voice privacy](#voice-privacy)), internet is only used to check the CardputerZero Store for a newer
AirKeys: it downloads the Store's public app list (about 0.3 MB) over HTTPS from the Store's servers (or its
China mirror), at most once a day while AirKeys is open (a check that fails is tried again an hour
later), or when you check by hand. When you choose to update, it reads the app list again, downloads
the new AirKeys package from the Store's official release files (on GitHub, or its China mirror) and
checks it before installing. Nothing you type, no account or device ID, and nothing about your PC is
sent. You can turn the check off in Menu > General, and the code is open.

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

If the [Bluetooth setup](#bluetooth-nothing-to-set-up) was applied, removing AirKeys undoes it
(classic Bluetooth keyboards and mice can connect to the CardputerZero again) and restarts Bluetooth
once, so other Bluetooth devices drop for a moment. These stay behind, even after `sudo apt purge
airkeys-zero`: `/var/lib/airkeys-zero` (the PCs paired through AirKeys and their system),
`~/.config/airkeys-zero` (your settings and the update check's notes) and the `airkeys-zero` system
user (Debian keeps the system users of removed packages). To delete the first two: `sudo rm -r
/var/lib/airkeys-zero` and `rm -r ~/.config/airkeys-zero`. Remove **AirKeys Zero** from your PCs'
Bluetooth settings too.

Removing AirKeys keeps the voice dictation models you downloaded (31 and 44 MB for *Accurate*'s
Spanish and English, 58 and 68 MB for *Light*'s), because packages never touch your home folder:
delete them first in **Voice dictation** → the model's row (for example **Spanish model
(Accurate)**) → Enter, or afterwards with `rm -r ~/.local/share/airkeys-zero`. A paused HDMI desktop,
and any app paused with it, comes back as soon as AirKeys closes.

Removing AirKeys also stops its coexistence service, gives the radio chip its own WiFi/Bluetooth
coexistence values back (if the chip cannot take them at that moment, they come back when the
CardputerZero restarts) and deletes the service's files, including the *off* marker
`/etc/airkeys-zero/coex-off` if you had turned coexistence off.

## Documentation

- [Troubleshooting](docs/TROUBLESHOOTING.md): pairing (Windows, Linux and Android), reconnecting, wrong
  symbols, the Bluetooth chip, WiFi/Bluetooth coexistence, updates, voice dictation, mouse drift,
  logs.
- [Contributing](CONTRIBUTING.md): development setup, testing on the device, releasing.
- [Security](SECURITY.md): pairing model, privileges, updates, voice dictation and how to report a
  vulnerability.
- [Changelog](CHANGELOG.md).

## How it works

```
 CardputerZero                                                 PC or phone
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
  Spanish/US layout translation and the few things Linux and Android type differently. `airkeys/hidp.py`:
  report descriptor, SDP record, HIDP protocol. `airkeys/motion.py`: air mouse and tilt algorithms.
- `airkeys/btsetup.py` + `airkeys-zero-bluetooth`: the Bluetooth setup, normally not needed
  ([why](#bluetooth-nothing-to-set-up)). `airkeysd` says when it is and, only when the user asks,
  the app runs the helper through sudo to apply or undo it.
- `airkeys/btcoex.py` + `airkeys-zero-coex.service`: WiFi/Bluetooth coexistence. The service (not
  root, `CAP_NET_ADMIN` only, no IP network) reads and sets the chip's three coexistence values
  through the WiFi driver's vendor command over netlink (what `iw dev wlan0 vendor` sends) and
  reports in `/run/airkeys-zero-coex/status.json`. The app and `airkeysd` only read that report;
  `airkeys-zero-bluetooth coex-off` / `coex-on` turn it off and on as root.
- `airkeys/store.py` + `airkeys/updater.py`: the update check. The screen app (never the daemon)
  reads the Store's public app list over HTTPS. `airkeys/update_root.py` +
  `airkeys-zero-update`: the root helper the app runs through sudo to update; it fetches, checks
  and installs the package itself.
- `airkeys/voice.py` + `airkeys/dictation.py`: voice dictation, app side: the memory guard, the
  speech process and the typing, and the text rules (spoken commands, spaces and capitals). Dictated
  text goes to `airkeysd` as one message per batch of key reports, and `airkeysd` types them on the
  PC at a steady pace (12 ms per report), so no character is lost.
- `airkeys/voice_worker.py` + `airkeys/moonshinelib.py` + `airkeys/vosklib.py` +
  `airkeys-zero-voice`: the speech process. The app starts it only while dictation is on, for the
  chosen engine, and talks to it in JSON lines. It records with PipeWire's `pw-record`, sets the
  microphone level, and recognizes with the speech library shipped in the package, through ctypes:
  Moonshine Voice (`/usr/lib/airkeys-zero/moonshine/libmoonshine.so`, with the ONNX Runtime library
  next to it) or Vosk (`/usr/lib/airkeys-zero/libvosk.so`). Nothing else loads these libraries.
- `airkeys/voicemodels.py`: downloads, checks and installs the speech models of both engines (sizes
  and SHA-256 fixed in the code).
- `airkeys/desktop.py` + `airkeys-zero-desktop`: the HDMI desktop pause. The app runs the helper
  through sudo; it stops LightDM (and, with *Also pause other apps*, the services listed above)
  inside a temporary systemd unit, and systemd starts them again as soon as the app lets go (or
  stops sending its sign of life for about 5 minutes).

## Build

```sh
python3 -m unittest discover -s tests     # tests (run anywhere)
bash scripts/fetch-vosk.sh                # .cache/vosk/libvosk.so, the pinned Vosk library (curl, python3)
bash scripts/fetch-moonshine.sh           # .cache/moonshine/, the pinned Moonshine Voice libraries
bash scripts/build-deb.sh                 # dist/airkeys-zero_<version>_arm64.deb (needs dpkg-deb)
```

`build-deb.sh` runs both fetch scripts itself; they download only what is not already cached with
the right SHA-256. Without network, give them local copies of the pinned wheels with
`VOSK_FROM=<wheel> MOONSHINE_FROM=<wheel> bash scripts/build-deb.sh`.

From Windows, `scripts/deploy.ps1` copies the source to the device, builds the package there and
installs it. GitHub Actions builds the `.deb` on every push.

## Licence

MIT. See [LICENSE](LICENSE).

The speech libraries in the package keep their own licences: Vosk and Kaldi (Apache-2.0), Moonshine
Voice and ONNX Runtime (MIT), and the code built into them (among others Eigen, under the MPL-2.0).
They are listed, with their sources, in
[packaging/THIRD-PARTY-NOTICES](packaging/THIRD-PARTY-NOTICES), installed with the package in
`/usr/share/doc/airkeys-zero/` together with ONNX Runtime's own third-party notices.
