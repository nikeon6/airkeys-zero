# Changelog

All notable changes to AirKeys Zero. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/).

## [0.3.1] - Unreleased

### Fixed

- **The pairing screen stayed on the steps although the PC said it was connected.** It now follows
  the new device by itself: *Paired with …* and *Opening the keyboard…* as soon as it pairs, the
  main screen and *Connected to …* when it connects, and what to do when it paired but did not open
  the keyboard (a Windows keyboard driver can get stuck) or when an old pairing is in the way. The
  steps also say to remove AirKeys Zero from the PC's list first if it is already there. When the 3
  minutes end without a device, or Bluetooth ends the pairing earlier, AirKeys says so instead of
  going back to the menu in silence.
- **After pairing a PC, AirKeys went back to the phone (or PC) it had before.** A PC that paired but
  had not opened its keyboard channels was in no list: cancelling the pairing screen called the old
  device again, and nothing could forget the new one. Now a device is remembered as soon as it
  pairs, and from then on it is the one AirKeys calls.
- **There was no way to choose the device from AirKeys**: see *Devices* below.
- **Opening the menu with Ctrl+Alt+Esc while no PC was connected called the last PC.** Choosing to
  connect it there then hung up instead. Only a key press calls the PC now, not Ctrl, Alt, Shift or
  the Windows key alone.
- **On a system without a language set, the PC keyboard was always English (US)**, and symbols came
  out wrong on PCs with another one. The first time you pair a PC, after Windows or Linux, AirKeys
  now asks which keyboard it has (*Spanish (Spain)* or *English (US)*). It asks only once, and only
  if you have not changed any setting yet; Menu > PC keyboard changes it as before.

### Changed

