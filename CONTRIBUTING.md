# Contributing to AirKeys Zero

Thanks for helping! Bug reports, keyboard-layout additions and pull requests are welcome.
Issues and PRs can be written in English or Spanish.

## Project layout

```
airkeys/            Python package (installed to /usr/lib/airkeys-zero/airkeys)
  app.py            screen app: LCD UI, keyboard grab, IMU, builds HID reports
  daemon.py         airkeysd: BlueZ HID profile, pairing agent, L2CAP channels
  keymap.py         CardputerZero key codes -> HID usages, PC layouts (es/us)
  hidp.py           HID report descriptor, SDP record, HIDP control protocol
  motion.py         air mouse (gyroscope) and tilt joystick
  btsetup.py        the Bluetooth setup (bluetoothd's input plugin), only where needed, run via sudo
  btreset.py        root side of restarting a stuck Bluetooth chip (UART driver rebind)
  btcoex.py         WiFi/Bluetooth coexistence: the airkeys-zero-coex service (nl80211, 3 values),
                    its root actions for the helper, and the read-only view for the app and airkeysd
  store.py          the Store's catalog: HTTPS fetch, entry and URL checks, dpkg version order
  updater.py        update check and "Update to X", app side (bookkeeping, sudo, re-exec)
  update_root.py    root side of the update: /usr/bin/airkeys-zero-update, run via sudo
  ipc.py, i18n.py   app <-> daemon messages (also the typing batches), UI translations
  dictation.py      voice dictation's text rules: spoken commands, spaces, capitals, undo counts
  voice.py          voice dictation, app side: the speech process, memory guard, typing batches
  voice_worker.py   the speech process (airkeys-zero-voice): recorder, recognizer, JSON lines
  vosklib.py        ctypes binding for libvosk; imported only by voice_worker.py
  moonshinelib.py   ctypes binding for libmoonshine (Moonshine Voice); imported only by voice_worker.py
  libcheck.py       the check of a speech library before it is loaded (who can change it); used by
                    vosklib.py and moonshinelib.py
  voicemodels.py    the speech models: pins, download, checks, safe unzip, delete
  desktop.py        the HDMI desktop pause, app side (runs airkeys-zero-desktop via sudo)
packaging/          systemd units (airkeysd, coexistence), launchers, Bluetooth, update and
                    desktop-pause helpers, the speech process's launcher, Debian control/scripts
scripts/            build-deb.sh, fetch-vosk.sh and fetch-moonshine.sh (the pinned speech libraries),
                    deploy.ps1,
                    on-device smoke test, icon generator
tests/              unit tests (pure Python; the screen-text ones need Pillow + DejaVu fonts)
```

See the "How it works" section of the [README](README.md) for the architecture.

## Development setup

You need Python 3.11+ on your computer and a CardputerZero running the official image.

```sh
python -m unittest discover -s tests      # unit tests, no device needed
python -m compileall -q airkeys           # syntax check
```

### Running on the device

1. Enable SSH on the CardputerZero (setup wizard or Settings) and note its IP (IP Panel app).
2. Create an SSH key and authorise it on the device:

   ```powershell
   ssh-keygen -t ed25519 -f $env:USERPROFILE\.ssh\cardputer_zero
   type $env:USERPROFILE\.ssh\cardputer_zero.pub | ssh user@cardputer-ip "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys"
   ```

3. Build and install on the device. `deploy.ps1` copies the source, runs `scripts/build-deb.sh` on
   the device and installs the package with `sudo apt` (it needs passwordless sudo; otherwise run
   the last step yourself):

   ```powershell
   .\scripts\deploy.ps1 -Target user@cardputer-ip
   ```

   From Linux or macOS: copy the tree to the device and run `bash scripts/build-deb.sh` there, then
   `sudo apt install ./dist/airkeys-zero_*_*.deb`.

