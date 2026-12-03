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
  btsetup.py        one-time Bluetooth setup (bluetoothd's input plugin), run via sudo
  btreset.py        root side of restarting a stuck Bluetooth chip (UART driver rebind)
  store.py          the Store's catalog: HTTPS fetch, entry and URL checks, dpkg version order
  updater.py        update check and "Update to X", app side (bookkeeping, sudo, re-exec)
  update_root.py    root side of the update: /usr/bin/airkeys-zero-update, run via sudo
  ipc.py, i18n.py   app <-> daemon messages, UI translations
packaging/          systemd unit, launchers, Bluetooth setup and update helpers, Debian control/scripts
scripts/            build-deb.sh, deploy.ps1, on-device smoke test, icon generator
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

4. Logs: `journalctl -u airkeys-zero -f` (daemon) and
   `journalctl --user -u APPLaunch.service -f` (the app's stderr goes to the launcher's log).

### On-device smoke test

`scripts/device_smoke_test.sh` pauses APPLaunch, starts the app against a **fake daemon** (so no key
ever reaches a real PC), injects key presses and saves LCD screenshots:

```sh
bash scripts/device_smoke_test.sh /tmp/shots en     # or es
```

It refuses to run while AirKeys Zero is open or while another program grabs the keyboard. The
store screenshots in `screenshot/en` and `screenshot/es` come from this script. It also shows the
update screens with a pretend update (see below), so it never touches the network, sudo or dpkg.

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
  (python3-dbus, python3-gi, python3-pil, python3-numpy): no pip installs on the device.
- The daemon must keep running as the unprivileged `airkeys-zero` user (the CardputerZero store
  rejects root services). If you need a new privilege, use the smallest capability.
- Never leave a key or mouse button held on the PC: every path that changes screens, modes or
  exits must release what was pressed.
- Add unit tests for logic that does not need hardware (key mapping, HID protocol, motion maths).
- New PC keyboard layouts go in `LAYOUTS` in `airkeys/keymap.py` (one entry per character of the
  Sym layer) plus a menu entry and translations in `airkeys/i18n.py`.
- `LAYOUTS` are the Windows tables. What a PC's operating system types differently goes in
  `SYSTEM_OVERRIDES[(system, layout)]` (and Ctrl+Alt = AltGr emulation in `ALTGR_KEYS`), plus the
  golden table in `tests/test_keymap.py`. To add a system (macOS): `SYSTEMS` in `keymap.py` (airkeysd
  uses the same list), `sys_<system>` and `pair_<system>_1..3` in `airkeys/i18n.py`, then its
  overrides. The system is stored per PC by airkeysd (`state.json`, `"pcs"`), never in settings.
- UI texts go in `airkeys/i18n.py` in **both** English and Spanish (a test checks this).
- Network access stays where it is: only the screen app, only the Store's catalog and the package
  through `airkeys/store.py`. `airkeysd` gets none (its unit allows only `AF_UNIX` and
  `AF_BLUETOOTH`). Any new use of the network must be described in the README, SECURITY.md and the
  store description first.
- Never import an `airkeys` module lazily (inside a function, after start-up): an update replaces
  `/usr/lib/airkeys-zero` under the running app, which then re-executes itself.

## Releasing

Every AirKeys from 0.2.0 on offers a new Store release to its users and installs it as root, so a
release must install cleanly without anyone at the keyboard:

- **Dependencies satisfiable offline.** `Depends`, `Pre-Depends` and `Recommends` in
  `packaging/debian/control` must already be met on a device running the previous release: no new
  package and no higher minimum version. The in-app update runs `apt-get install` on the single
  `.deb` without `apt-get update` (and without recommended packages), so a new dependency can fail
  to install. If a release really needs one, its CHANGELOG and store notes must tell users to update
  from the Store app.
- **No conffiles.** Nothing under `/etc`, no `DEBIAN/conffiles`, no debconf questions (CI checks the
  first two): an unattended update must never stop at a prompt.
- **Same package, same addresses.** Keep the package name and the Store's release addresses that
  `airkeys/store.py` pins (`URL_PINS`). `Architecture` is `all` or `arm64` (`store.ARCHES`): both
  are pinned on both hosts, and the root helper installs a release only if the architecture in its
  address, its `Architecture` field and (for `arm64`) `dpkg --print-architecture` agree. Changing
  to any other architecture, or the Store publishing elsewhere, needs both pins (GitHub and the
  China mirror) updated in a release installed from the Store app first; until then AirKeys only
  says the new version is in the Store and points to the Store app (it never installs it).
  Release versions are plain (`0.2.1`, `0.3.0-1`): `~` is for local test builds. (GitHub writes a
  `~` as `.` in release file names; the pins accept that spelling, but keep releases simple.)
- **Remove nothing.** No `Conflicts`, `Breaks` or `Replaces` against packages users may have: the
  in-app update runs `apt-get --no-remove`, which never removes another package to make room, so
  such a release fails to install there.
- **Root helpers stay plain.** `airkeys-zero-update` and `airkeys-zero-bluetooth` are 0755 root
  files, never setuid; no sudoers rule, polkit rule or file in `/etc` is shipped (CI checks the
  modes, setuid bits and `/etc`).
  Files under `packaging/bin` and `packaging/debian` must have LF line endings and be executable in
  git (`git update-index --chmod=+x <file>` for a new one created on Windows).

Steps:

1. Bump `__version__` in `airkeys/__init__.py` and `version` in `app-builder.json` (they must
   match: the Store publishes the latter, CI checks the tag against the former), and add a
   `CHANGELOG.md` entry. Say there when a release changes permissions or network use.
2. Run the tests, including the text-fit tests (Pillow + DejaVu) and, in a `debian:trixie`
   container, the root end-to-end tests (`AIRKEYS_ROOT_E2E=1`, see above).
3. Build the `.deb` and run the Store's own checks on it before publishing, in a `debian:trixie`
   container: `validate-package-pr.sh`, `install_path_policy.py` on the `.deb` and
   `store_meta_policy.py` on the `meta.json` generated from `app-builder.json`, all from
   `.github/scripts/` in [CardputerZero/packages](https://github.com/CardputerZero/packages).
   czdev's own pre-check does not cover the install-path and maintainer-script rules.
4. Test the build on a CardputerZero (install it as a `~test` version, see above).
5. Tag `vX.Y.Z` and push the tag: GitHub Actions builds the `.deb` and attaches it to a release.
6. Publish to the CardputerZero store with `czdev publish --deb dist/airkeys-zero_X.Y.Z_all.deb`
   (from [CardputerZero-AppBuilder](https://github.com/CardputerZero/CardputerZero-AppBuilder)) or
   at [dev.cardputer.cc](https://dev.cardputer.cc). Publishing is releasing: once the Store's checks
   pass, an update to an existing package is merged automatically, and every AirKeys from 0.2.0 on
   offers it at its next check. A bad release is fixed by publishing a higher version; never withdraw the
   only one.

AirKeys 0.1.x has no in-app update: its users get 0.2.0 from the Store app, and later releases from
AirKeys' own menu.

## Developer knobs (airkeysd)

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
  worst wait 47-52 ms, at the full report rate.
- `AIRKEYS_MOUSE_MIN_MS` (0 to 1000; default 0 = off): airkeysd sends at most one mouse-motion report
  per that many milliseconds. Motion in between is added up, so none is lost and nothing is
  reordered; a sum beyond the report's range (-127 to 127) goes out as several reports. Button
  changes and key reports are never delayed: any held motion goes first. In the same test, 25 ms
  also removed most stalls but halved the report rate (40/s), so it stays off.

- `AIRKEYS_FAKE_STUCK` (0 or 1; default 0): a test knob, never for daily use. airkeysd ignores the
  Bluetooth chip's answers to its check, so it takes a healthy chip as stuck about 11 seconds after
  Bluetooth is ready (the real freeze cannot be caused at will). That lets you try the whole chip
  restart on a device: with the app open it restarts the chip by itself (twice an hour, then it
  asks), the new adapter is taken as stuck again a few seconds later, and so on. Delete the drop-in
  afterwards; `~/.config/airkeys-zero/chip.json` holds the app's restart times (delete it to try the
  automatic restart again within the hour).

Any other value is ignored and logged, and the default stays. The QoS grant belongs to the
Bluetooth link, not to airkeysd: while the PC keeps the link up (for example for the
CardputerZero's speaker), restarting airkeysd with another value does not undo an earlier grant.
For a clean comparison, disconnect the PC (`bluetoothctl disconnect <address>`) between runs. To
go back to the defaults, delete `ab-test.conf`, then run `daemon-reload` and restart the service.