- **The Bluetooth setup is no longer needed**: AirKeys' service now starts just before `bluetoothd`,
  and PCs get to AirKeys with nothing to accept or type, on Gh0st OS too (where its service is
  now also enabled by the installation). Installing or updating without the setup restarts
  Bluetooth once. If you did the setup, nothing changes; undoing it is now safe. It stays as the
  way out where the service could not start first. Classic Bluetooth keyboards, mice and gamepads
  of the CardputerZero itself keep working if they can be called; if one is paired and no PC with
  AirKeys yet, the app asks first, as before ([README](README.md#bluetooth-nothing-to-set-up)).
- **Menu > Connection is now Menu > Devices**, in the same place. With the row selected, the main
  menu's bottom line says which device is connected (*Connected to …*, in green) or being called.
  The page lists every device AirKeys remembers, the connected (or else last) one first, and then
  *Bluetooth setup* and *WiFi/BT coexistence*, as before. See
  [README](README.md#switch-between-devices).
  - **Enter** on a device connects to it and lets go of the current one, without touching either
    device's Bluetooth settings; on the one connected (or being called), Enter disconnects it. So
    Ctrl+Alt+Esc, ↓, Enter, Enter still disconnects the PC, or calls the last one.
  - **→** on a device opens its own page, with *Connect* or *Disconnect* and *Forget this device*.
    Any device can be forgotten now, not only the connected or last one. *Forget this device* goes
    back to the list, and reminds you to remove AirKeys Zero on a device that was not connected.
    These rows replace *Disconnect*, *Reconnect* and *Forget this PC*.
  - If the device you chose does not connect, AirKeys says why: it does not answer, it refused, or
    it is no longer paired.
- Messages too long for one line are shown in two.

## [0.3.0] - 2026-12-08

### Added

- **Voice dictation, offline, in Spanish or English.** Speak to the CardputerZero and AirKeys types
  it on the PC. The speech is recognized on the CardputerZero itself, with no internet: the audio
  never leaves the device and is never written to a file, and neither the audio nor the recognized
  text is ever logged. It is **off** until you choose a language in the menu's new **Voice
  dictation** page, on **Dictation** (*Off*, *Spanish* or *English*, independent of the screen's
  language). See [README](README.md#voice-dictation).
- **Two speech engines**, chosen in the Voice dictation menu's row **Voice engine**: *Accurate* (the
  default), with Moonshine Voice 0.1.6 and its tiny streaming models, and *Light*, with Vosk 0.3.45
  and its small models. On the CardputerZero, with one speaker's 135 Spanish words, *Accurate* got
  about 95 % of the words right and *Light* 85 to 90 %. *Accurate* keeps the four processor cores
  busy while you speak and needs a little more memory; *Light* needs about half of one core. The
  line below the row says so (*More accurate, but uses the whole processor* / *Lighter and faster,
  but makes more mistakes*). Changing it unloads a loaded model; the next dictation loads the other
  engine's model, and offers to download it first if it is not there. See
  [README](README.md#the-voice-engine-accurate-or-light).
- **Ctrl+Alt+V** (only while dictation is on; otherwise it reaches the PC as before): press it to
  start, and again to finish, however long you hold it (a chord that reads up and down again within
  about 0.3 seconds, as when the CardputerZero is tilted, is the same press). Dictation is a mode of
  the main screen:
  a red microphone in the header while the microphone is on (blue: model loaded; grey: dictation on,
  model not loaded), a status line with a level meter, the last phrase typed and the words being
  heard, and a line for notes and countdowns. Only finished phrases are typed. Other keys keep going
  to the PC, in order: while a phrase is on its way they wait for it (also while waiting for the
  desktop or the PC, when text the PC missed is being typed again, and after the dictation ended
  while that text is still being typed), and a key pressed while words
  are still being heard finishes that phrase first. Esc discards the unfinished phrase (or stops the
  typing); Ctrl+Alt+Esc, Ctrl+Alt+M and Ctrl+Alt+Q finish (or drop) first. A key still held as the
  dictation ends goes up on the PC when you let go of it, also back in mouse mode (no click or scroll).
  The Ctrl and Alt of the hotkey that finishes a dictation (and Shift or Win held with them) never
  reach the PC if words were showing as they went down, so letting go of them never sends a lone
  Alt, which on Windows opens the menu bar of the app in front; still held for another key, they go
  with it (Ctrl+C right after Ctrl+Alt+V works).
- **What gets typed**: spaces and capitals from what AirKeys typed last, `¿` and `¡` added in
  Spanish when the whole question or exclamation is in one phrase, `I` in English, numbers as words,
  no automatic period. *Accurate* writes its own punctuation and capitals: AirKeys removes its `.`
  `,` `;` `:` `!` `?` `¿` `¡` `…` (except between two digits, as in `9:30`) and the capital it puts
  at the start of each phrase, so that spoken commands stay the only punctuation; capitals inside a
  phrase (names) stay. Accents and `ñ` are typed with the Spanish (Spain) layout's own keys; with
  the US layout they are dropped (`á` → `a`) and the screen says so. Caps Lock on the PC is taken
  into account. With *Light*, a lone word the recognizer is unsure of (a click, a noise) is not
  typed; *Accurate* gives no per-word confidence, so with it a lone word is always typed.
- **Product names put right.** Both engines got *Cardputer* and *AirKeys* wrong in our tests
  (*Light* even wrote a rude word for *Cardputer*), and *M5Stack* is likely to come out split into
  words. A small table of the usual wrong forms
  (*carputer*, *card puter*, *carpulter*, *air keys*, *aire kiss*, *airkis*, *m5 stack*, *eme cinco
  stack*…) puts them right, whole words only, in both languages and with both engines, before
  spoken commands are looked for: on screen (also the words being heard and *Not typed: "…"*) and in
  what is typed. See [README](README.md#product-names).
- **Automatic microphone level**, in the speech process and for both engines. On the
  CardputerZero's microphone, speech peaked about 35 dB below full scale; a gain of 1 to 16 times,
  following the loudest sound of the last 2.5 seconds, now aims it at about half of full scale. It
  changes smoothly, is never raised on silence or faint noise, and never clips. In our tests it took
  *Accurate* from 12 to 7 wrong words in 135. The level meter shows the level after it, and the
  system's microphone volume is never changed. See [README](README.md#microphone-level).
- **Spoken commands**, on by default (menu: **Spoken commands**), in the dictation language:
  punctuation (*punto*, *coma*, *interrogación*…; *period*, *comma*, *question mark*…), quotes,
  parentheses and hyphens anywhere in a phrase; *nueva línea* / *new line*, *nuevo párrafo* / *new
  paragraph* and *punto y aparte*, which press Enter, only at the end of a phrase; and, said on their
  own, *borra eso* / *scratch that* (deletes the last dictated phrase, within 30 seconds and only if
  nothing was typed through AirKeys since), *borra palabra* / *delete word*, *borra letra* / *delete
  letter*, *deshacer eso* / *undo that* and *terminar dictado* / *stop dictation*. A command after an
  article (*el punto*, *a period*) or before *de* / *of* (*punto de vista*) is a word, and so is a
  one-word command after *este*, *that* and the like (*este punto*; but *what is this question mark*
  gives *What is this?*), and, with *Light*, any command that presses Enter, Backspace or Ctrl when
  the recognizer is not sure of every word (*Accurate* gives no per-word confidence: with it such a
  command always counts where it is allowed).
- **The Voice dictation menu** (the main menu's **Voice dictation** row opens it, always on
  *Dictation*): *Dictate now*, *Dictation*, *Voice engine*, *Spoken commands*, *Pause desktop*,
  *Also pause other apps*, a row for each model (the chosen engine's two, such as *Spanish model
  (Accurate)*, and the other engine's while they are installed, to download or delete them) and
  *How to dictate*.
- **Speech models, downloaded once and only when you confirm**: a screen names the model, its size
  and its licence (*The Spanish (Accurate) model: 27 MB, once.*, *From GitHub (AirKeys Zero) ·
  MIT.*) before Enter downloads it; then a progress screen (Esc cancels), errors with a retry, and
  *How to dictate* the first time. Each engine has its own model for each language, all from AirKeys
  Zero's own GitHub releases:
  - *Accurate*: `moonshine-tiny-streaming-es-26_08_24` and `moonshine-tiny-streaming-en-26_11_02`,
    Moonshine Voice's official tiny streaming models by Moonshine AI (Useful Sensors, Inc.), MIT,
    unchanged, zipped with their licence and a notice, from the release `voice-models-2`: 27 and
    39 MB to download, 31 and 44 MB installed.
  - *Light*: the official Vosk small models (`vosk-model-small-es-0.42`,
    `vosk-model-small-en-us-0.15`, Apache-2.0, Alpha Cephei Inc.), unchanged, from the release
    `voice-models-1`: 40 and 41 MB to download, 58 and 68 MB installed, with a narrower recognizer
    search than the model's own (half the decoding memory for the same accuracy in our tests).

  The zip's size and SHA-256 and every file's are pinned in the code, the unzip refuses anything
  but the pinned files, and the models go into `~/.local/share/airkeys-zero/models`, only readable
  by your user.
- **The speech process**, `/usr/lib/airkeys-zero/airkeys-zero-voice`: started by the app only while
  dictation is on, for the chosen engine, it records through PipeWire (`pw-record`), sets the
  microphone level and recognizes with that engine's library, shipped in the package. It loads the
  model on the first dictation (you can speak while it loads: 3.5 to 7 seconds with *Accurate*, 7 to
  10 with *Light*, in our tests), stays loaded 5 minutes after the last one, then exits and gives
  its memory back. *Accurate* recognizes in 1-second steps (up to 2 seconds of speech per step while
  it is behind, which costs less processor, back to 1 second once caught up) and finishes the last
  phrase as soon as you stop. Hardened: clean environment, a fixed command line built by the app
  (the engine, its own library and the model folder), lower CPU priority, no new privileges, not
  dumpable, no core dumps, and the first process the kernel kills if memory runs out. An app and a
  speech process of different versions or engines refuse to work together (*Restart AirKeys to
  dictate*).
- **Memory guard and HDMI desktop pause.** Each model needs its own free memory: about 140 MB
  (*Accurate*, Spanish), 175 MB (*Accurate*, English), 125 MB (*Light*, Spanish) or 150 MB (*Light*,
  English), more than is free while the CardputerZero's own HDMI desktop runs; with it running, the
  text came 7 to 11 seconds after the speech in our first tests, with it paused 2 to 4. New setting
  **Pause desktop**: *Always* (the default: the desktop is paused from the first dictation until
  AirKeys closes, announced with a message each time), *Ask* (only when memory is short) or *Never*.
  Before the first pause, a screen of its own (with *Ask*, the ask screen itself) asks what to
  pause: Enter, the desktop and the other apps' services below; D, the desktop only; Esc, nothing,
  and it asks again next time. Apps open on that desktop close. It is never paused with an HDMI
  screen or a VNC/RDP viewer connected. It stays paused while the model unloads and loads again,
  with no time limit, and comes back by itself when AirKeys exits or crashes, when *Pause desktop*
  is set to *Never*, when an HDMI screen is plugged in (the dictation running finishes first, typing
  what it heard), and if AirKeys stops responding for about 5 minutes (AirKeys sends the pause a
  sign of life every 30 seconds; the next dictation then pauses it again). *Esc* while it is pausing
  cancels the dictation, not the pause. When it comes back under a loaded model, the model stays
  only if it would also have loaded with the desktop running (counting what the desktop has already
  taken back only once); if not, the dictation running finishes, typing what it heard (one whose PC
  went away keeps what the PC missed for Enter), and then the model is unloaded (at once if it was
  still loading). Right after AirKeys starts (opened again just after closing, or after an update),
  the first dictation waits up to 15 seconds for the last pause to end before pausing again (also
  when LightDM is simply not running, which AirKeys cannot tell apart; never with *Never*); if the
  desktop is not back by then, that dictation loads the model without the pause, and the next one
  pauses the desktop with the model loaded. Without enough memory, dictation does not start (*Low
  memory for dictation*) instead of freezing the CardputerZero, and while the model is loaded
  AirKeys checks every 2 seconds and stops it when memory runs short. When the other engine's model
  would load with the memory there is, that screen says so (*Or try the Light engine in the menu.*);
  it never switches by itself.
- **Also pause other apps** (Voice dictation menu, *On* by default, but chosen on a screen before
  the first pause, *What pauses while you dictate?*, which says *other apps' services, which may
  not work until you exit* and points to their list in the README (*The list is in AirKeys'
  README.*), without naming them; with *Ask*, the *Pause the HDMI desktop?* screen asks it the first
  time, so there is never a second screen; never asked where nothing pauses: *Never*, an HDMI
  screen or a VNC/RDP viewer): with it on, the desktop pause
  also stops these services of other packages, if they are installed and running: RaspyJack
  (`raspyjack-webui`, then `raspyjack-device`; a task it is running stops), `caddy`, Desk Mode
  (`cz-desk-mode`) and `lldpd`,
  except one that other running services need (it would take them down with it). Dictation does
  not need them; together they gave up to about 12 MB more free memory and about 50 MB less swap in
  our measurements (memory, not processor time). They are only paused together with the HDMI
  desktop, never with *Never* (the row's second line then says *Only when Pause desktop is not
  Never*) or with an HDMI screen or a VNC/RDP viewer connected, and they come back by themselves
  with it, in all the same cases: systemd starts exactly those that were stopped again, in reverse
  order, with one retry; a dictation started while they are still coming back waits for them. The
  row's second line says *Other apps' services until you exit (see README)*, the messages become
  *HDMI desktop and other apps paused* / *resumed* when any of them was paused, and the *Pause the
  HDMI desktop?* screen says *other apps' services stop*. No screen names them: the README lists them,
  with what stops while each one is paused. AirKeys then waits up to 55 seconds for
  the pause. A service that fails to stop or start never stops dictation; AirKeys logs what
  systemctl said. See [README](README.md#also-pause-other-apps).
- **When recognition falls behind** your voice, the screen says so and dictation goes on: it
  catches up in the pauses between sentences. With *Accurate*: from 2.5 seconds behind, *Falling
  behind: pause a moment so it catches up*. With *Light*: from 1.5 seconds, *Slow: the Cardputer is
  short of memory*. Only at 24 seconds behind, well before the speech process would have to drop
  audio, does the dictation end, as with Ctrl+Alt+V: the microphone closes, what was already heard
  is still typed, and the model stays loaded (*It fell behind: try the Light engine*, or *Dictation
  stopped: low memory* with *Light*). A speech process seen to be slow gets longer to close the
  microphone after a stop (up to 8 seconds more), so what it holds is not lost to a kill. What you
  said while the model loaded is not counted while recognition catches up with it; if it does not
  catch up at all, the screen says so within about 15 seconds of the model being ready (25 with
  *Accurate*, whose longer steps while catching up make its delay vary more; for the same reason
  its microphone gets 1 second more to close after a stop or a cancel). See
  [README](README.md#when-recognition-falls-behind).
- **Memory and model numbers in the log**, so that a refusal or a slow start can be explained from
  the journal: each memory check before a model loads (free memory, free zram, swap on the SD card,
  memory pressure, the model's need, the verdict and whether pausing would help), why a model was
  not loaded, and once loaded its load time, size and peak size, the speech heard while it loaded,
  and the free memory when the load started; each dictation's end adds the size and peak size
  again. Numbers and fixed words only, never anything you said.
- **Trial settings for the device** (for developers; no menu sets them): a JSON file,
  `~/.config/airkeys-zero/voice-tuning.json`, read at each dictation start, can set *Accurate*'s
  step (`moonshine_step_s`, 1 to 3 seconds), its longest line (`moonshine_vad_max_s`: 8, 10 or 15
  seconds), ONNX Runtime on one thread (`moonshine_ort_single`), the speech process's scheduling
  (`worker_sched`: `batch` or `other`) and fewer memory arenas (`malloc_arena_2`). Each takes only
  those values and maps to a fixed flag; anything else is ignored and logged. A loaded model started
  with other settings is replaced. See [CONTRIBUTING.md](CONTRIBUTING.md#voice-dictation-trials).
- **If the PC disconnects while you dictate**, the microphone goes off and what the PC never got
  stays on screen: Enter reconnects, types it and listens again.
- **airkeysd types dictated text** for the app: a new message carries up to 500 key reports, and
  `airkeysd` sends one every 12 ms (slower while the link is busy, back to 12 ms after), so no
  character is lost: around 35 to 40 characters a second. It answers only the app that sent them,
  and stops at once when any other key, mouse or media report arrives, the PC disconnects or changes,
  or pairing starts. Its status now lists `"features": ["type"]`.

### Changed

- **The menu is grouped.** Ctrl+Alt+Esc now shows a short main menu: **Pair a new PC**, five groups
  (**Connection**, **Mouse**, **PC keyboard**, **Voice dictation** and **General**) and **Exit
  AirKeys**, with the alerts (*Update to X*, *AirKeys X is in the Store*, *Restart Bluetooth chip*)
  on top as before, only when there is something to do. Every row of 0.2.x is still there, with its
  name and values, inside its group: *Disconnect* or *Reconnect*, *Forget this PC*, *Bluetooth
  setup* and *WiFi/BT coexistence* in Connection; *Motion mouse*, *Sensitivity* and *Invert axes* in
  Mouse; *PC keyboard layout* in PC keyboard; *Language*, *PC system* and *Check for updates* in
  General. So the rows below **Pair a new PC** are no longer where 0.2.x had them. A group row shows
  no value, only **›**; the bottom line says what is inside, or what is wrong with Bluetooth. See
  [README](README.md#menu).
  - New row **Version** in General: the installed version. Enter checks for a newer one.
  - One rule for every row: **›** at the end opens a page (Enter or →), a **‹ value ›** changes with
    ←→ (or Enter), and on a row with no mark Enter does what the row, or the bottom line, says.
    Nothing on the main menu changes with ←→ any more: **Voice dictation** opens its page, where
    **Dictation** changes the language (its bottom line says when that language has no model yet:
    Esc, then Enter downloads it). The bottom line only offers ←→ on a row they change.
  - **Ctrl+Alt+Esc, Enter still pairs**: the menu always opens on **Pair a new PC**. Each page
    always opens on the same row (Connection on *Disconnect* or *Reconnect*, Voice dictation on
    *Dictation*), so for example Ctrl+Alt+Esc, ↓, Enter, Enter disconnects the PC, or calls the last
    one when none is connected.
  - **Disconnect** and **Reconnect** share Connection's first row: only the one that applies shows.
    The line below *Reconnect* and *Forget this PC* names the PC.
  - A page's header says where you are (*Menu › Mouse*), and a thin bar at the right edge shows
    that a list has more rows than fit. Esc goes back to the main menu, on that page's row.
  - Holding Esc for 3 s exits AirKeys from the main menu and every page, the Voice dictation page
    included, and so does **Ctrl+Alt+Q** (before, only in keyboard or mouse mode). A tap of Esc on
    that page now also acts on its release. Esc tapped with another key right after it
    (fast typing) goes back from a page and drops that key; on the main menu the menu closes and
    the key goes to the PC, as before.
  - A check for updates by hand that finds a newer AirKeys goes to **Update to X** (or **AirKeys X
    is in the Store**), on top of the main menu.
  - The texts that name a place in the menu say the new one: *Linux PC? Menu > General*, *You
    can change it later in Menu > General.* (when pairing) and *You can turn it off in Menu >
    Connection.* (the one-time coexistence screen).
  - Your settings are kept: nothing in `settings.json` is added, renamed or converted.
- **New icon**: the same blue key with the A, waves and pointer, plus a round red microphone badge on
  its top-left corner, so the launcher and the store show that AirKeys also types by voice.
- **New permission: microphone.** AirKeys now declares the microphone. It is only on while the
  red microphone shows at the top of the screen, and only while you dictate.
- **New network use, only when you ask**: the one-time download of a speech model, from AirKeys
  Zero's GitHub releases `voice-models-2` (*Accurate*) and `voice-models-1` (*Light*) (`github.com`,
  which redirects to `release-assets.githubusercontent.com`), over HTTPS, identified only as
  `AirKeys-Zero/<version>`. Nothing is downloaded until you press Enter on the download screen, and
  nothing about the models is checked or downloaded afterwards.
- **New root helper, `/usr/bin/airkeys-zero-desktop`**, which the app runs through sudo (no password
  on a stock CardputerZero) to pause the HDMI desktop: it stops LightDM inside a temporary systemd
  unit whose long-lived process is unprivileged, and systemd starts LightDM again when the pause
  ends, even if AirKeys is killed or stops responding: AirKeys runs `pause alive`, which has no time
  limit and ends when AirKeys' sign of life stops for 5 minutes (a pause run by hand, without
  `alive`, still lasts 2 hours at most). `pause extra`, used only with *Also pause other apps*,
  also stops the five services of its fixed list that are installed and running and that no other
  running service needs, and systemd starts exactly those again. Its worst misuse equals `sudo
  systemctl stop` of LightDM and those five services. It is not setuid, and no sudoers rule is
  shipped. Set **Pause desktop** to *Never* to keep it from
  running. See [SECURITY.md](SECURITY.md#the-desktop-pause).
- **The package is now `arm64`** (`airkeys-zero_0.3.0_arm64.deb`; before it was `all`), because it
  contains the native libraries of both speech engines:
  - Vosk 0.3.45's `libvosk.so` for aarch64, from Vosk's official PyPI wheel, with three SHA-256 pins
    checked at build time and one documented change (its unused dependency on `libatomic.so.1`
    removed, so no new package is needed);
  - Moonshine Voice 0.1.6's `libmoonshine.so` and the ONNX Runtime 1.23.2 library it needs
    (`libonnxruntime-ab8c4363.so.1`), unchanged, from Moonshine Voice's official PyPI wheel for
    aarch64, with the wheel's and both files' sizes and SHA-256 pinned and checked at build time
    (`scripts/fetch-moonshine.sh`; nothing else from the wheel is shipped). They are installed in
    `/usr/lib/airkeys-zero/moonshine/` and loaded only by absolute path.

  The package is about 11 MB to download and 38 MB installed. It now depends on `libc6 (>= 2.34)`
  and `libstdc++6 (>= 11)`, which Debian 13 already has, so updating from 0.2.x in AirKeys' own
  menu works as before, and no package is added or removed. See
  [SECURITY.md](SECURITY.md#the-speech-library).
- **Third-party licences** are in `/usr/share/doc/airkeys-zero/THIRD-PARTY-NOTICES`: Vosk, Kaldi and
  the libraries inside `libvosk.so`; Moonshine Voice (MIT, Useful Sensors, Inc. dba Moonshine AI)
  and ONNX Runtime (MIT, Microsoft), whose own complete third-party notices ship next to it as
  `onnxruntime-ThirdPartyNotices.txt.gz`; and the code built into `libmoonshine.so`: Eigen
  (MPL-2.0, with where its source is available), kaldi-native-fbank (Apache-2.0), kissfft
  (BSD-3-Clause), nlohmann/json (MIT) and utf8proc (MIT and the Unicode data licence).
- The menu has a new group, **Voice dictation** (see above). With dictation on, the main screen
  in keyboard mode shows *Ctrl+Alt+V dictate by voice* above its usual line (*Ctrl+Alt+M mouse ·
  Ctrl+Alt+Esc menu*, unchanged), and Ctrl+Alt+V no longer reaches the PC.
- No update check runs, and no update notice is shown, while you dictate or on the dictation
  screens.
- `~/.config/airkeys-zero/settings.json` keeps the dictation settings: `voice` (`off`, `es` or
  `en`), `voice_engine` (`moonshine` for *Accurate*, `vosk` for *Light*), `voice_cmds`, `voice_mem`
  and `voice_extra` (`on` by default, or `off`; set by the choice before the first pause), and
  `hints.json` records that choice (`pause_choice`).
- Uninstalling AirKeys keeps downloaded speech models in your home folder: delete them from the menu
  first, or with `rm -r ~/.local/share/airkeys-zero` (see [README](README.md#uninstall)).

### Fixed

- **The Sym key no longer shows "Unmapped key"** on the CardputerZero's screen. It is the keyboard's
  own switch to its symbol layer, so AirKeys now ignores it, as it does Fn; the symbol you type with
  it reaches the PC as before.
- **No lone Alt after a Ctrl+Alt hotkey (Ctrl+Alt+M, V or Esc) with the CardputerZero tilted.** If
  Alt read up and down after switching modes, starting or ending a dictation or closing the menu,
  with Ctrl still held or let go first, the PC got Alt pressed and let go on its own: on Windows that
  opens the menu bar of the app in front, and the next keys went there. Now the PC gets nothing of
  it, and Ctrl or Alt pressed again at once for a shortcut (Ctrl+V, Alt+Tab) still goes with its
  key, as Ctrl does with the wheel in mouse mode (Ctrl+wheel zooms).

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

[0.3.1]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.3.1
[0.3.0]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.3.0
[0.2.2]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.2.2
[0.2.1]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.2.1
[0.2.0]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.2.0
[0.1.1]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.1.1
[0.1.0]: https://github.com/nikeon6/airkeys-zero/releases/tag/v0.1.0
