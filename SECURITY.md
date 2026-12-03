# Security

AirKeys Zero types on, and moves the mouse of, the PC it is paired with, and it can install its own
updates as root, so its security model matters.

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
- **Unprivileged service.** `airkeysd` runs as the `airkeys-zero` system user with only
  `CAP_NET_BIND_SERVICE` (to listen on the Bluetooth HID channels) and `CAP_NET_RAW` (to set the
  Bluetooth device class, to ask the PC for a faster poll rate with one HCI QoS command per
  connection, and to ask the Bluetooth chip for its version to tell whether it still answers),
  under systemd sandboxing (`ProtectSystem=strict`, `NoNewPrivileges`).
- **Who can send keystrokes.** The local socket `/run/airkeys-zero/hid.sock` is accessible only to
  members of the `input` group. Those users can already read the keyboard, so this does not widen
  access, but be aware that any process running as such a user can type on the paired PC (and change
  the system, Windows or Linux, stored for it).
- **Network: only for updates.** `airkeysd` has no network access at all: its service may open only
  local and Bluetooth sockets (`RestrictAddressFamilies=AF_UNIX AF_BLUETOOTH`). The screen app
  connects to the internet only to check the CardputerZero Store for a newer AirKeys and, when you
  choose to update, to download it (see [In-app updates](#in-app-updates)). Nothing you type, no
  account or device ID and nothing about your PC is sent. The automatic check can be turned off in
  the menu (**Check for updates** → *Off*); AirKeys then never connects to the internet by itself.

## In-app updates

Internet is only used to check the CardputerZero Store for a newer AirKeys: it downloads the Store's
public app list (about 0.3 MB) over HTTPS from the Store's servers (or its China mirror), at most
once a day while AirKeys is open (a check that fails is tried again an hour later), or when you
check by hand. When you choose to update, it reads the app list again, downloads the new AirKeys
package from the Store's official release files (on GitHub, or its China mirror) and checks it
before installing. Nothing you type, no account or device ID, and nothing about your PC is sent. You
can turn the check off in the menu, and the code is open.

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
5. checks the versions again and installs it with `apt-get install` (non-interactive, without
   recommended packages, waiting up to 2 minutes for another package manager; apt-get refuses
   downgrades, and `--no-remove` makes it fail rather than remove any other package), or
   `dpkg --install` if apt-get is missing;
6. cannot be cut in half by closing AirKeys, sudo or the launcher: during the installation the
   helper ignores SIGHUP, SIGINT, SIGTERM, SIGQUIT and SIGPIPE, and apt-get runs in its own session
   (so it gets none of the signals meant for the app's group) with `/dev/null` as input and an
   output the helper always drains; the helper waits for apt-get itself, even if something it
   started keeps that output open. A signal sent to apt-get, dpkg or a maintainer script directly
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
`airkeys-zero-update`. It only installs the Store's official, newer AirKeys, but with such a rule any
program running as your user could start a root installation whenever it likes, and any bug in the
helper would become a way to root. Type your password when AirKeys asks, or keep your system's
normal sudo setup. AirKeys itself ships no sudoers rule, no setuid or setgid file, no polkit rule and
nothing in `/etc`. (If your user can already run every command with sudo without a password, as on
a stock CardputerZero, AirKeys asks for nothing: any program running as you can become root anyway,
and a rule just for AirKeys' helpers adds nothing.)

## Restarting the Bluetooth chip

When the CardputerZero's Bluetooth chip stops answering (see
[Troubleshooting](docs/TROUBLESHOOTING.md#airkeys-cant-connect-after-an-update-bluetooth-chip-not-responding)),
AirKeys restarts it with two more actions of the Bluetooth helper, run as root:

- `airkeys-zero-bluetooth reset-controller`, which the app runs through sudo like the Bluetooth
  setup. On its own initiative the app runs only `sudo -n` (it never prompts and never shows the
  password screen for it, so this works only where sudo needs no password, as on a stock
  CardputerZero), at most twice per rolling hour (`~/.config/airkeys-zero/chip.json` keeps the
  times), from the main screen or the menu, and only while the AirKeys service reports the chip as
  stuck and no PC is connected. Otherwise it runs only when you press Enter on *Enter: restart the
  chip* or choose **Restart Bluetooth chip**, and then sudo may ask for your password.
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

## Things to know

- Pairing uses Bluetooth "Just Works" (no PIN), like most keyboards without a screen prompt.
  Pair in a place where you trust the nearby devices. Any PC that pairs while the pairing screen is
  open is remembered, with the system (Windows or Linux) chosen on that screen.
- Installing the package creates the `airkeys-zero` system user (in the `input` group) and enables
  its service, hooked to `bluetooth.service` so that it starts whenever Bluetooth starts. It never
  starts Bluetooth itself (updating from 0.1.0 restarts it once, to undo 0.1.0's own change). The
  only change to the system's Bluetooth is the one-time Bluetooth setup, made only when you accept
  it in the app:
  `/usr/bin/airkeys-zero-bluetooth`, run through `sudo`, makes `bluetoothd` run without its `input`
  plugin, so classic Bluetooth keyboards/gamepads cannot connect *to* the CardputerZero. Undo it
  from the menu (also while Bluetooth is stopped) or by uninstalling. Applying or undoing it
  restarts Bluetooth, which drops its connections for a moment; a Bluetooth service that had
  failed is started again, since the setting may be what made it fail. If another
  `bluetooth.service` drop-in decides the command line (for example from
  `systemctl edit bluetooth`), the helper says so instead of restarting Bluetooth for nothing.
- The password typed for that setup, or for an update, goes straight to `sudo` on its standard
  input: it is never shown, logged, stored or put on a command line, and sudo is told not to
  remember it (`-k`).
- Purging the package leaves `/var/lib/airkeys-zero/state.json` (the Bluetooth addresses of the
  PCs paired through AirKeys, and the system, Windows or Linux, chosen for each); delete that
  folder by hand if you want it gone. Each user's `~/.config/airkeys-zero` (settings, the update
  check's `update.json`, `hints.json` with the one-time hints already shown, and `chip.json` with
  the times of automatic Bluetooth chip restarts) also stays.

## Reporting a vulnerability

Please report security problems privately through
[GitHub's private vulnerability reporting](https://github.com/nikeon6/airkeys-zero/security/advisories/new)
rather than in a public issue. You will get an answer as soon as possible.