4. Logs: `journalctl -u airkeys-zero -f` (daemon), `journalctl -u airkeys-zero-coex -f`
   (WiFi/Bluetooth coexistence) and `journalctl --user -u APPLaunch.service -f` (the app's stderr
   goes to the launcher's log).

### On-device smoke test

`scripts/device_smoke_test.sh` pauses APPLaunch, starts the app against a **fake daemon** (so no key
ever reaches a real PC), injects key presses and saves LCD screenshots:

```sh
bash scripts/device_smoke_test.sh /tmp/shots en     # or es
```

It refuses to run while AirKeys Zero is open or while another program grabs the keyboard. The
store screenshots in `screenshot/en` and `screenshot/es` come from this script (`menu-top`: the main
menu on *Pair a new PC*; `menu`: the *Menu › Mouse* page), except `devices` (the *Menu › Devices*
page), drawn by `App.render` on a PC with the same fonts and invented names. It also shows the update screens with a
pretend update (see below), so it never touches the network, sudo or dpkg, and the WiFi/BT
coexistence screens with a pretend state (`AIRKEYS_COEX_STATE=on`), so it never touches the WiFi
chip. Its key presses follow the menu's rows: `tests/test_app.py` (`SmokeScriptTest`) checks that
they land where its comments say, so a change to the menu's rows shows up there.

### Building the speech library

The package ships Vosk's speech library, `libvosk.so`, which is not in git. `build-deb.sh` takes it
from `.cache/vosk/libvosk.so` (`.cache/` is ignored by git), and `scripts/fetch-vosk.sh` puts it
there:

```sh
bash scripts/fetch-vosk.sh                  # downloads the pinned Vosk 0.3.45 wheel from PyPI
bash scripts/fetch-vosk.sh --from FILE      # or uses a copy of it (or of Vosk's GitHub release zip)
```

It needs `curl` and `python3` on any Linux (no `patchelf`), checks three SHA-256 pins (the wheel or
zip, the library inside it, and the library once its `DT_NEEDED` entry for `libatomic.so.1` is
removed), and stops on any mismatch. It does nothing when the cached file already matches. From
Windows, run it in a throwaway container, for example
`docker run --rm -v "${PWD}:/src" -w /src debian:trixie sh -c "apt-get update && apt-get install -y curl python3 ca-certificates && bash scripts/fetch-vosk.sh"`.
Wherever `build-deb.sh` runs (the device too, with `deploy.ps1`), that file must be there or
`fetch-vosk.sh` must be able to download it. The pins and the reasons for the patch are in
[SECURITY.md](SECURITY.md#the-speech-library); a new Vosk version means new pins there, in the
script and in `tests/test_vosklib.py`.

Moonshine Voice's two libraries (`libmoonshine.so` and the `libonnxruntime-ab8c4363.so.1` it was
built against) work the same way: `build-deb.sh` takes them from `.cache/moonshine/`, and
`scripts/fetch-moonshine.sh` (or `--from FILE`, a copy of the pinned `moonshine_voice` 0.1.6 wheel)
puts them there after checking the wheel's and both libraries' sizes and SHA-256 pins. Offline,
give `build-deb.sh` both wheels: `VOSK_FROM=<vosk wheel> MOONSHINE_FROM=<moonshine wheel>`. Their
pins are in the script, SECURITY.md and `tests/test_packaging.py`; the libraries need
`libc6 (>= 2.34)` and `libstdc++6 (>= 11)`.

### Testing voice dictation

Nothing in the unit tests records audio, loads a real libvosk, libmoonshine or a real model,
downloads anything, runs sudo or stops a desktop:

- `tests/test_dictation.py` (the text rules and spoken commands), `tests/test_keymap.py` (text to
  key reports), `tests/test_ipc.py` and `tests/test_daemon_logic.py` (the `T` typing messages and
  airkeysd's pacing).
- `tests/test_vosklib.py` runs the ctypes binding against a fake library, checks the pins in
  `scripts/fetch-vosk.sh`, and checks that only `airkeys/voice_worker.py` imports `vosklib`.
- `tests/test_moonshinelib.py` runs `moonshinelib` against a fake library (load order, struct sizes,
  options, transcripts parsed from real ctypes structs) and checks that only
  `airkeys/voice_worker.py` imports it; `scripts/fetch-moonshine.sh`'s pins are checked in
  `tests/test_packaging.py`.
- `tests/test_voice_worker.py` runs the speech process's protocol with a fake engine and a fake
  recorder; on Linux, also real pipes, processes and `prctl`.
- `tests/test_voicemodels.py` installs made-up models from zips built in the test (and refuses
  hostile ones), with a fake download.
- `tests/test_voice.py` runs the app side with fake processes; on Linux also a real stand-in speech
  process.
- `tests/test_desktop_helper.py` runs `packaging/bin/airkeys-zero-desktop` with `sh` against
  stand-in `systemctl`, `systemd-run` and sysfs, and `airkeys/desktop.py` against a fake sudo.

On a device, two knobs replace the real thing for screenshots and smoke tests:

- `AIRKEYS_VOICE_TEST=<words>` (any value turns it on; words separated by spaces or commas): a
  pretend speech process with fixed phrases, fixed memory readings and pretend models, so there is
  no microphone, no model and no network. `model:es` / `model:en` start with that language's *Light*
  (Vosk) model installed, `model:moonshine:es` / `model:vosk:en` name the engine (the default engine,
  *Accurate*, is Moonshine), `worker:behind` keeps the lag between the slow notice and the stop,
  `dl:<code>` makes a download end with that result (`offline`, `space`, `bad`, `cancelled` or
  `error`), `worker:slow` loads slowly, `worker:mic` and `worker:engine` fail the microphone or the
  recognizer, `worker:old` answers as another AirKeys version, and `mem:tight` / `mem:refuse` give
  less free memory.
- `AIRKEYS_DESKTOP_TEST=<state>` (`available`, `paused`, `hdmi`, `inactive`, `unsupported`,
  `remote`, `missing` or `password`): a pretend desktop pause in that state. It never runs sudo or
  the helper and never changes the system.

Try real dictation only against a fake daemon (`scripts/fake_daemon.py`) or a PC you are watching:
the dictated text is typed on the paired PC. The real recorder, the desktop pause and the memory
numbers can only be checked on a CardputerZero.

#### Voice dictation trials

To compare settings of the speech process on a device, write
`~/.config/airkeys-zero/voice-tuning.json` by hand (no menu does). It is read at each dictation
start, and a loaded model started with other settings is replaced. Each key takes only these values
(`airkeys/voice.py`, `read_tuning`); anything else is ignored, and the app's log says what it used
and what it ignored (`journalctl --user -u APPLaunch.service | grep 'voice:'`):

| Key | Values | What it does |
| --- | --- | --- |
| `moonshine_step_s` | a number, 1 to 3 (rounded to 0.1) | *Accurate*'s pass, in seconds of speech (1 by default): longer costs less processor, the text comes later |
| `moonshine_vad_max_s` | `8`, `10` or `15` | *Accurate*'s longest line before it is cut (Moonshine's `vad_max_segment_duration`, 15 by default): shorter bounds each pass's cost on long speech, but may cut a word |
| `moonshine_ort_single` | `true` or `false` | ONNX Runtime on one thread (`MOONSHINE_ORT_SINGLE_THREAD=1`): a measurement of how much processor its thread pool spends waiting; it will fall behind |
| `worker_sched` | `"batch"` or `"other"` | The speech process's scheduling policy, `SCHED_BATCH` by default (nice 10 either way) |
| `malloc_arena_2` | `true` or `false` | `MALLOC_ARENA_MAX=2` for the speech process: fewer glibc memory arenas |

*Light* (Vosk) uses only `worker_sched` and `malloc_arena_2`. For example
`{"moonshine_step_s": 2, "worker_sched": "other"}`. Compare runs on the same speech, typed into
`scripts/fake_daemon.py` rather than a PC in use, and read the log's `voice: memory guard: …` and
`voice: model ready: …` lines (free memory, the model's load time, size and peak size, the speech
heard while it loaded) and its `voice: dictation over …` lines. Delete the file to go back to the
defaults.

### Testing WiFi/Bluetooth coexistence

- `AIRKEYS_COEX_STATE=absent|off|on|waiting|system|pending` makes the app show that state for the
  **WiFi/BT coexistence** row of Menu > Devices (`btcoex.VIEWS`; anything else counts as
  `absent`), and the app then never runs sudo for it (turning it off or on ends as an error). With
  only `AIRKEYS_BT_STATE` set, the row is hidden, so scripted tests never meet it or the one-time
  info screen. The knob lives in `airkeys/btsetup.py` (`coex_view`); `airkeys/btcoex.py` itself has
  none, and its tests use the `Keeper` and `Dcmd` constructor arguments (a fake chip, a fake sysfs,
  fake paths and clocks).
- `airkeys-zero-bluetooth coex-status`, `journalctl -u airkeys-zero-coex` and
  `/run/airkeys-zero-coex/status.json` show what the service does on a device.
- If you set the chip's coexistence values by hand (for example with `iw dev wlan0 vendor`),
  restart the CardputerZero before testing the service: with no record of its own, it takes values
  that are already on as the chip's own settings (*The WiFi chip already has it on*) and leaves them
  alone.
- Steps that disturb the WiFi (`nmcli dev disconnect`, `rfkill block wifi`, `ip link set wlan0
  down`) also cut your SSH session. Run them from a script started with `sudo systemd-run`, which
  logs to a file and brings the WiFi back by itself, then read the log once you are back.

### Testing updates

- `AIRKEYS_UPDATE_TEST=none|available:<version>|store:<version>|fail:<code>` makes the app use a
  pretend Store (`updater.FakeBackend`, like `AIRKEYS_BT_STATE` for the Bluetooth setup): no
  network, no sudo, no dpkg, nothing installed. `available:0.2.1` shows an offer; `store:0.3.0` a
  newer version only the Store app may install (the *AirKeys X is in the Store* row); `fail:<code>`
  ends *Update to X* with that error (a code of `updater.ERROR_KEYS` but `battery` and
  `store_only`, or `password`; it offers the made-up version 9.9.9, so never use it for store
  screenshots).
- The real install path (root helper, `apt-get`, `dpkg`) is tested in a throwaway `debian:trixie`
  container, as root, with `AIRKEYS_ROOT_E2E=1 python3 -m unittest discover -s tests`. Never run that
  on your own machine or on the device: it installs stand-in `airkeys-zero` packages. In an amd64
  container it checks that an `arm64` release is refused; run it once more in an arm64 one
  (`docker run --platform linux/arm64 debian:trixie`, under emulation) to install the `all` →
  `arm64` upgrade for real.
- Local test packages use tilde versions such as `0.2.0~test1`, which sort *below* the release, so a
  device on a test build still gets the real release. Never `+test`, which sorts above it.
- Release builds have no `file://` address and no environment or settings override of the Store's
  addresses or the URL pins in `airkeys/store.py`. Do not add one.

## Guidelines

- Keep the app and the daemon in plain Python with only Debian-packaged dependencies
  (python3-dbus, python3-gi, python3-pil, python3-numpy): no pip installs on the device. The one
  exception is the speech libraries: Vosk's `libvosk.so` and Moonshine Voice's `libmoonshine.so`
  with its ONNX Runtime, fetched and pinned at build time by `scripts/fetch-vosk.sh` and
  `scripts/fetch-moonshine.sh`, and loaded only by the speech process through `airkeys/vosklib.py`
  and `airkeys/moonshinelib.py` (only `airkeys/voice_worker.py` may import them; tests check).
  Never download native code at run time.
- The daemon must keep running as the unprivileged `airkeys-zero` user (the CardputerZero store
  rejects root services). If you need a new privilege, use the smallest capability.
- Only `airkeys/btcoex.py` talks to the WiFi driver (nl80211), only through its `Dcmd` class and only
  for the three coexistence values in `ALLOWED`. `CAP_NET_ADMIN` stays in
  `airkeys-zero-coex.service`, never in `airkeysd`. Adding a value or a command to the allowlist is
  a security change: describe it in SECURITY.md and the CHANGELOG first. `btcoex.py` is imported by
  the app and airkeysd and must import on Windows too: look up Linux-only names (`AF_NETLINK`,
  `CLOCK_BOOTTIME`, `O_NOFOLLOW`, `geteuid`) inside functions, never at module level.
- Never leave a key or mouse button held on the PC: every path that changes screens, modes or
  exits must release what was pressed.
- Voice dictation never logs, prints or writes recognized text or audio: error messages are fixed
  texts, and the tests check it. Audio stays in the speech process's memory. Start the speech
  process only from the app's main thread (its `PR_SET_PDEATHSIG` follows the thread that
  started it), and only when `voicemodels` says the model is installed.
