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
  ipc.py, i18n.py   app <-> daemon messages, UI translations
packaging/          systemd unit, launchers, Bluetooth setup helper, Debian control/scripts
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
   `sudo apt install ./dist/airkeys-zero_*_all.deb`.

4. Logs: `journalctl -u airkeys-zero -f` (daemon) and
   `journalctl --user -u APPLaunch.service -f` (the app's stderr goes to the launcher's log).

### On-device smoke test

`scripts/device_smoke_test.sh` pauses APPLaunch, starts the app against a **fake daemon** (so no key
ever reaches a real PC), injects key presses and saves LCD screenshots:

```sh
bash scripts/device_smoke_test.sh /tmp/shots en     # or es
```

It refuses to run while AirKeys Zero is open or while another program grabs the keyboard. The
store screenshots in `screenshot/en` and `screenshot/es` come from this script.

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
- UI texts go in `airkeys/i18n.py` in **both** English and Spanish (a test checks this).

## Releasing

1. Bump `__version__` in `airkeys/__init__.py` and `version` in `app-builder.json`, and add a
   `CHANGELOG.md` entry.
2. Tag `vX.Y.Z` and push the tag: GitHub Actions builds the `.deb` and attaches it to a release.
3. Publish to the CardputerZero store with `czdev publish --deb dist/airkeys-zero_X.Y.Z_all.deb`
   (from [CardputerZero-AppBuilder](https://github.com/CardputerZero/CardputerZero-AppBuilder)) or
   at [dev.cardputer.cc](https://dev.cardputer.cc).
