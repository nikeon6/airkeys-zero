# Security

AirKeys Zero types on, and moves the mouse of, the PC it is paired with, it can install its own
updates as root, and with voice dictation on it records the microphone and can pause the
CardputerZero's desktop as root, so its security model matters.

## How it is protected

- **Pairing only on request.** AirKeys makes the CardputerZero discoverable as "AirKeys Zero" only
  while *Pair a new PC* is open in the app (3 minutes at most, enforced by BlueZ itself even if
  AirKeys stops).
- **Only AirKeys' own PCs receive keystrokes.** The keyboard channels accept only computers that
  paired through AirKeys' pairing mode (a list kept in `/var/lib/airkeys-zero/state.json`). Devices
  paired with the CardputerZero for other reasons (headphones, a phone using it as a speaker) are
  refused, even if trusted. A classic keyboard, mouse or gamepad of the CardputerZero itself that
  arrives there is refused too, and AirKeys asks Bluetooth to connect it instead. A device joins that
  list only while *Pair a new PC* is open: when it
  pairs (headphones and the like do not), or when it opens AirKeys' keyboard by itself. In one more
  case it is AirKeys that asks for the connection: a computer that was already paired with the
  CardputerZero, for example to use it as a speaker, and is connected to it at that moment. It joins
  only if it accepts; phones and other devices are never asked unless they pair in those 3 minutes.
  *Forget this device* (Menu > Devices, → on it) removes a PC from that list and from Bluetooth; if
  that PC is connected at that moment it is also told to drop its pairing (otherwise remove AirKeys
  Zero in the PC's Bluetooth settings too).
- **The system's Bluetooth settings are left alone.** Outside pairing mode AirKeys does not change
  whether the CardputerZero is pairable or visible for other uses.
- **Unprivileged service.** `airkeysd` runs as the `airkeys-zero` system user with only
  `CAP_NET_BIND_SERVICE` (to listen on the Bluetooth HID channels) and `CAP_NET_RAW` (to set the
  Bluetooth device class, to ask the PC for a faster poll rate with one HCI QoS command per
  connection, and to ask the Bluetooth chip for its version to tell whether it still answers: when
  Bluetooth becomes ready, every minute while a PC is connected, at most every 10 seconds while you
  type, and when something times out), under systemd sandboxing (`ProtectSystem=strict`,
  `NoNewPrivileges`). In pairing mode it also reads the Bluetooth chip events that tell how a
  pairing goes, and the chip's answers to commands; the event that carries the pairing key is not
  among them.
- **An old pairing can be replaced in pairing mode.** If a device that the CardputerZero still has
  as paired starts a new pairing there and is refused because of the old one, AirKeys removes the old
  one, so that the next try works. Bluetooth cannot tell whether it is the same device, but in
  pairing mode any device nearby may pair anyway: open it only when you need it. Very rarely, a device
  whose pairing was still good, but that asked for a safer one at that moment, has to be added again
  too. Nothing else removes a pairing, except *Forget this device* and a PC that drops AirKeys Zero
  while it is connected.
- **Who can send keystrokes.** The local socket `/run/airkeys-zero/hid.sock` is accessible only to
  members of the `input` group. Those users can already read the keyboard, so this does not widen
  access, but be aware that any process running as such a user can type on the paired PC (and change
  the system, Windows, Linux or Android, stored for it).
- **Network: only for updates and, when you ask, a speech model.** `airkeysd` has no network access
  at all: its service may open only local and Bluetooth sockets
  (`RestrictAddressFamilies=AF_UNIX AF_BLUETOOTH`). The screen app connects to the internet only to
  check the CardputerZero Store for a newer AirKeys and, when you choose to update, to download it
  (see [In-app updates](#in-app-updates)), and, only after you confirm it on the download screen, to
  download a voice dictation model once per language from AirKeys Zero's own GitHub release (see
  [The speech models](#the-speech-models)). Nothing you type or say, no account or device ID and
  nothing about your PC is sent. The automatic check can be turned off (Menu > General > **Check
  for updates** → *Off*); AirKeys then never connects to the internet by itself.
- **Voice dictation is off by default.** Turned on, speech is recognized on the CardputerZero by a
  separate, hardened process that only runs while dictation is on. The audio never leaves the
  device, and neither it nor the recognized text is written to a file or logged; the text only goes
  to the PC as keystrokes (see [Voice dictation](#voice-dictation)).
- **A second small service for WiFi/Bluetooth coexistence.** `airkeys-zero-coex` keeps the radio
  chip's coexistence setting on. It runs as the same unprivileged `airkeys-zero` user with only
  `CAP_NET_ADMIN`, may open only netlink and local sockets (no IP network), and its code only reads
  and sets three coexistence values of the CardputerZero's own WiFi chip (the capability itself
  allows more network configuration; see [WiFi/Bluetooth coexistence](#wifibluetooth-coexistence)).

## In-app updates

Apart from the voice dictation models you ask for (see [The speech models](#the-speech-models)),
internet is only used to check the CardputerZero Store for a newer AirKeys: it downloads the Store's
public app list (about 0.3 MB) over HTTPS from the Store's servers (or its China mirror), at most
once a day while AirKeys is open (a check that fails is tried again an hour later), or when you
check by hand. When you choose to update, it reads the app list again, downloads the new AirKeys
package from the Store's official release files (on GitHub, or its China mirror) and checks it
before installing. Nothing you type, no account or device ID, and nothing about your PC is sent. You
can turn the check off in Menu > General, and the code is open.

### What is downloaded, and from where

- HTTPS only, from addresses fixed in the code (never taken from the settings or the environment):
  - the Store's catalog, `https://cardputer.cc/generated/registry.json`;
  - its China mirror,
    `https://cardputer-zero-repo.oss-cn-shenzhen.aliyuncs.com/packages/cn/registry.json`, tried
    first when the system's time zone is one of the Store's China zones, otherwise only if the first
    one fails.
- The Store app reads its default catalog through `https://cardputerzero.github.io/generated/registry.json`,
  which currently redirects to plain HTTP. AirKeys asks `cardputer.cc` over HTTPS directly and
  refuses any redirect to an address that is not HTTPS (and more than 3 redirects). Certificates are
  checked against the system's CA certificates. Sizes are capped (16 MB for the unpacked catalog,
  50 MB for a package).
- Requests carry no cookie, account or device identifier; the only header that says anything about
  the device is `User-Agent: AirKeys-Zero/<version>`. As with any download, the servers see the
  device's IP address. Proxy settings from the environment are not used.
- `~/.config/airkeys-zero/update.json` keeps only times and versions: the last successful check and
  the last attempt, the version on offer (with its download address, size and SHA-256), a newer
  version only the Store app may install, the version already announced, the versions rejected,
  and an update in progress.

### Which version is offered

- Only a catalog entry for the package `airkeys-zero` with share code `AIRK`, review status
  `approved` and type `deb` counts.
- Its download address must be exactly one of the Store's own release addresses for that version,
  where `<arch>` is `all` or `arm64` (the package's architecture; nothing else is accepted):
  - `https://github.com/CardputerZero/packages/releases/download/apt-pool/airkeys-zero_<version>_<arch>.deb`
  - `https://cardputer-zero-repo.oss-cn-shenzhen.aliyuncs.com/packages/pool/main/airkeys-zero/airkeys-zero_<version>_<arch>.deb`

  Only the Store's release pipeline publishes files there. An entry that points anywhere else is
  never installed, so a forged catalog entry cannot point root at somebody else's package. (GitHub
  writes a `~` in a version as `.` in file names; that spelling of the same address counts too.)
  If such an entry is otherwise an approved, newer AirKeys release (for example after the Store
  moved its files), AirKeys only says that this version is in the Store and points to the Store
  app: its address is never downloaded and its version never reaches sudo. The same goes for a
  newer release whose size or checksums AirKeys does not accept, or whose download already failed
  its checks.
- The version must match a strict pattern (numbers and dots with an optional short suffix, no epoch,
  no `/`, at most 20 characters) before it is shown, compared or passed to sudo, and it must be newer
  than the installed one by dpkg's rules. A version whose download fails its checksum or package
  checks is never offered again (a download that fails or has the wrong size can be tried again).

### What runs as root

Choosing **Update to X** runs one command as root, through sudo:

```
sudo /usr/bin/airkeys-zero-update install <version>
```

Nothing else is passed: the helper does all the work itself and reads nothing a user can write (no
file in your home, no environment variable, no argument but the version). It:

1. runs as `/usr/bin/python3 -IB` with an emptied environment (a fixed `PATH`, `LC_ALL=C`), imports
   only Python's standard library and root-owned `/usr/lib/airkeys-zero`, and writes no bytecode;
2. refuses to run unless it is root and the arguments are exactly `install <version>`, and allows
   one run at a time (a lock in `/run`);
3. checks that the version is newer than the installed one (`dpkg --compare-versions`), then fetches
   the Store's catalog itself, with the same addresses and rules as above, and requires that it
   offers exactly this version at one of the pinned addresses; for an `arm64` one it also requires
   `dpkg --print-architecture` to say `arm64` (if dpkg cannot say, nothing is installed);
4. downloads the package over HTTPS into `/run/airkeys-zero-update/`, a directory only root can use
   (created with mode 0700, refused if it is a symlink or belongs to someone else; files created with
   `O_EXCL|O_NOFOLLOW`), and checks its size, SHA-256 and MD5 against the catalog, then its
   `Package`, `Version` and `Architecture` fields (`airkeys-zero`, the version, and the
   architecture in its address: `all` or `arm64`). If the download itself fails, it reads the other
   catalog and takes the same release (same version, architecture, size and SHA-256) from that
   catalog's pinned address, with the same checks;
5. checks the versions again and installs it. It first takes the package system's lock itself, as
   apt-get does (waiting up to 2 minutes for another package manager), and decides while holding it.
   If every package it depends on is already installed (`dpkg-query`, versions compared as dpkg
   does), nothing installed matches its `Conflicts` or `Breaks`, and no installed package's own
   `Breaks` or `Conflicts` matches the new version, with `dpkg --install` alone (non-interactive,
   keeping existing configuration files); otherwise, or if anything about that cannot be read, it
   lets the lock go and uses `apt-get install` (non-interactive, without recommended packages;
   apt-get refuses downgrades, and `--no-remove` makes it fail rather than remove any other
   package), and `dpkg --install` if apt-get is missing. Nothing is fixed up automatically
   afterwards: if dpkg leaves the package unconfigured, the update fails and says so;
6. cannot be cut in half by closing AirKeys, sudo or the launcher: during the installation the
   helper ignores SIGHUP, SIGINT, SIGTERM, SIGQUIT and SIGPIPE, and apt-get (or dpkg) runs in its
   own session (so it gets none of the signals meant for the app's group) with `/dev/null` as input
   and an output the helper always drains; the helper waits for the installer itself, even if
   something it started keeps that output open. A signal sent to apt-get, dpkg or a maintainer script directly
   (for example Ctrl+C in a terminal) can still interrupt them, as with any Debian install, and so
   can a systemd stop of the launcher's whole unit that ends in SIGKILL after its stop timeout;
7. deletes the download and exits with a status that AirKeys turns into a message (see
   [Troubleshooting](docs/TROUBLESHOOTING.md#the-update-stops-with-an-error)).

As with any package, the new version's maintainer scripts run as root while it is installed.

### What you trust

The package installed is the same file the Store app would install. You trust the CardputerZero
Store's review and release pipeline, and its HTTPS servers (cardputer.cc, GitHub and the China
mirror), as when you install from the Store app, without the Store's plain-HTTP step. AirKeys
releases are not separately signed by their author: if the Store's publishing accounts or release
pipeline were compromised, a malicious "update" could be offered, as for any app in the Store.
Nothing is installed until you choose **Update to X**.

### sudo and your password

The same pattern as the Bluetooth setup (`airkeys-zero-bluetooth`):

1. AirKeys first runs `sudo -n …` with no input. That works only if your sudo setup needs no
   password for you. On a stock CardputerZero it does not: the image's setup wizard lets your user
   run any command with sudo without a password, so AirKeys never asks for one there.
2. Only if sudo answers that a password is required does AirKeys show its password screen. It then
   runs `sudo -S -k -p "" …` and writes the password to sudo's standard input.

- The password is never shown, logged, stored, put on a command line or in the environment, and
  `-k` makes sudo neither use nor keep cached credentials. After three wrong passwords AirKeys stops
  asking.
- sudo gets only `PATH` and `LC_ALL=C` as its environment.
- Until the helper prints its first line, AirKeys can still cancel (Esc) and gives up on a sudo that
  does not answer within 90 seconds. After that it never stops the helper.

### No passwordless rules for AirKeys' helpers

Do not add sudoers rules that let AirKeys' helpers run without a password (`NOPASSWD`), above all
`airkeys-zero-update` (and `airkeys-zero-desktop`, with which any program running as your user could
stop the HDMI desktop and the five services of [the extra set](#also-pause-other-apps) whenever it
likes). It only installs the Store's official, newer AirKeys, but with such a rule any
program running as your user could start a root installation whenever it likes, and any bug in the
helper would become a way to root. Type your password when AirKeys asks, or keep your system's
normal sudo setup. AirKeys itself ships no sudoers rule, no setuid or setgid file, no polkit rule and
nothing in `/etc` (the only files it writes there are the ones you ask for: the Bluetooth setup's
drop-in, and the marker that keeps WiFi/Bluetooth coexistence off). (If your user can already run
every command with sudo without a password, as on a stock CardputerZero, AirKeys asks for nothing:
any program running as you can become root anyway, and a rule just for AirKeys' helpers adds
nothing.)

## Voice dictation

Voice dictation (0.3.0) is off until the user picks a language in the menu. While it is off there is
no speech process, no model in memory and no recording, and nothing below runs. Turned on, it adds
three things: a speech process that records the microphone, a one-time download of a speech model
per language, and an optional pause of the CardputerZero's HDMI desktop (and, if you choose so
before the first pause, of five background services of other apps) that runs a root helper.

### The speech process

`/usr/lib/airkeys-zero/airkeys-zero-voice` (`airkeys/voice_worker.py`) is the only process that
records audio or loads a speech library. The app starts it only while dictation is on, from its
own main thread, as the same user as the app (never root), in the app's process group, with only
standard input, output and error open, and a fixed command line:

```
airkeys-zero-voice --model <model folder> --lib <the engine's library> [--listen] --idle 300 --proto 1 --engine moonshine|vosk
```

Only the engine and the model folder vary. The engine is the *Voice engine* setting, and with it the
library: `moonshine` (*Accurate*) loads `/usr/lib/airkeys-zero/moonshine/libmoonshine.so`, `vosk`
(*Light*) loads `/usr/lib/airkeys-zero/libvosk.so` (`airkeys/voice.py`). The model folder comes from
`airkeys/voicemodels.py`. Neither ever comes from the user.

For trials on the device only, a JSON file the user writes by hand, `voice-tuning.json` in
AirKeys' config folder (no menu writes it), can add fixed flags: `--step 1.0`-`3.0` (Moonshine's
pass), `--vad-max 8|10|15` (Moonshine's longest line), `--ort-single` (ONNX Runtime on one thread,
through the fixed variable `MOONSHINE_ORT_SINGLE_THREAD=1` that the process sets itself) and
`--sched other` (`SCHED_OTHER` instead of `SCHED_BATCH`, nice 10 either way), and the fixed
variable `MALLOC_ARENA_MAX=2` in its environment. Each key of the file takes only values from a
fixed list (or, for the pass, a number in that range, rounded); anything else is ignored and the
log says so with fixed words, never with what the file held. Each flag is chosen in the app's code
from that value, and the process checks it again against the same list: nothing from the file
reaches the command line or the environment as it was written.

- **Environment.** It runs as `/usr/bin/python3 -IB` (no `PYTHON*` variables, no user site
  directory, no bytecode written). The launcher empties the environment and keeps only
  `XDG_RUNTIME_DIR` and `HOME` (when they are absolute paths), which `pw-record` needs to find the
  user's PipeWire, and sets `PATH=/usr/bin:/bin` and `LC_ALL=C.UTF-8`. No library path or locale
  setting of the caller reaches the speech libraries or the recorder. (The app passes it only
  `PATH`, `XDG_RUNTIME_DIR`, `HOME` and, for the trial above, `MALLOC_ARENA_MAX=2`, which glibc
  reads as the process starts.)
- **Hardening at start-up** (each step best effort): `PR_SET_PDEATHSIG` (it gets SIGTERM if the app
  dies, and exits at once if the app is already gone), `PR_SET_NO_NEW_PRIVS` (neither it nor the
  recorder can gain privileges, for example through sudo), no core dumps (`RLIMIT_CORE` 0, inherited
  by the recorder), `PR_SET_DUMPABLE` 0 (no same-user ptrace, and its `/proc` files belong to root,
  so another program of yours cannot read its memory, where the audio is), nice 10 with
  `SCHED_BATCH` (`SCHED_OTHER` only for the trial above), and `oom_score_adj` 1000, so when memory
  runs out the kernel kills it first, before the app, `airkeysd` or APPLaunch.
- **Its protocol.** Commands on standard input are exactly one JSON object `{"cmd": X}` per line,
  at most 4096 bytes, with X one of `listen`, `stop`, `cancel`, `flush` and `quit`; anything else is
  answered with a protocol error and ignored. Its events go to standard output as JSON lines. The
  app caps each event line at 64 KiB and checks the first event (`hello`) for the protocol, the
  AirKeys version and the engine it asked for; anything malformed or mismatched kills the process,
  and the offending line is never logged.
- **What it reads.** Only the model folder (pinned files that carry AirKeys' marker; the app starts
  the process only if `installed()` finds them) and the audio from its own recorder. It loads the
  engine's library only from that absolute path: libvosk with `RTLD_NOW | RTLD_LOCAL`; for Moonshine,
  first the ONNX Runtime next to it (`libonnxruntime-ab8c4363.so.1`, `RTLD_NOW | RTLD_GLOBAL`), then
  `libmoonshine.so` (`RTLD_NOW | RTLD_LOCAL`), both by absolute path, so no library search path is
  ever used. It refuses a library that is not a regular file, is writable by group or others, or
  belongs to anyone but root or the user. In a sandbox whose user namespace does not have root
  (Gh0st OS), where every other owner shows as the same id, it takes such a library only from
  `/usr/lib/airkeys-zero`, through no link, and only if neither the user nor others can write to it or
  to any folder above it (`airkeys/libcheck.py`).
- **Lifetime.** It exits on `quit`, when its standard input closes (the app exited, crashed or
  re-executed after an update: the app's pipes are close-on-exec), 300 seconds after the last
  dictation, and when the app dies. The app sends `quit` when dictation is turned off, the language
  changes or an update starts, then SIGTERM after 2 seconds and SIGKILL 0.5 seconds later; on exit it
  closes standard input, sends SIGTERM and SIGKILL 0.5 seconds later. If the microphone has not
  closed 2 seconds after the app cancelled a dictation, the app kills the process. After a stop
  (which still types what was heard) it waits longer for a process it saw to be slow (its longest
  recognition pass beyond a normal one, at most 8 seconds more), and logs that.
- **What is not isolated (yet).** The speech process is not in a systemd sandbox: it has no network
  restriction of its own and could open sockets like any program of your user. Its code never does
  (the only socket it creates is a local `socketpair` to wake itself up), and the only data it
  handles from outside is the pinned model files and the microphone's audio. A sandbox with no
  network and no swap is planned for a later version.

### The microphone, and what is kept

- The recorder is `/usr/bin/pw-record --rate 16000 --channels 1 --format s16 --raw -`, a fixed
  command line run without a shell, started by the speech process on `listen` and stopped on `stop`
  or `cancel`, on any error, and when the process ends (it is killed with the process). If it gives
  no audio for 3 seconds, or exits, dictation stops with *Microphone unavailable*. AirKeys never
  changes mixer or PipeWire volumes, and has no other way to record (no ALSA fallback).
- The app shows a red microphone in the header from the moment the recorder starts until the speech
  process reports it gone (`mic_closed`), also while the model loads, and keeps the screen lit
  meanwhile. AirKeys opens the microphone only while a PC is connected. Other software on the
  CardputerZero can use the microphone on its own; AirKeys cannot tell, and does not claim to be its
  only user.
- The audio goes from the recorder's pipe (1 MiB, about 32 seconds) into the speech process's memory
  and the recognizer, and nowhere else: it is never written to a file, logged or sent. The
  recognized text goes from the speech process to the app over its standard output, and from the app
  only to `airkeysd`, as key reports for the PC. The app keeps the last phrase, the words being heard
  and text the PC did not get (at most 60 seconds) in memory, for the screen and to type it again;
  nothing of it is written to disk.
- Logs never carry audio or recognized text: the speech process's error messages and exit codes are
  fixed texts, and the app logs only error codes and, when the process fails, the last 4 KiB of its
  standard error (the speech engine's own messages, with its informational lines turned off). Unit
  tests check that no recognized text reaches a log.
- **Swap.** Like any program's memory, the speech process's pages (and so pieces of audio) can be
  moved to swap under memory pressure: to zram, which is in memory, or to a swap file on the SD card
  if the system has one. AirKeys stops dictation and unloads the model when swap on the SD card grows
  by 16 MiB while it runs, but it cannot keep pages from reaching it. A file-backed swap keeps
  whatever was written there until it is overwritten.

### The speech models

Each model is downloaded at most once, only after the user presses Enter on a screen that names its
size, its source and its licence, by the screen app (never `airkeysd` or a root process):

| Model | Address | Size (bytes) | SHA-256 |
| --- | --- | --- | --- |
| Spanish, *Accurate* | `https://github.com/nikeon6/airkeys-zero/releases/download/voice-models-2/moonshine-tiny-streaming-es-26_08_24.zip` | 27086851 | `53d83aea6b64bd0ca6b8cabfb98adf0a0c3d18ed133800c7d2189954a2830a7f` |
| English, *Accurate* | `https://github.com/nikeon6/airkeys-zero/releases/download/voice-models-2/moonshine-tiny-streaming-en-26_11_02.zip` | 38858938 | `b7004c0adc372005643888939e2afbb120bc114e6809e1e0ed402c3d0891d146` |
| Spanish, *Light* | `https://github.com/nikeon6/airkeys-zero/releases/download/voice-models-1/vosk-model-small-es-0.42.zip` | 39817833 | `09b239888f633ef2f0b4e09736e3d9936acfd810bc65d53fad45261762c6511f` |
| English, *Light* | `https://github.com/nikeon6/airkeys-zero/releases/download/voice-models-1/vosk-model-small-en-us-0.15.zip` | 41205931 | `30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498` |

The *Accurate* models are Moonshine AI's Tiny streaming models (MIT): each zip holds the model's
files exactly as Moonshine AI serves them, plus the licence text and a notice, in one top folder. The
*Light* models are the official Vosk small models of Alpha Cephei Inc., unchanged (Apache-2.0; the
release also carries the licence text and a notice). Both are published on AirKeys Zero's own GitHub
releases so the download comes from the same project as the code.

- **Transport.** HTTPS only (there is no handler for `http://`, `file://` or anything else),
  certificates checked against the system's CA certificates, at most 3 redirects and only to
  `github.com`, `release-assets.githubusercontent.com` or `objects.githubusercontent.com` on port
  443. Proxy settings from the environment are not used. The request carries no cookie or identifier;
  its only header that says anything about the device is `User-Agent: AirKeys-Zero/<version>`. As
  with any download, GitHub sees the device's IP address. A download stops at the first byte past the
  pinned size, and after an hour in any case.
- **Checks before anything is unpacked.** The free space is checked first. The zip goes into a new
  `O_EXCL` file with mode 0600 in the models folder, and must have exactly the pinned size and
  SHA-256. Then every entry is checked before any is written: only the pinned names inside the
  model's own top folder, no absolute paths, `..`, backslashes, colons or NUL bytes, no symlinks,
  devices or other special files, no encryption, only stored or deflated data, at most 64 entries,
  each with its pinned size.
- **Unpacking.** Into a private temporary folder (mode 0700) next to the final one; each file is
  hashed as it is written and must match its pinned size and SHA-256 (a zip bomb stops at the first
  byte past the pinned size). For a *Light* (Vosk) model, `conf/model.conf` is then rewritten with
  a narrower search (`--max-active=700 --beam=8.0 --lattice-beam=2.0`, keeping the model's own
  endpoint rules), and the result is pinned too; an *Accurate* model is kept exactly as pinned. A
  marker file is written last, the folder is renamed into place in one step, and the zip is
  deleted. A model folder is therefore complete or absent.
- **On disk.** `$XDG_DATA_HOME/airkeys-zero/models/<name>` (`~/.local/share/airkeys-zero/models`
  by default), folders 0700 and files 0600: only your user reads them. Before starting the speech
  process the app checks the marker and that every pinned file is a regular file of its pinned size
  (the hashes are checked at install only). Deleting a model from the menu removes that folder
  (never what a symlink points to). Removing the package keeps the models: packages never touch home
  folders.
- Nothing about the models is checked or downloaded afterwards, and nothing native is ever
  downloaded at run time.

### The speech library

`/usr/lib/airkeys-zero/libvosk.so` (0644, root) is Vosk 0.3.45's library for aarch64, built by its
authors, shipped in AirKeys' package and loaded only by the speech process (`airkeys/vosklib.py`, a
small ctypes binding with explicit argument and return types for every function; a unit test checks
that nothing else imports it). Its bytes are pinned three times by `scripts/fetch-vosk.sh` at build
time, and any mismatch stops the build:

1. the official wheel from PyPI,
   `https://files.pythonhosted.org/packages/a4/23/3130a69fa0bf4f5566a52e415c18cd854bf561547bb6505666a6eb1bb625/vosk-0.3.45-py3-none-manylinux2014_aarch64.whl`
   (2368543 bytes), SHA-256 `54efb47dd890e544e9e20f0316413acec7f8680d04ec095c6140ab4e70262704`
   (or Vosk's GitHub release zip `vosk-linux-aarch64-0.3.45.zip`, SHA-256
   `45e95d37755deb07568e79497d7feba8c03aee5a9e071df29961aa023fd94541`, which holds the same
   library);
2. the library inside it, `vosk/libvosk.so`, SHA-256
   `0e9df29f060a93cf3df3263a4d3635e1b75688a5fd84e86ade1599372e3c9597`;
3. the library after one change: its `DT_NEEDED` entry for `libatomic.so.1` is removed (the library
   uses none of its symbols), which is what `patchelf --remove-needed libatomic.so.1` (0.18.0) does,
   byte for byte; only the dynamic section's later entries move up one slot. Result: SHA-256
   `a860aee40b01d5680cbad8736c1f4b2e015034b4dd318c4c6f14d0ce95bce502`. That way the package does not
   need `libatomic1`.

After that the library reaches the device through the Store's own pipeline, like the rest of the
package (the Store's catalog checksums and dpkg's). What you trust: Vosk's authors' 2022 build (there
is no newer upstream build and no PyPI attestation for it), and the libraries it contains (Kaldi,
OpenFst, OpenBLAS, CLAPACK; their licences are in `/usr/share/doc/airkeys-zero/THIRD-PARTY-NOTICES`).
It only ever processes the pinned model files and the microphone's audio, inside the speech
process.

`/usr/lib/airkeys-zero/moonshine/libmoonshine.so` and `libonnxruntime-ab8c4363.so.1` next to it
(both 0644, root) are Moonshine Voice 0.1.6's C library and the ONNX Runtime 1.23.2 it was built
against, both byte for byte as in the official wheel. Only the speech process loads them
(`airkeys/moonshinelib.py`, a ctypes binding with explicit argument and return types for every
function, which also checks its struct sizes and the library's header version; a unit test checks
that nothing else imports it), with the options that would keep a copy of the audio, identify
speakers, time words or log the recognized text all off. Their bytes are pinned by
`scripts/fetch-moonshine.sh` at build time, and any mismatch stops the build:

1. the official wheel from PyPI,
   `https://files.pythonhosted.org/packages/83/88/c2088ad66599aa81db816a4c0f1d25d00d40d1d9781c76a132990a86bedd/moonshine_voice-0.1.6-py3-none-manylinux_2_34_aarch64.whl`
   (18744603 bytes), SHA-256 `41bfd82ca61f1878e4681c25cf1a6c8f2692a14c2ca88a6840ffa00c452891fe`;
2. `moonshine_voice/libmoonshine.so` inside it (12377585 bytes), SHA-256
   `f87ab5b01ffaa94cbd409bff96265024a44b8b4742e493ae43c8927ee7b17dff`;
3. `moonshine_voice.libs/libonnxruntime-ab8c4363.so.1` inside it (18764337 bytes), SHA-256
   `29f74af77fb522994054ad6c4f5094997d8e6dd3ca2968eb5586f4bee25ccff4`.

Only those two files are read from the wheel; its Python code is never run or shipped. What you
trust: Moonshine AI's build, and the code built into it (ONNX Runtime, Eigen, kaldi-native-fbank,
kissfft, nlohmann/json, utf8proc; their licences are in `THIRD-PARTY-NOTICES` and
`onnxruntime-ThirdPartyNotices.txt.gz` in the same folder). It too only ever processes the pinned
model files and the microphone's audio, inside the speech process.

### Typing the text

Dictated text reaches the PC like any other key: as keyboard reports through `airkeysd`.

- The app turns each phrase into reports itself: a press and a release per character, with only
  Shift and, on the Spanish layout, AltGr as modifiers. Text never carries Ctrl, Alt or GUI, so no
  recognized word can become a shortcut. Line breaks or control characters in what the recognizer
  returns are dropped: only the spoken commands that end a phrase (*new line*, *nueva línea*…)
  press Enter, and only the editing commands send Backspace, Ctrl+Backspace or Ctrl+Z.
- The app sends them to `airkeysd` over its existing socket in batches of at most 500 reports
  (`T` messages), and `airkeysd` sends one report every 12 ms (slower while the link is busy), so
  none is lost. It answers only the app that sent the batch, with how it ended.
- Typing stops at once on Esc (keys still down are released), when any client sends another key,
  mouse or media report or a batch of its own, when the sending app disconnects, the PC disconnects or another PC
  connects, pairing mode starts, or the Bluetooth chip is found stuck. Nothing is typed when no PC is
  connected, and a batch never pages a PC.
- `airkeysd`'s permissions do not change: the same socket, the same group (`input`), the same
  capabilities, no network.

### The desktop pause

The speech model needs more memory than the CardputerZero has free while its own HDMI desktop
(LightDM and its automatic session) runs, so the app can pause that desktop for dictation, from the
first dictation until AirKeys closes. The *Pause desktop* setting is *Always* by default: the app
says so at each pause; *Ask* and *Never* are the alternatives. It never pauses while an HDMI screen
or a VNC/RDP viewer is connected. A second setting, *Also pause other apps*, adds five background
services of other packages to that pause (see [Also pause other apps](#also-pause-other-apps)); it
never pauses them without the desktop. It is on by default, but never without consent: before the
first pause (and only where a pause would really start), the app asks once on a screen of its own
(with *Ask*, on the ask screen itself) whether to pause the desktop and those services, or only the
desktop. The screen calls them other apps' services (on its own screen: that they may not work
until you exit), says that all of it comes back when AirKeys closes, and points to their list in
AirKeys' README, which names each one and says what stops while it is paused (a task RaspyJack is
running, for one). Esc there pauses nothing and records nothing. The answer is kept as the
setting, which the menu changes.

#### What runs as root

The app runs one command through sudo, with the same pattern as the Bluetooth setup and the updater
(`sudo -n` first; the password screen only if sudo needs a password, then `sudo -S -k -p ""` with the
password as the first line of standard input):

```
sudo /usr/bin/airkeys-zero-desktop pause alive
sudo /usr/bin/airkeys-zero-desktop pause extra alive    # with "Also pause other apps" on
```

`/usr/bin/airkeys-zero-desktop` is a short POSIX shell script (0755 root, not setuid). It takes
exactly one argument, `pause`, `resume`, `status` or the internal `hold`, or these fixed words
after it: `pause extra`, `pause alive`, `pause extra alive` and the internal `hold alive`; anything
else is refused before anything runs. `extra` is a fixed word that picks a second fixed list of
units in the script, never a unit name; `alive` swaps the pause's time limit for AirKeys' sign of
life (see [How the desktop comes back](#how-the-desktop-comes-back)). The script sets a fixed
`PATH` and never puts anything the caller passes into a command. Run by hand, `sudo
airkeys-zero-desktop pause` works as before: the desktop stays paused until that command's input
ends (Ctrl+D) or the unit is stopped, and at most 2 hours (`RuntimeMaxSec=7200`, only for a pause
without `alive`).

- `pause` takes a lock (`/run/airkeys-zero-desktop.lock`, in root-only `/run`) while it checks that
  it is root, that the display manager is `lightdm.service` and running, that no HDMI connector's
  status reads `connected`, and that no pause is running. Then it runs, with only constants:

  ```
  systemd-run --quiet --wait --pipe --collect --unit=airkeys-zero-desktop-pause.service \
      --description="AirKeys Zero: desktop paused for voice dictation" \
      -p TimeoutStartSec=20 -p OOMScoreAdjust=-900 \
      -p DynamicUser=yes -p NoNewPrivileges=yes -p PrivateNetwork=yes \
      -p ProtectSystem=strict -p ProtectHome=yes -p CapabilityBoundingSet= \
      -p ExecStartPre='+/usr/bin/systemctl stop lightdm.service' \
      -p ExecStopPost='-+/usr/bin/systemctl reset-failed lightdm.service' \
      -p ExecStopPost='-+/usr/bin/systemctl --no-block start lightdm.service' \
      /usr/bin/airkeys-zero-desktop hold alive
  ```

  (Without `alive`, as by hand: `-p RuntimeMaxSec=7200` more, and `hold` alone.)

  The units a pause may stop are one fixed list in the script (today only `lightdm.service`), and
  only those that are running are stopped and started again. The lock is waited for at most 5
  seconds and the stop at most 20 (a stop that hangs fails the unit, and LightDM is started again):
  both end within the 30 seconds AirKeys gives a pause to start, so AirKeys always learns how it
  ended. `pause extra` adds the lines described in [Also pause other apps](#also-pause-other-apps).
- Only the `systemctl` calls marked `+` run as root (the helper's own checks before them run as root
  too, through sudo). The unit's long-lived process (`hold`, which
  prints `paused` and then only reads its standard input until it closes, or with `alive` one byte
  at a time through coreutils' `timeout` and `head`) runs as a throwaway unprivileged user, with no
  capabilities, no network and a read-only system. `hold` refuses to run outside that unit's own
  control group.
- `resume` stops only that unit (also while it is already ending: it then returns once the
  restarts are done); `status` needs no root and prints one word.
- The script ships no sudoers or polkit rule and writes nothing to disk; LightDM (like any unit of
  the extra set) is never disabled or masked.

#### Also pause other apps

With *Also pause other apps* on, the app runs `pause extra alive`: the same checks and the same
LightDM pause as above, and on top of it these services of other packages, which dictation does not
need. Together they gave up to about 12 MB more free memory (and about 50 MB less swap), measured on
a CardputerZero with the desktop paused and before the model loaded, if they are installed and
running (that measurement also stopped gpsd, rpcbind and nfs-blkmap, which hold at most about 1 MB
of their own each); the processor time they use was too small to measure. The list is fixed in the
script (`EXTRA_UNITS`), in this order:

| Unit | What it is | While it is paused |
| --- | --- | --- |
| `raspyjack-webui.service` | RaspyJack's web interface | RaspyJack's web page does not open. Stopped first, before the service it works with. |
| `raspyjack-device.service` | RaspyJack's background service | RaspyJack does nothing in the background; a task it was running stops, as it would on any stop of that service. |
| `caddy.service` | The Caddy web server (RaspyJack depends on it) | Web pages served by the CardputerZero do not open. AirKeys never uses it. |
| `cz-desk-mode.service` | Desk Mode's resident service, which starts its desktop when an HDMI display is plugged in | Nothing: a pause only happens with no HDMI display connected, and plugging one in ends the pause within a second (the app checks every second), or, with a dictation running, once that has finished recognizing what it heard, which starts this service again. Desk Mode's desktop itself (`cz-desk-mode-desktop.service`) is never touched. |
| `lldpd.service` | The LLDP daemon (installed with network diagnostics apps), which announces the CardputerZero to the switch of a wired network and lists its neighbours | The switch stops listing the CardputerZero after a while, and those apps show no LLDP neighbour. The network connection, Bluetooth and SSH do not depend on it. |

Why that is safe: none of them is part of what AirKeys, dictation or the system needs while you
dictate; they are stopped the way `systemctl stop` stops them, and started again unchanged (same
unit, same configuration) when the pause ends; nothing about them is changed on disk (never
disabled or masked), and a restart of the CardputerZero starts them as before. The one-time choice
before the first pause says that other apps' services pause too and come back, and points to the
README's list of them, which says what stops (see [The desktop pause](#the-desktop-pause)); the
app's info line for the setting says *Other apps' services until you exit (see README)*. No screen
names them: the README and this table do. The list is the same whatever the default: turning the setting
on by default changed no root action, only when the app asks for `pause extra`.

Never in the list, whatever runs (unit tests check the list, and that no line of the script's code
names any of them): `bluealsa` and `bluealsa-aplay` (Bluetooth audio: stopping them unregisters the
audio endpoints, which makes a connected PC renegotiate the audio link, the known trigger of the
radio chip's freeze), PipeWire, PipeWire-Pulse, WirePlumber, `filter-chain` and `rtkit` (the
microphone that dictation records through), `mpris-proxy`, NetworkManager, SSH, Avahi, and the
launcher, APPLaunch (AirKeys runs inside its control group).

How it is done:

- Only the units of the list that are installed (`LoadState` `loaded`, so not missing and not
  masked) and running (`ActiveState` `active`) when the pause starts are stopped; the others are
  skipped without a word.
- Nor is a unit that another running unit depends on in a way that makes systemd stop it too
  (`RequiredBy`, `RequisiteOf`, `BoundBy`, `ConsistsOf` or `PropagatesStopTo` lists one that is not
  inactive or failed and is not stopped by this same pause): it would go down with it and nothing
  would start it again. A stock RaspyJack install has one, `raspyjack-caddy-autoconfig.service`
  (`Requires=caddy.service`), so there caddy stays running. Such a unit is left running with one
  line on stderr, which the app logs; so a unit of the never-list that depends on one of the list
  is never stopped through it either.
- When it stops any of them, the helper first prints the fixed word `extra` (never a unit's name),
  so that the app says "other apps" only when some were paused.
- For each unit that is stopped, `systemd-run` gets these lines more, with only constants:

  ```
  -p ExecStartPre='-+/usr/bin/timeout --verbose 4 /usr/bin/systemctl stop <unit>'
  -p ExecStopPost='-+/usr/bin/timeout --verbose 10 /usr/bin/systemctl start <unit>'
  -p ExecStopPost='-+/usr/bin/systemctl reset-failed <unit>'
  -p ExecStopPost='-+/usr/bin/timeout --verbose 10 /usr/bin/systemctl start <unit>'
  ```

  plus `-p TimeoutStopSec=20` once. The stops come after LightDM's, one at a time in the list's
  order (RaspyJack's web interface before its service). The starts come after LightDM's two lines,
  in the reverse order, each one waited for so the next starts after it.
- That list of lines is the record of what to start again: systemd keeps it with the unit
  (`systemctl show airkeys-zero-desktop-pause.service -p ExecStopPost`), so exactly the units that
  were stopped (and, by the rule above, no other unit goes down with them) come back, in every case
  listed in
  [How the desktop comes back](#how-the-desktop-comes-back), with nothing written to disk. LightDM's
  restart is queued first and never waits for them.
- A unit that fails to stop (for example one that refuses a manual stop) does not end the pause
  (its line starts with `-`): it just keeps running. A stop that takes longer than 4 seconds is not
  waited for: systemd goes on stopping it, and it comes back with the others. systemctl's or
  timeout's message reaches the app, which logs it.
- A unit that fails to start again is tried once more at once (a no-op when the first start
  worked); each attempt is waited for at most 10 seconds. systemd's journal has the failure under
  that unit's name, and the app logs systemctl's message when it is still running.
- Time limits: systemd's `TimeoutStartSec` and `TimeoutStopSec` apply to each of these commands on
  its own, and `timeout` ends each wait well before them, so a service that hangs never fails the
  pause or skips a restart after it. The app waits 25 seconds more for `paused` (5 stops of at most
  4 seconds, plus a second each), 55 in all.

#### How the desktop comes back

The app keeps the write end of the unit's standard input (sudo's pipe) open until AirKeys exits:
the pause outlives the model (which unloads 5 minutes after the last dictation and loads again at
the next one), dictation being turned off and its language or engine changing, since nobody needs
the desktop while AirKeys is open and each restart of LightDM costs time and memory. There is no
time limit: instead, from its main loop (not a thread), AirKeys writes a sign of life to that pipe,
one newline every 30 seconds, and `hold alive` ends when none came for 300 seconds
(`ALIVE_SECONDS`), so an AirKeys that hangs with the pipe open does not keep the desktop off. The
app writes it only after the helper said `paused`: before that the pipe's reader is sudo, which may
be reading the password, and nothing but that one line ever reaches it. The write never blocks (a
full pipe skips it) and a closed or broken pipe is ignored. When the pipe closes, or the sign of
life stops, `hold` ends and systemd itself runs the `ExecStopPost` lines, which start LightDM
again. That happens:

- when AirKeys exits (an in-app update re-executes it: see below);
- when *Pause desktop* is set to *Never* in the menu;
- when an HDMI screen is plugged in (the app reads sysfs every second while paused, lets a dictation
  that is listening finish what it heard, stops the speech process, then closes the pipe, so LightDM
  starts with the memory free);
- when AirKeys crashes, is killed (even with SIGKILL) or re-executes after an update: the kernel
  closes the pipe, which is never inherited by any other process;
- when AirKeys stops responding (its main loop stuck) for about 5 minutes;
- with `sudo airkeys-zero-desktop resume`, or when the unit is stopped;
- at the next boot, since nothing was changed on disk.

The restart does not depend on AirKeys' files: `ExecStopPost` runs `/usr/bin/systemctl` (and, for
the extra set, coreutils' `/usr/bin/timeout`), so it works even if the package is removed during a
pause. The services of the extra set come back in all these cases too.

#### Threat model

The worst a misuse of the helper can do is what `sudo systemctl stop lightdm` does (with `extra`,
also `sudo systemctl stop` of the five services above), which any user allowed to run the helper
through sudo can already do: stop the HDMI desktop and close the apps open on it, and pause those
services, until the pause ends. It cannot stop any other unit (one that a running unit outside the
pause depends on is left running, so none goes down with them), run anything the caller chooses, or
keep any of them off past a reboot; a caller that keeps the pipe open and writes to it can keep
them off as long as it runs (`pause alive`), which `sudo systemctl stop lightdm` allows anyway, and
`sudo airkeys-zero-desktop resume` ends it. The password, if sudo needs one, is handled as for
the other helpers (see [sudo and your password](#sudo-and-your-password)); sudo's own messages are
read as they arrive, so a wrong password closes the pipe at once and nothing written later can be
taken for another attempt.

## Restarting the Bluetooth chip

When the CardputerZero's Bluetooth chip stops answering (see
[Troubleshooting](docs/TROUBLESHOOTING.md#airkeys-stops-typing-or-cant-connect-bluetooth-chip-not-responding)),
AirKeys restarts it with two more actions of the Bluetooth helper, run as root:

- `airkeys-zero-bluetooth reset-controller`, which the app runs through sudo like the Bluetooth
  setup. On its own initiative the app runs only `sudo -n` (it never prompts and never shows the
  password screen for it, so this works only where sudo needs no password, as on a stock
  CardputerZero), at most twice per rolling hour (`~/.config/airkeys-zero/chip.json` keeps the
  times), from the main screen or the menu, and only while the AirKeys service reports the chip as
  stuck and no PC is connected (when the chip stops answering while a PC is connected, the service
  drops that PC's link first: nothing reaches the PC through a stuck chip anyway). Otherwise it
  runs only when you press Enter on *Enter: restart the chip* or choose **Restart Bluetooth chip**,
  and then sudo may ask for your password.
- `airkeys-zero-bluetooth check-controller`, which the package's postinst schedules after an update
  has restarted AirKeys' service: a transient systemd timer and service named
  `airkeys-zero-btcheck`, created with `systemd-run` to run 45 seconds later (no unit file is
  shipped). It restarts the chip only if the chip does not answer twice in a row, 3 seconds each.
  Nothing is scheduled where `policy-rc.d` forbids restarting services, and removing the package,
  or going back to an older version, cancels a pending check.

Neither takes an argument besides the action or reads anything a user can write; both run the same
isolated Python as the setup (`/usr/bin/python3 -I -B`, importing only root-owned
`/usr/lib/airkeys-zero`). What they touch:

- They look for Bluetooth adapters (`/sys/class/bluetooth/hciN`) whose device is bound to a UART
  Bluetooth driver (`/sys/bus/serial/drivers/hci_uart_*`; `hci_uart_bcm` on a CardputerZero). The
  driver and device names are read from sysfs links (never followed) and checked: a plain name,
  listed in that driver's directory. They never come from an argument or the environment, and a USB
  adapter is never touched.
- They write that device's name to the driver's `unbind` file, wait 2 seconds and write it to its
  `bind` file (both opened with `O_NOFOLLOW`), then wait up to 15 seconds for the adapter to come
  back. The chip's firmware reloads, and `bluetoothd` and `airkeysd` pick up the new adapter by
  themselves. Nothing else is written, and nothing outlasts a reboot.
- `check-controller` first sends the chip one HCI *Read Local Version Information*, a command that
  only reads.
- Both refuse to run without systemd (in a chroot or an image build they would reach the host's
  chip) and take the same lock as the setup (one run at a time). `check-controller` says what it
  found in the journal; the app logs each automatic restart with its time and result, and the
  helper's own messages when a restart fails.

Restarting the chip drops every Bluetooth connection of the CardputerZero for a few seconds; while
the chip is stuck none of them works anyway.

## WiFi/Bluetooth coexistence

The CardputerZero's WiFi and Bluetooth are one chip (a CYW43439) with one radio. Its stock settings
have coexistence off, which corrupts Bluetooth frames while the WiFi is busy and, with the PC's sound
playing through the CardputerZero, froze the chip in our tests (see the
[README](README.md#wifibluetooth-coexistence)). Since 0.2.1 AirKeys keeps it on, **by default and
without asking first**: the app says so once on a screen, and you can turn it off in its menu
(Menu > Devices > **WiFi/BT coexistence**).

### The service

`airkeys-zero-coex.service` runs `/usr/lib/airkeys-zero/airkeys-zero-coex`
(`airkeys/btcoex.py`, standard library only, with `/usr/bin/python3 -IB`, so nothing in the
environment changes what it runs).

- **Why a separate service.** Setting the chip's values goes through nl80211's vendor command, which
  needs `CAP_NET_ADMIN`. That capability is broad: with the netlink sockets the service may open, it
  would allow changing the system's network addresses, routes and firewall, and the sandbox does not
  narrow it to the WiFi chip. Only the service's code (the allowlist below) limits it to three
  values. So it is kept out of `airkeysd`, the process that parses what the PCs send. The new
  service does nothing else, reads nothing from Bluetooth or the PCs (only the kernel's netlink
  answers, sysfs and its own files), and has no IP network.
- **Same user as `airkeysd`.** It runs as the same unprivileged `airkeys-zero` user and group, with
  only `CAP_NET_ADMIN` (`AmbientCapabilities=` and `CapabilityBoundingSet=` both just that, and
  `NoNewPrivileges`). `airkeysd` cannot use that capability: capabilities belong to a process, not
  to a user, and its unit does not grant it. Neither process can trace the other or read its memory
  (each has a capability the other lacks). But because they share the user, a compromised `airkeysd`
  could send the coexistence service signals and stop it; the chip then just keeps the values it
  has, which is harmless.
- **Sandbox.** `RestrictAddressFamilies=AF_NETLINK AF_UNIX` (netlink to reach the WiFi driver and
  hear link changes, a local socket for the journal; no IP at all), `ProtectSystem=strict` with
  `/run/airkeys-zero-coex` as its only writable place, `ProtectHome`, `PrivateTmp`,
  `PrivateDevices`, `ProtectKernelTunables`, `ProtectKernelModules`, `ProtectKernelLogs`,
  `ProtectControlGroups`, `ProtectClock`, `RestrictNamespaces`, `RestrictSUIDSGID`,
  `MemoryDenyWriteExecute`, `SystemCallFilter=@system-service` and `MemoryMax=32M`. It refuses to
  run as root, and stops at once if it does not have `CAP_NET_ADMIN`.
- **What it sends to the chip.** Only nl80211's vendor command for Broadcom's driver (`brcmfmac`,
  vendor `0x001018`, subcommand 1, the same as `iw dev wlan0 vendor recvbin 0x001018 0x1`), and in
  it only a read or a write of three values. The allowlist is in the code that builds the message:
  `btc_mode` (0 or 1) and `btc_params` index 1 and 8 (1000 to 65535). Anything else is refused before
  a byte is sent. The values it writes are 1, 30000 and 20000. Answers are taken only from the kernel
  and only for its own request. It also listens to the kernel's link events (`RTMGRP_LINK`), only to
  know when the WiFi connects or drops.
- **Which chip.** It looks for the interface itself, in sysfs: bound to the `brcmfmac` driver on the
  SDIO bus, with a CYW43439's SDIO ids (`0x02d0/0xa9af` or `0x04b4/0xbd3d`), a wireless (`phy80211`)
  Ethernet-type interface. If two different radios match, it does nothing. A USB or PCIe adapter is
  never touched, and the interface is never taken from an argument, a file or the environment.
- **Whose values.** Before its first write it saves the chip's own values (for this boot and this
  interface) in `/run/airkeys-zero-coex/session.json`, and if that cannot be saved, it writes
  nothing. If the chip already has coexistence on and there is no such record (set by hand, or a
  future settings file), it leaves the chip alone. It writes only values that differ, and at most
  20 times in a rolling hour; past that something keeps changing them back, and it pauses for at
  least 10 minutes (the count is kept in `limit.json`, so restarting the service does not reset it).
- **When it runs.** It has no `[Install]` section and is never enabled: `airkeys-zero.service` pulls
  it in (`Wants=`), so it starts whenever AirKeys' Bluetooth service starts. An install or update
  restarts it only if it is already running, so that it runs the new version (not where
  `policy-rc.d` forbids restarting services); otherwise it starts with AirKeys' service, which the
  package restarts only while that service is enabled and Bluetooth is running. So if you disabled
  AirKeys' service, an update does not start it. Stopping Bluetooth or AirKeys' service does not
  stop it (it then runs until the CardputerZero restarts). It does not start while `/etc/airkeys-zero/coex-off` exists (`ConditionPathExists=!`), and checks that marker
  again before each write. Stopping it leaves the chip as it is, so an update never turns coexistence
  off in between. It checks the chip when it starts, 2 seconds after a link change of that
  interface, and every 30 seconds (every 2 minutes once things are stable).
- Nothing it writes outlasts a reboot: the chip forgets the values when it restarts, and
  `/run/airkeys-zero-coex` is in memory.

### What runs as root

Turning coexistence off or on goes through the Bluetooth helper, `/usr/bin/airkeys-zero-bluetooth`,
which the app runs through sudo exactly like the Bluetooth setup (`sudo -n` first, the password
screen only if sudo needs one). These actions take no other argument, have their own lock
(`/run/airkeys-zero-coex.lock`, so they never make the chip check after an update skip), and run
the same isolated Python as the other actions:

- `coex-off` first writes the marker `/etc/airkeys-zero/coex-off` (one comment line, mode 0644,
  through a new file and a rename), so nothing can start the service again; then stops the service
  and puts the chip's own values back from `session.json`. If it cannot, it says so and exits 1:
  coexistence is off from then on, and the chip's own values come back when the CardputerZero
  restarts. While the WiFi is not connected it sets only `btc_mode` back to 0 (what turns
  coexistence off): the other two values only stay when set while the WiFi is connected, so they
  stay AirKeys' until the CardputerZero restarts (unused with `btc_mode` 0), and `session.json` is
  kept. Without systemd (a chroot or an image build) it only writes the marker.
- `coex-on` first checks that this is the CardputerZero's own WiFi chip (otherwise exit 6, nothing
  changed), removes the marker, restarts the service and waits up to 20 seconds for its report.
  Without systemd it only removes the marker.
- `coex-uninstall`, run by the package when it is removed (or when going back to a version without
  the service): stops the service, puts the chip's own values back and deletes the marker, the files
  in `/run/airkeys-zero-coex` and its lock. It never makes the removal fail. Because the marker goes
  too, a later reinstall (or going back to that version and then updating again) turns coexistence
  on again; the app then tells you once more, on its one-time screen.
- `coex-status` (any user, no sudo) prints the service's last report.

Root reads `session.json` and `status.json`, which the non-root service writes, with care: the
files are opened without following symlinks and without blocking (a FIFO cannot hang root), only a
regular file of at most 4 KiB is read, every value is checked against the allowlist, and a record
counts only for this boot and this interface. Without a valid record, root sets only `btc_mode` back
to 0, and only if the chip has exactly AirKeys' three values and this boot's `status.json` says the
service wrote to this interface (those are also the values a chip could have by itself, with a fixed
settings file); otherwise it leaves the chip alone.
Each of these Python steps gives up after 30 seconds.

### Files

- `/etc/airkeys-zero/coex-off`: exists only while you have coexistence turned off. Written and
  removed only by the root helper.
- `/run/airkeys-zero-coex/`, readable by everyone, writable only by the service: `status.json` (the
  state, the three values, the interface's name and index, times, the service's process id),
  `session.json` (the chip's own values) and `limit.json` (the times of recent writes). Nothing
  about you or your PCs.

### If a removal does not finish

If removing the package cannot run `coex-uninstall`, or it fails (for example the Store removes a
package whose scripts failed), these can stay behind. All are harmless:

- the chip keeps AirKeys' values (the same Raspberry Pi uses on its other boards) until the
  CardputerZero restarts;
- a service process already running goes on until it is stopped or the CardputerZero restarts;
- the files in `/run/airkeys-zero-coex` disappear at the next restart;
- `/etc/airkeys-zero/coex-off`, if you had turned coexistence off. A later reinstall then starts
  with coexistence off; turn it on in Menu > Devices > **WiFi/BT coexistence**, or delete that
  file as root.

## Things to know

- Pairing uses Bluetooth "Just Works" (no PIN), like most keyboards without a screen prompt.
  Pair in a place where you trust the nearby devices. Any PC that pairs while the pairing screen is
  open is remembered, with the system (Windows, Linux or Android) chosen on that screen.
- Installing the package creates the `airkeys-zero` system user (in the `input` group) and enables
  its service, hooked to `bluetooth.service` so that it starts whenever Bluetooth starts. It never
  starts a Bluetooth that is not running; it restarts a running one once, so that AirKeys' service is
  the first to open the keyboard channels.
  AirKeys changes up to two things in the system:
  - **WiFi/Bluetooth coexistence**, on by default without asking (the app tells you once): the
    small `airkeys-zero-coex` service keeps three of the radio chip's values set while it runs.
    Nothing lasts past a restart of the CardputerZero. Turn it off in Menu > Devices >
    **WiFi/BT coexistence** or with `sudo airkeys-zero-bluetooth coex-off`; removing AirKeys turns
    it off too (see [WiFi/Bluetooth coexistence](#wifibluetooth-coexistence)).
  - **The Bluetooth setup**, only where it is needed (AirKeys' service normally starts before
    `bluetoothd`, and then both listen on the Bluetooth keyboard channels, AirKeys first; its
    package restarts Bluetooth once for that), and made only when you accept it in the app:
    `/usr/bin/airkeys-zero-bluetooth`, run through `sudo`, makes `bluetoothd` run without its
    `input` plugin, so classic Bluetooth keyboards/gamepads cannot connect *to* the CardputerZero.
    Undo it in Menu > Devices > **Bluetooth setup** (also while Bluetooth is stopped) or by
    uninstalling. Applying or undoing it restarts Bluetooth, which drops its connections for a
    moment; a Bluetooth service that had failed is started again, since the setting may be what
    made it fail. If another `bluetooth.service` drop-in decides the command line (for example
    from `systemctl edit bluetooth`), the helper says so instead of restarting Bluetooth for
    nothing.

  With voice dictation on, it can also **pause the HDMI desktop** (LightDM) while a speech model is
  loaded (*Pause desktop*: *Always* by default, announced each time, or *Ask* or *Never*), and, only
  with *Also pause other apps* on (on by default, chosen on a screen before the first pause),
  RaspyJack's two services, caddy, Desk Mode's service and lldpd with it. That change is temporary
  and leaves nothing on disk: systemd starts them again when the pause ends (see [The desktop
  pause](#the-desktop-pause)).
- The password typed for that setup, for turning coexistence off or on, for an update, or for
  pausing the desktop, goes straight to `sudo` on its standard input: it is never shown, logged,
  stored or put on a command line, and sudo is told not to remember it (`-k`).
- Purging the package leaves `/var/lib/airkeys-zero/state.json` (the Bluetooth addresses of the
  PCs paired through AirKeys, and the system, Windows, Linux or Android, chosen for each); delete that
  folder by hand if you want it gone. Each user's `~/.config/airkeys-zero` (settings, the update
  check's `update.json`, `hints.json` with the one-time hints already shown, and `chip.json` with
  the times of automatic Bluetooth chip restarts) also stays, and so do the voice dictation models
  in `~/.local/share/airkeys-zero/models` (delete them from the menu first, or with
  `rm -r ~/.local/share/airkeys-zero`). Coexistence leaves nothing behind after a normal removal
  (see [If a removal does not finish](#if-a-removal-does-not-finish)).

## Reporting a vulnerability

Please report security problems privately through
[GitHub's private vulnerability reporting](https://github.com/nikeon6/airkeys-zero/security/advisories/new)
rather than in a public issue. You will get an answer as soon as possible.