- Dictated text is typed through `airkeysd` (`ipc.typing`), never as `K` reports, and only spoken
  commands press Enter (`keymap.ENTER`); text never carries Ctrl, Alt or GUI. Any `K`, `M` or `C`
  message stops typing in flight, so the app holds its own until the `typed` event arrives, and
  never takes a decoded `J` event (`ipc.is_event`) for a status.
- The spoken command tables in the README (both languages) must match `INLINE` and `WHOLE` in
  `airkeys/dictation.py`.
- Add unit tests for logic that does not need hardware (key mapping, HID protocol, motion maths).
- New PC keyboard layouts go in `LAYOUTS` in `airkeys/keymap.py` (one entry per character of the
  Sym layer) plus a value of **PC keyboard layout** (`CHOICES["layout"]` in `airkeys/app.py`, on
  the PC keyboard page) and translations in `airkeys/i18n.py`. Its name must fit that row
  (`tests/test_texts_fit.py`).
- `LAYOUTS` are the Windows tables. What a PC's operating system types differently goes in
  `SYSTEM_OVERRIDES[(system, layout)]` (and Ctrl+Alt = AltGr emulation in `ALTGR_KEYS`), plus the
  golden table in `tests/test_keymap.py`. To add a system (macOS): `SYSTEMS` in `keymap.py` (airkeysd
  uses the same list), `sys_<system>` and `pair_<system>_1..3` in `airkeys/i18n.py`, then its
  overrides. The system is stored per PC by airkeysd (`state.json`, `"pcs"`), never in settings.
