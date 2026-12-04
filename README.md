<p align="center"><img src="assets/icon-256.png" width="128" alt="AirKeys Zero icon"></p>

<h1 align="center">AirKeys Zero</h1>

<p align="center">Turn the <a href="https://docs.m5stack.com/en/CardputerZero">M5Stack CardputerZero</a> into a
wireless <b>Bluetooth keyboard, media remote and air mouse</b> for Windows and Linux PCs (macOS not yet),
with <b>offline voice dictation</b>.</p>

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
- **Voice dictation, offline** (optional, off until you turn it on): press **Ctrl+Alt+V**, speak in
  Spanish or English, and AirKeys types it on the PC, with spoken punctuation. The speech is
  recognized on the CardputerZero itself; your voice never leaves it
  ([details](#voice-dictation)).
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
sudo apt install ./airkeys-zero_0.3.0_arm64.deb
```

Then open **AirKeys Zero** from APPLaunch.

Since 0.3.0 the package is built for the CardputerZero's processor (`arm64`, before it was `all`),
because it contains the native speech recognition library. Updating from 0.2.x in AirKeys' own menu
works as before.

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
| Keyboard or mouse mode | **Ctrl+Alt+V** | Only with [voice dictation](#voice-dictation) on: tap to start and finish dictating, or hold V while you speak |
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
| **Voice dictation** | *Off*, *Spanish* or *English* (←→); Enter opens its own menu, or the model download if that language has none yet ([Voice dictation](#voice-dictation)) |
| **Disconnect** | Lets another remembered PC connect |
| **Forget this PC** | Removes the connected (or else the last) PC; a connected PC drops its pairing too |
| **Check for updates** | Enter checks now; ←→ sets the automatic check to *Auto* or *Off* |
| **WiFi/BT coexistence** | Only on a CardputerZero's built-in WiFi chip: *On* (the default), *Off* or *Pending* (not in effect yet). Enter turns it off (it asks first) or on again ([WiFi/Bluetooth coexistence](#wifibluetooth-coexistence)) |
| **Bluetooth setup** | Apply or undo the one-time Bluetooth setup |
| **Exit AirKeys** | Close AirKeys Zero (holding Esc for 3 s anywhere in the menu does the same) |

## Voice dictation

Speak to the CardputerZero and AirKeys types what you say on the PC, in **Spanish** or **English**.
The speech is recognized on the CardputerZero itself, with [Vosk](https://github.com/alphacep/vosk-api)
and no internet: your voice never leaves the device. It is **off** until you turn it on.

### Turn it on

1. Press **Ctrl+Alt+Esc**, select **Voice dictation** and press ← or → to choose **Spanish** or
   **English**. That is the language you will speak, and it can differ from the screen's.
2. The first time, AirKeys needs that language's speech model. Press Enter on the row: a screen says
   what dictation does, the model's size, and where it comes from (*From GitHub (AirKeys Zero) ·
   Apache-2.0.*). **Enter** downloads it; **Esc** leaves it for later. Nothing is downloaded before
   you press Enter.
3. The download screen shows its progress, then checks and installs the model. Esc cancels it. The
   first time, *How to dictate* follows, then *Model ready · Ctrl+Alt+V to dictate*.

| Language | Model | Download | On the SD card | Free space to install it | Free memory it needs |
| --- | --- | --- | --- | --- | --- |
| Spanish | `vosk-model-small-es-0.42` | 40 MB | 58 MB | 110 MB | about 125 MB |
| English | `vosk-model-small-en-us-0.15` | 41 MB | 68 MB | 122 MB | about 150 MB |

The model is downloaded once and then works offline (see [Voice privacy](#voice-privacy)). Setting
**Voice dictation** back to *Off* stops any dictation and unloads the model: AirKeys no longer uses
the microphone, and Ctrl+Alt+V reaches the PC again. Downloaded models stay until you delete them
from the Voice dictation menu.

### Dictate

With a PC connected, in keyboard or mouse mode:

- **Tap Ctrl+Alt+V** to start, speak, and tap it again to finish. Each phrase is typed when you
  pause.
- **Hold V** (pressed with Ctrl+Alt; only V has to stay down) to talk while you hold it: let go and
  what you said is typed, and dictation ends. Keep it down until the microphone is red: let go while
  AirKeys still pauses the desktop or connects to the PC, and dictation does not start (*Hold V
  until the mic turns red*).
- Or choose **Dictate now** in the Voice dictation menu.

If the PC is paired but not connected, AirKeys calls it first (*Connecting to …*); the microphone
opens only once it is connected.

The first dictation after AirKeys opens, or after the model unloaded itself (5 minutes after your
last dictation), loads the model: several seconds (7 to 10 in our tests). The status line says
*Listening · loading… 6 s*: the microphone is already on, so you can start speaking; it is typed
once the model is ready. About 30 seconds of speech can wait like this; if loading takes longer, the
screen says *What you said while loading was lost*.

The screen while dictating:

- **The microphone in the header**: red while the microphone is on, blue while the model is loaded
  (ready, microphone off), grey while dictation is on but the model is not loaded.
- **The status line**: *Listening in Spanish*, with a level meter that moves with your voice;
  *Finishing the phrase…* and *Typing on the PC…*; *Connecting to …*; *Pausing the desktop…*.
- **The text**: the last phrase typed, in white, and what is being heard, in grey. Only finished
  phrases are typed, never the grey words.
- **The line below** shows notes and countdowns, and the bottom line the keys.

AirKeys types through the Bluetooth keyboard, as key presses on the **PC keyboard layout** you chose
in the menu, at around 35 to 40 characters a second.

| Keys while dictating | Action |
| --- | --- |
| **Ctrl+Alt+V** | Finish: the last phrase is typed and dictation ends |
| **Esc** | Discard the unfinished phrase (or stop the typing in progress) and end |
| **Ctrl+Alt+Esc** / **Ctrl+Alt+M** | Finish, then open the menu / switch between keyboard and mouse mode |
| **Ctrl+Alt+Q** | Discard and exit AirKeys Zero |
| Any other key | Goes to the PC as usual. While a phrase is being finished or typed, it waits and goes right after it, in order. A key other than Shift, Ctrl or Alt pressed while grey words are on screen first finishes that phrase: say it, then press Enter, and Enter comes after the text |

Dictation started from mouse mode keeps the pointer still (keys are keyboard keys meanwhile) and
goes back to mouse mode when it ends. While dictation is on, Ctrl+Alt+V no longer reaches the PC
(for example Paste Special in Office); set **Voice dictation** to *Off* when you need it there.

Dictation ends by itself:

- in tap mode, after 15 seconds without new words (the last 5 seconds count down on screen):
  *Dictation stopped: no speech heard*;
- after 3 minutes in tap mode, or 2 minutes held, in any case (the last 10 seconds count down):
  start it again to go on;
- when memory runs short, or when an HDMI screen is plugged in while the desktop is paused (see
  [below](#memory-and-the-hdmi-desktop)).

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
- A phrase of one single word the recognizer is unsure of (usually a click or a noise) is not typed.
- With **PC keyboard layout** set to *Spanish (Spain)*, accents, `ñ`, `ü`, `¿` and `¡` are typed with
  the layout's own keys. *English (US)* has no accents: Spanish dictation then types `a` for `á`,
  `n` for `ñ` and leaves out `¿` `¡`, and the screen says so. The Latin American Spanish layout is
  not supported. Caps Lock on the PC is taken into account.
- In our tests the Spanish model got about 85 to 90 % of words right. Short words and names are the
  usual mistakes; *scratch that* / *borra eso* deletes a phrase that came out wrong.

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
- When the recognizer is not sure of every word of a command that presses Enter, Backspace or Ctrl,
  the words are typed instead: the safe way to get it wrong.

### The Voice dictation menu

**Voice dictation** in the main menu (Enter) opens it:

| Row | What it does |
| --- | --- |
| **Dictate now** | Only while dictation is on: closes the menu and starts dictating, like tapping Ctrl+Alt+V |
| **Dictation** | *Off*, *Spanish* or *English*: the same setting as **Voice dictation** in the main menu |
| **Spoken commands** | *On* (the default) or *Off* |
| **Pause desktop** | *Always* (the default), *Ask* or *Never*: see [Memory and the HDMI desktop](#memory-and-the-hdmi-desktop) |
| **Spanish model** / **English model** | The model's size on the SD card, or *—* if it is not there. Enter downloads it, or deletes it (it asks first; a loaded model is unloaded) |
| **How to dictate** | A short reminder of the keys and commands |

Screens that Ctrl+Alt+V can open (the offer to download a model, the desktop pause questions,
deleting a model) ignore Enter for their first second, so an Enter meant for the PC never starts a download or pauses the desktop.

### Memory and the HDMI desktop

The speech model needs a lot of the CardputerZero's memory while it is loaded: about 125 MB free
for Spanish and 150 MB for English. The CardputerZero also runs its own desktop for an HDMI screen
(LightDM, with labwc, the panel and the file manager), even when no screen is connected. In our
measurements there were about 96 MB free with that desktop running and about 142 MB with it paused.
With the desktop running, the text arrived 7 to 11 seconds after the speech; with it paused, 2 to 4
seconds.

So, by default, **AirKeys pauses that HDMI desktop while the model is loaded, and tells you**:

- The first time, a screen explains it (*Pausing the HDMI desktop to dictate*): Enter pauses it and
  starts dictating, Esc goes back without dictating. Either way that screen does not come back.
- Each pause shows *HDMI desktop paused for dictation*. While it lasts, the dictation screen says
  *HDMI desktop paused while you dictate*, and the menu's **Pause desktop** row *Paused now · back
  after 5 min without dictation*.
- **What it closes**: LightDM and the desktop session it started by itself, with **every app open
  on that desktop**: they are closed, not frozen, so unsaved work in them is lost. The
  CardputerZero's own screen (APPLaunch and AirKeys) is not part of that desktop.
- **It comes back by itself** (*HDMI desktop resumed*) when the model unloads, 5 minutes after your
  last dictation; when you turn dictation off or change its language; when AirKeys updates, closes
  or crashes; when an HDMI screen is plugged in; and after 2 hours at most. systemd itself starts
  LightDM again, so it also comes back if AirKeys is killed, and nothing is changed for good: a
  restart of the CardputerZero starts the desktop as always.
- **It is never paused** while an HDMI screen is connected, while a VNC or RDP viewer is connected to
  that desktop, or on a system without LightDM. Dictation then works without the pause, more slowly
  if memory is short (*HDMI screen in use: desktop not paused*, or *Desktop in use over VNC/RDP: not
  paused*).
- **Plugging in an HDMI screen** while it is paused stops dictation and unloads the model first,
  then the desktop comes back (*HDMI plugged in: dictation stopped*).
- If the desktop comes back without AirKeys (the 2-hour limit, or `sudo airkeys-zero-desktop
  resume`), AirKeys checks the memory again and does not pause it again until the model has
  unloaded.
- It runs through sudo, like the Bluetooth setup: on a stock CardputerZero no password is needed;
  otherwise AirKeys asks for your CardputerZero user's password (*To pause the HDMI desktop
  (sudo).*). How it is done: [SECURITY.md](SECURITY.md#the-desktop-pause).

**Pause desktop** in the Voice dictation menu:

| Value | What happens |
| --- | --- |
| *Always* (default) | Paused each time the model loads, whenever a pause is possible, also when memory would be enough: recognition keeps up better. |
| *Ask* | Only when memory is short, a screen (*Pause the HDMI desktop?*) says how much is free and how much dictation needs. Enter pauses; Esc goes on without the pause (more slowly) or, when memory is not enough at all, cancels. The answer is kept until AirKeys closes. |
| *Never* | Never paused. With little memory, the screen says *Low free RAM: it will be slower*; with too little, dictation does not start (*Low memory for dictation*). |

Before it loads the model, AirKeys checks the free memory, the swap and the memory pressure, and
with too little it does not load it (*Low memory for dictation*) instead of letting the
CardputerZero freeze. While the model is loaded it checks again every 2 seconds, and stops
dictation and unloads the model (*Dictation stopped: low memory*) when the SD card's swap starts to
fill, the system stalls on memory, less than 24 MB are free, or recognition falls more than 3
seconds behind (from 1.5 seconds the screen only says *Slow: the Cardputer is short of memory*).
What you said while the model loaded does not count as falling behind while recognition catches up
with it. If the system still runs out of memory, the kernel stops the speech process first, before
AirKeys, its Bluetooth service or APPLaunch.

### Voice privacy

- **Off by default.** While dictation is off there is no speech process, no model in memory, AirKeys
  never opens the microphone, and Ctrl+Alt+V goes to the PC.
- **The microphone** is on only while the red microphone shows at the top of the screen: from the
  moment you start dictating (also while the model loads) until the phrase is finished. The screen
  stays lit meanwhile. AirKeys records through PipeWire (`pw-record`) and never changes the
  microphone's volume. Other apps on the CardputerZero can use the microphone on their own: this
  only describes AirKeys.
- **The audio** goes from the recorder through a pipe into the speech process's memory and the
  recognizer. It is never written to a file, logged or sent.
- **The recognized text** is only typed on your PC. The last phrase and the words being heard are
  shown on screen and kept in memory only (text the PC never got, at most 60 seconds, to type it
  again); they are never saved or logged. The log only says what failed (error codes and the speech
  engine's own messages), never what you said.
- **Internet** is used only to download a model, once per language, and only after you press Enter
  on its download screen. It comes from AirKeys Zero's own GitHub release over HTTPS (`github.com`,
  which redirects the download to `release-assets.githubusercontent.com`), and the request
  identifies itself only as `AirKeys-Zero/<version>`; like any download, GitHub sees your IP
  address. The
  models are the official Vosk small models of Alpha Cephei Inc., unchanged, under the Apache-2.0
  licence. AirKeys' code fixes their exact size and SHA-256, and those of every file inside, and
  refuses anything else. After that, nothing about the models is downloaded or checked again, and
  recognition never uses the network.
- **The models** are kept in `~/.local/share/airkeys-zero/models`, readable only by your user.
  Delete them from the Voice dictation menu.

How the speech process is isolated, and how the models and the speech library are checked:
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

**Privacy.** Apart from the one-time download of a voice dictation model that you ask for (see
[Voice privacy](#voice-privacy)), internet is only used to check the CardputerZero Store for a newer
AirKeys: it downloads the Store's public app list (about 0.3 MB) over HTTPS from the Store's servers (or its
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

Removing AirKeys keeps the voice dictation models you downloaded (58 MB for Spanish, 68 MB for
English), because packages never touch your home folder: delete them first in **Voice dictation** →
**Spanish model** / **English model** → Enter, or afterwards with `rm -r ~/.local/share/airkeys-zero`.
A paused HDMI desktop comes back as soon as AirKeys closes.

Removing AirKeys also stops its coexistence service, gives the radio chip its own WiFi/Bluetooth
coexistence values back (if the chip cannot take them at that moment, they come back when the
CardputerZero restarts) and deletes the service's files, including the *off* marker
`/etc/airkeys-zero/coex-off` if you had turned coexistence off.

## Documentation

- [Troubleshooting](docs/TROUBLESHOOTING.md): pairing (Windows and Linux), reconnecting, wrong
  symbols, the Bluetooth chip, WiFi/Bluetooth coexistence, updates, voice dictation, mouse drift,
  logs.
- [Contributing](CONTRIBUTING.md): development setup, testing on the device, releasing.
- [Security](SECURITY.md): pairing model, privileges, updates, voice dictation and how to report a
  vulnerability.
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
- `airkeys/voice.py` + `airkeys/dictation.py`: voice dictation, app side: the memory guard, the
  speech process and the typing, and the text rules (spoken commands, spaces and capitals). Dictated
  text goes to `airkeysd` as one message per batch of key reports, and `airkeysd` types them on the
  PC at a steady pace (12 ms per report), so no character is lost.
- `airkeys/voice_worker.py` + `airkeys/vosklib.py` + `airkeys-zero-voice`: the speech process. The
  app starts it only while dictation is on and talks to it in JSON lines. It records with PipeWire's
  `pw-record` and recognizes with the Vosk library shipped in the package
  (`/usr/lib/airkeys-zero/libvosk.so`, through ctypes). Nothing else loads that library.
- `airkeys/voicemodels.py`: downloads, checks and installs the speech models (sizes and SHA-256
  fixed in the code).
- `airkeys/desktop.py` + `airkeys-zero-desktop`: the HDMI desktop pause. The app runs the helper
  through sudo; it stops LightDM inside a temporary systemd unit, and systemd starts it again as soon
  as the app lets go.

## Build

```sh
python3 -m unittest discover -s tests     # tests (run anywhere)
bash scripts/fetch-vosk.sh                # .cache/vosk/libvosk.so, the pinned speech library (curl, python3)
bash scripts/build-deb.sh                 # dist/airkeys-zero_<version>_arm64.deb (needs dpkg-deb)
```

From Windows, `scripts/deploy.ps1` copies the source to the device, builds the package there and
installs it. GitHub Actions builds the `.deb` on every push.

## Licence

MIT. See [LICENSE](LICENSE).
