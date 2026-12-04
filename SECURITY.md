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
  connection, and to ask the Bluetooth chip for its version to tell whether it still answers: when
  Bluetooth becomes ready, every minute while a PC is connected, at most every 10 seconds while you
  type, and when something times out), under systemd sandboxing (`ProtectSystem=strict`,
  `NoNewPrivileges`).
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
- **A second small service for WiFi/Bluetooth coexistence.** `airkeys-zero-coex` keeps the radio
  chip's coexistence setting on. It runs as the same unprivileged `airkeys-zero` user with only
  `CAP_NET_ADMIN`, may open only netlink and local sockets (no IP network), and its code only reads
  and sets three coexistence values of the CardputerZero's own WiFi chip (the capability itself
  allows more network configuration; see [WiFi/Bluetooth coexistence](#wifibluetooth-coexistence)).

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
`airkeys-zero-update`. It only installs the Store's official, newer AirKeys, but with such a rule any
program running as your user could start a root installation whenever it likes, and any bug in the
helper would become a way to root. Type your password when AirKeys asks, or keep your system's
normal sudo setup. AirKeys itself ships no sudoers rule, no setuid or setgid file, no polkit rule and
nothing in `/etc` (the only files it writes there are the ones you ask for: the Bluetooth setup's
drop-in, and the marker that keeps WiFi/Bluetooth coexistence off). (If your user can already run
every command with sudo without a password, as on a stock CardputerZero, AirKeys asks for nothing:
any program running as you can become root anyway, and a rule just for AirKeys' helpers adds
nothing.)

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
without asking first**: the app says so once on a screen, and you can turn it off in its menu.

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
  with coexistence off; turn it on in the menu, or delete that file as root.

## Things to know

- Pairing uses Bluetooth "Just Works" (no PIN), like most keyboards without a screen prompt.
  Pair in a place where you trust the nearby devices. Any PC that pairs while the pairing screen is
  open is remembered, with the system (Windows or Linux) chosen on that screen.
- Installing the package creates the `airkeys-zero` system user (in the `input` group) and enables
  its service, hooked to `bluetooth.service` so that it starts whenever Bluetooth starts. It never
  starts Bluetooth itself (updating from 0.1.0 restarts it once, to undo 0.1.0's own change).
  AirKeys changes two things in the system:
  - **WiFi/Bluetooth coexistence**, on by default without asking (the app tells you once): the
    small `airkeys-zero-coex` service keeps three of the radio chip's values set while it runs.
    Nothing lasts past a restart of the CardputerZero. Turn it off in the menu (**WiFi/BT
    coexistence**) or with `sudo airkeys-zero-bluetooth coex-off`; removing AirKeys turns it off too
    (see [WiFi/Bluetooth coexistence](#wifibluetooth-coexistence)).
  - **The one-time Bluetooth setup**, made only when you accept it in the app:
    `/usr/bin/airkeys-zero-bluetooth`, run through `sudo`, makes `bluetoothd` run without its
    `input` plugin, so classic Bluetooth keyboards/gamepads cannot connect *to* the CardputerZero.
    Undo it from the menu (also while Bluetooth is stopped) or by uninstalling. Applying or undoing
    it restarts Bluetooth, which drops its connections for a moment; a Bluetooth service that had
    failed is started again, since the setting may be what made it fail. If another
    `bluetooth.service` drop-in decides the command line (for example from
    `systemctl edit bluetooth`), the helper says so instead of restarting Bluetooth for nothing.
- The password typed for that setup, for turning coexistence off or on, or for an update, goes
  straight to `sudo` on its standard input: it is never shown, logged, stored or put on a command
  line, and sudo is told not to remember it (`-k`).
- Purging the package leaves `/var/lib/airkeys-zero/state.json` (the Bluetooth addresses of the
  PCs paired through AirKeys, and the system, Windows or Linux, chosen for each); delete that
  folder by hand if you want it gone. Each user's `~/.config/airkeys-zero` (settings, the update
  check's `update.json`, `hints.json` with the one-time hints already shown, and `chip.json` with
  the times of automatic Bluetooth chip restarts) also stays. Coexistence leaves nothing behind
  after a normal removal (see [If a removal does not finish](#if-a-removal-does-not-finish)).

## Reporting a vulnerability

Please report security problems privately through
[GitHub's private vulnerability reporting](https://github.com/nikeon6/airkeys-zero/security/advisories/new)
rather than in a public issue. You will get an answer as soon as possible.