- UI texts go in `airkeys/i18n.py` in **both** English and Spanish (a test checks this).
- Network access stays where it is: only the screen app, only the Store's catalog and the package
  through `airkeys/store.py`, and the speech models through `airkeys/voicemodels.py` (AirKeys
  Zero's own GitHub releases, every byte pinned in `CATALOGS`, redirects only to `ALLOWED_HOSTS`).
  `airkeysd` gets none (its unit allows only `AF_UNIX` and `AF_BLUETOOTH`), nor does the coexistence
  service (only `AF_NETLINK` and `AF_UNIX`), and the speech process never uses it. Any new use of the
  network must be described in the README, SECURITY.md and the store description first.
- Never delete or replace the assets of the `voice-models-1` (Vosk) and `voice-models-2`
  (Moonshine) releases: every AirKeys from 0.3.0 downloads exactly those files, pinned. Another
  model means a new release tag and new pins.
- Never import an `airkeys` module lazily (inside a function, after start-up): an update replaces
  `/usr/lib/airkeys-zero` under the running app, which then re-executes itself.

## Releasing

Every AirKeys from 0.2.0 on offers a new Store release to its users and installs it as root, so a
release must install cleanly without anyone at the keyboard:

- **Dependencies satisfiable offline.** `Depends`, `Pre-Depends` and `Recommends` in
  `packaging/debian/control` must already be met on a device running the previous release: no new
  package and no higher minimum version. The in-app update then installs the single `.deb` with
  `dpkg --install` alone; only when something is missing does it run `apt-get install` on it,
  without `apt-get update` (and without recommended packages), so a new dependency can fail to
  install (and that update is slower: apt-get reads all the package lists first). If a release
  really needs one, its CHANGELOG and store notes must tell users to update from the Store app.
  (Voice dictation adds no package: `libatomic` is patched out of `libvosk.so`, and `pw-record` is
  looked for at run time. `libmoonshine.so` raised two minimums, `libc6 (>= 2.34)` and
  `libstdc++6 (>= 11)`, both below what Debian 13 on the CardputerZero has: 2.41 and 14.2.)
- **No conffiles.** Nothing under `/etc`, no `DEBIAN/conffiles`, no debconf questions (CI checks the
  first two): an unattended update must never stop at a prompt.
- **Same package, same addresses.** Keep the package name and the Store's release addresses that
  `airkeys/store.py` pins (`URL_PINS`). Since 0.3.0 the package is `arm64`, because it ships the
  aarch64 `libvosk.so`. `Architecture` is `all` or `arm64` (`store.ARCHES`): both are pinned on
  both hosts, and the root helper installs a release only if the architecture in its
  address, its `Architecture` field and (for `arm64`) `dpkg --print-architecture` agree. Changing
  to any other architecture, or the Store publishing elsewhere, needs both pins (GitHub and the
  China mirror) updated in a release installed from the Store app first; until then AirKeys only
  says the new version is in the Store and points to the Store app (it never installs it).
  Release versions are plain (`0.2.1`, `0.3.0-1`): `~` is for local test builds. (GitHub writes a
  `~` as `.` in release file names; the pins accept that spelling, but keep releases simple.)
- **Remove nothing.** No `Conflicts`, `Breaks` or `Replaces` against packages users may have: the
  in-app update then runs `apt-get --no-remove`, which never removes another package to make room,
  so such a release fails to install there.
- **Root helpers stay plain.** `airkeys-zero-update`, `airkeys-zero-bluetooth` and
  `airkeys-zero-desktop` are 0755 root files, never setuid; no sudoers rule, polkit rule or file in
  `/etc` is shipped (CI checks the modes, setuid bits and `/etc`). The desktop pause is a transient
  unit made at run time: no unit file for it is shipped. `libvosk.so` is a 0644 root file, and
  `airkeys-zero-voice` a 0755 one in `/usr/lib/airkeys-zero`; Moonshine's two libraries are 0644
  root files in `/usr/lib/airkeys-zero/moonshine/`.
  Files under `packaging/bin` and `packaging/debian`, and the `scripts/*.sh`, must have LF line
  endings and be executable in git: add a new one created on Windows with `git add --chmod=+x
  <file>` (core.filemode is off there; `tests/test_packaging.py` checks the index).
- **Store rules for services and scripts.** Every shipped `.service` needs a non-root `User=`, and
  every shipped path must start with the package name (`airkeys-zero…`). The maintainer scripts
  must never contain an `rm` of `/` or of a path under `/bin`, `/boot`, `/etc`, `/home`, `/lib`,
  `/usr` or `/var`, not even in a comment (any word ending in "rm" counts): the Store's check
  rejects the package. Clean-up of `/etc/airkeys-zero` happens in the
  helper (`airkeys-zero-bluetooth coex-uninstall`), which prerm calls; `tests/test_packaging.py`
  checks this.

Steps:

1. Bump `__version__` in `airkeys/__init__.py` and `version` in `app-builder.json` (they must
   match: the Store publishes the latter, CI checks the tag against the former), and add a
   `CHANGELOG.md` entry. Say there when a release changes permissions or network use.
2. Run the tests, including the text-fit tests (Pillow + DejaVu) and, in a `debian:trixie`
   container, the root end-to-end tests (`AIRKEYS_ROOT_E2E=1`, see above). Fetch the speech
   library (`scripts/fetch-vosk.sh`) before building.
3. Build the `.deb` and run the Store's own checks on it before publishing, in a `debian:trixie`
   container: `validate-package-pr.sh`, `install_path_policy.py` on the `.deb` and
   `store_meta_policy.py` on the `meta.json` generated from `app-builder.json`, all from
   `.github/scripts/` in [CardputerZero/packages](https://github.com/CardputerZero/packages).
   czdev's own pre-check does not cover the install-path and maintainer-script rules.
4. Test the build on a CardputerZero (install it as a `~test` version, see above).
5. Tag `vX.Y.Z` and push the tag: GitHub Actions builds the `.deb` and attaches it to a release.
6. Publish to the CardputerZero store with `czdev publish --deb dist/airkeys-zero_X.Y.Z_arm64.deb`
   (from [CardputerZero-AppBuilder](https://github.com/CardputerZero/CardputerZero-AppBuilder)) or
   at [dev.cardputer.cc](https://dev.cardputer.cc). Publishing is releasing: once the Store's checks
   pass, an update to an existing package is merged automatically, and every AirKeys from 0.2.0 on
   offers it at its next check. A bad release is fixed by publishing a higher version; never withdraw the
   only one.

AirKeys 0.1.x has no in-app update: its users get 0.2.0 from the Store app, and later releases from
AirKeys' own menu.

## Developer knobs (airkeysd)

(The coexistence service has no knobs: see [Testing WiFi/Bluetooth coexistence](#testing-wifibluetooth-coexistence).)

Two settings for the mouse link, and one for testing the Bluetooth chip restart. airkeysd reads them
from its environment when it starts, so change them with a systemd drop-in (for example for an A/B
test with `btmon`):

```sh
sudo mkdir -p /etc/systemd/system/airkeys-zero.service.d
printf '[Service]\nEnvironment=AIRKEYS_MOUSE_MIN_MS=20\nEnvironment=AIRKEYS_QOS_US=0\n' \
  | sudo tee /etc/systemd/system/airkeys-zero.service.d/ab-test.conf
sudo systemctl daemon-reload && sudo systemctl restart airkeys-zero
journalctl -u airkeys-zero -b | grep -E 'AIRKEYS_|QoS'   # non-default knobs and the QoS result
```

- `AIRKEYS_QOS_US` (0 to 1000000; default 10000; 0 = off): one second after a PC's HID channels are
  up, airkeysd asks the controller for HCI QoS_Setup on that link (best effort, latency in
  microseconds), so the PC polls the Cardputer more often. This uses a raw HCI socket with the
  `CAP_NET_RAW` the unit already grants. The journal shows whether the PC granted it; a failure is
  logged once and changes nothing else. It is on by default because of an A/B test on a real
  CardputerZero with a Windows PC (2026-12-03, 60 s of 80 Hz motion per run, cursor timing measured
  on the PC): without it the cursor stalled for more than 50 ms 93 and 11 times per minute and
  reports waited up to 165-252 ms in the controller; with 10000 it stalled 0 times in both runs,
  worst wait 47-52 ms, at the full report rate. It is not what freezes the Bluetooth chip (see
  [below](#the-bluetooth-chip-freezes)).
- `AIRKEYS_MOUSE_MIN_MS` (0 to 1000; default 0 = off): airkeysd sends at most one mouse-motion report
  per that many milliseconds. Motion in between is added up, so none is lost and nothing is
  reordered; a sum beyond the report's range (-127 to 127) goes out as several reports. Button
  changes and key reports are never delayed: any held motion goes first. In the same test, 25 ms
  (with QoS off) also removed most stalls but halved the report rate (40/s), so it stays off.

- `AIRKEYS_FAKE_STUCK` (0 or 1; default 0): a test knob, never for daily use. airkeysd ignores the
  Bluetooth chip's answers to its check, so it takes a healthy chip as stuck about 11 seconds after
  Bluetooth is ready (the real freeze cannot be caused at will). That lets you try the whole chip
  restart on a device: with the app open it restarts the chip by itself (twice an hour, then it
  asks), the new adapter is taken as stuck again a few seconds later, and so on. With a PC
  connected, airkeysd also drops its link, as with a real freeze, and pages it again after the
  restart. The PC reconnects, but as without a PC, the check 5 s after the new adapter is ready
  (or a key press or mouse movement before it) takes the chip as stuck again, so the link is
  dropped again about 11 s after the restart, with no input needed. Delete the drop-in afterwards;
  `~/.config/airkeys-zero/chip.json` holds the app's restart times (delete it to try the automatic
  restart again within the hour).

Any other value is ignored and logged, and the default stays. The QoS grant belongs to the
Bluetooth link, not to airkeysd: while the PC keeps the link up (for example for the
CardputerZero's speaker), restarting airkeysd with another value does not undo an earlier grant.
For a clean comparison, disconnect the PC (`bluetoothctl disconnect <address>`) between runs. To
go back to the defaults, delete `ab-test.conf`, then run `daemon-reload` and restart the service.

### The Bluetooth chip freezes

airkeysd checks that the chip answers 5 s after Bluetooth is ready; while a PC is connected, every
60 s (`CONNECTED_PROBE_INTERVAL`) and, when the app sends input for the PC, whenever the chip has not
answered in the last 10 s (`ACTIVE_PROBE_AGE`); with at most one check every 10 s
(`PROBE_MIN_INTERVAL`). Two checks in a row without an answer within 3 s each make it stuck (see
"is the controller alive?" in `daemon.py`). These are constants in `daemon.py`, not knobs. Its
journal says why each unanswered check was made (`journalctl -u airkeys-zero | grep -i controller`).

What is known (2026-12-03), for anyone looking into it. The Bluetooth controller (BCM4343A2, on a
UART) stops answering any HCI command until its UART driver is rebound or the CardputerZero
reboots. QoS is not the cause: in a clean 4-hour test on an idle link, the chip froze once in the
2 h with QoS on (after 113 min) and once in the 2 h with QoS off (after 99 min). Each freeze whose
time is known came within about a minute of a bluetoothd `avdtp ... Transaction label doesn't match`
error, while the PC was streaming audio (A2DP) to the CardputerZero (Windows had it as its default
speaker), and the CardputerZero's WiFi ran on 2.4 GHz on the same chip (a CYW43439: one radio and
one antenna for WiFi and Bluetooth). Two of those freezes were only noticed later, when an update
restarted airkeysd (the Write Class of Device it sends at start timed out:
`command 0x0c24 tx timeout`), so updates are not a known trigger. On the first test day the
CardputerZero's WiFi went through a 5 GHz USB adapter, so the chip did Bluetooth only: no freezes,
and a smooth air mouse.

The likely root cause: the chip's NVRAM file (`cypress/cyfmac43439-sdio.txt`, from Raspberry Pi's
firmware-nonfree, added for the Compute Module 0 with this chip) has WiFi/Bluetooth coexistence off
(`btc_mode=0`, no `btc_params`), unlike Raspberry Pi's files for its other 4343x/43455 boards
(`btc_mode=1`, `btc_params1=0x7530`, `btc_params8=0x4e20`). The live values, read through
brcmfmac's vendor command, were 0 / 15000 / 45000. A/B tests on a CardputerZero with the PC
streaming digital silence over A2DP and the WiFi connected on 2.4 GHz, setting 1 / 30000 / 20000 on
the fly, counted the kernel's `Unexpected continuation frame` errors (corrupted Bluetooth frames):
17 and 117 in two 5-minute phases off, 0 and 0 on; 1634 in a 60-minute phase off, 0 on. A
continuous stream rarely froze the chip either way: the freezes we saw came when the PC started or
stopped its audio (AVDTP signalling) while frames were being corrupted. With coexistence off, switching
Windows' output to the CardputerZero gave 164 errors, an AVDTP label error within 2 minutes and a
frozen chip within 4 minutes. With it on, nothing froze in our tests. The cost: gateway ping about 9 → 20 ms,
loss unchanged (0.2-0.5 %), no WiFi disconnections. In a synthetic air-mouse test without audio,
coexistence on gave a few more pauses over 50 ms; in a blind hand test with audio it felt clearly
smoother (no drag drops), which decided it.

So `airkeys-zero-coex` keeps coexistence on (see `airkeys/btcoex.py`), and the chip check and
automatic restart stay as the safety net. Every freeze log line carries the coexistence state, so
a freeze with coexistence on shows up as such. Values set while the WiFi is down or disconnected:
the mode stays, but `btc_params` 1 and 8 go back at the next association, so the service writes
them only while the interface is up and checks again after every link change, and putting the
chip's own values back (`btcoex restore`) sets only the mode while it is not (the record of the
chip's own values is then kept). Values set while
connected survived NetworkManager disconnects (10 s and 120 s), `ip link` down/up, `rfkill`, radio
off/on, a Bluetooth chip restart and idle time. A firmware reload (driver rebind, crash recovery,
reboot) has not been tested: the values go back to the NVRAM's, and the interface gets a new
index, which the service finds again on its next pass.
