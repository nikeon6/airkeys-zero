# Troubleshooting

[Leer en español](TROUBLESHOOTING.es.md)

## The PC does not find "AirKeys Zero"

- If AirKeys says *Bluetooth setup needed*, do that first (see below).
- Open AirKeys Zero, press **Ctrl+Alt+Esc**, choose **Pair a new PC** and the PC's system. The
  CardputerZero is visible only while the pairing screen shows the countdown (3 minutes). Keep it
  close to the PC.
- Windows: use **Settings → Bluetooth & devices → Add device → Bluetooth** (not "Everything else").
- Linux: keep the Bluetooth settings page (GNOME) or the *Pair Device…* window (KDE) open while
  AirKeys shows the countdown; in Blueman press *Search*; in `bluetoothctl` run `scan on`. The PC's
  Bluetooth must be on and not blocked: `rfkill list` must not say `Soft blocked: yes` (fix it with
  `rfkill unblock bluetooth`) and `bluetoothctl show` must say `Powered: yes`.
- Check that the service runs: `systemctl status airkeys-zero` on the device. The app shows
  *Bluetooth service stopped* in red when it can't reach it, or when Bluetooth itself is not running
  (`systemctl status bluetooth`; AirKeys sets itself up again when it is back).

## It was paired before but no longer connects

- Press any key in AirKeys Zero: it pages the last PC automatically, like a real Bluetooth keyboard.
- If the PC shows AirKeys Zero as paired but never connected, remove **AirKeys Zero** from the PC's
  Bluetooth devices, choose **Forget this PC** in AirKeys' menu, and pair again. (*Forget this PC*
  only tells the PC to drop its pairing when that PC is connected at that moment.)
- If you reinstalled the CardputerZero image, the PC still has an old pairing key: remove the
  device on the PC first.
- On Linux, see also [Linux pairs but does not type or reconnect](#linux-pairs-but-does-not-type-or-reconnect).

## Pairing a PC again fails without any message

When AirKeys already knows a PC and that PC has lost its side of the pairing (you removed AirKeys
Zero from its Bluetooth settings, reinstalled its system, or started the other system of a
dual-boot PC), pairing it again can fail with no message in AirKeys, or the PC only says that
pairing failed. The CardputerZero still keeps the old pairing for that Bluetooth address and refuses
a new one from it.

1. In AirKeys' menu choose **Forget this PC**. It acts on the connected PC or, if none is
   connected, on the last one. (With several PCs, the bottom line of the **PC system** item says
   which one: *Applies to: …*.)
2. Remove **AirKeys Zero** from the PC's Bluetooth settings too, if it is still listed.
3. Choose **Pair a new PC** again.

If that PC is not the last one AirKeys used, remove it on the CardputerZero by hand:
`sudo bluetoothctl devices` lists the paired devices with their names, then
`sudo bluetoothctl remove <address>`.

## Pairing a second PC

AirKeys remembers several PCs but types on one at a time. Choosing **Pair a new PC** disconnects
the current one; the new PC becomes the active one, and cancelling pairing (Esc) reconnects the
previous PC. To switch to another remembered PC, choose **Disconnect** in AirKeys' menu (or turn off
the current PC's Bluetooth) and then click **Connect** on AirKeys Zero in the other PC's Bluetooth
settings. While a PC is connected, the others are refused.

## Linux pairs but does not type or reconnect

- The PC must trust AirKeys Zero, or it may refuse AirKeys when it reconnects. GNOME and KDE trust
  it when you pair from their settings; in `bluetoothctl` run `trust <address>`, in Blueman choose
  *Trust*.
- The PC's Bluetooth service needs its `input` plugin, which desktop distributions enable by
  default. On the PC, `journalctl -b -u bluetooth` shows why a keyboard connection was refused.
- Otherwise choose **Forget this PC** in AirKeys, remove AirKeys Zero on the PC, and pair again.

## `~`, `€` or other symbols come out wrong on Linux

- In AirKeys' menu, **PC system** must say **Linux** for this PC (PCs paired before AirKeys 0.2.0
  count as Windows), and **PC keyboard layout** must match the PC's layout.
- With **Spanish (Spain)**, the PC's layout must be the plain *Spanish* or *Spanish (Windows)*.
  With *Spanish (dead tilde)* or *Spanish (no dead keys)*, `~` comes out with an extra space after
  it (with *no dead keys*, `^` and `` ` `` too). *Spanish (Latin American)* is a different layout
  and is not supported.
- AltGr must stay on the right Alt key, as it is by default. An option such as *Right Alt never
  chooses 3rd level* breaks every symbol that needs AltGr (`|` `@` `#` `~` `€` `[` `]` `{` `}` `\`).
- `€` is **Ctrl+Alt+E** (or 5) and `¬` is **Ctrl+Alt+6**, only with the Spanish layout. `~` is typed
  as a dead key followed by a space, as on Windows. Because of this, Ctrl+Alt+1-6 and Ctrl+Alt+E
  do not reach the PC as shortcuts when the system is Linux and the layout Spanish (the same as on
  Windows).

## I chose the wrong system when pairing

Open the menu, select **PC system** and press ← or → (or Enter) to switch between Windows and
Linux. It changes the connected PC or, if none is connected, the last one; with several PCs the
bottom line says which (*Applies to: …*). With no PC paired it says *Pair a PC first*. In keyboard
mode the main screen shows the system.

## Dual boot (Windows and Linux on one PC)

Both systems use the PC's Bluetooth address but each keeps its own pairing, so AirKeys can be
paired with only one of them at a time. Before switching, choose **Forget this PC** while the
current system is connected (it drops its pairing too); then start the other system and choose
**Pair a new PC** with that system. If you already switched without forgetting, see
[Pairing a PC again fails without any message](#pairing-a-pc-again-fails-without-any-message)
(and later remove AirKeys Zero from the first system's Bluetooth settings before pairing it again).

## Symbols come out wrong (e.g. `@` types `"`)

AirKeys must know the keyboard layout the PC uses. In AirKeys' menu set **PC keyboard layout** to
**Spanish (Spain)** or **English (US)** so it matches the PC, and check that **PC system** (Windows
or Linux) is right for that PC. Letters and digits work with any layout; only the Sym-layer symbols
depend on it. On Linux, see also the section above about `~` and `€`.

## The air mouse drifts or moves the wrong way

- Put the CardputerZero down for a second and press **R** in mouse mode to recalibrate the
  gyroscope. AirKeys also corrects slow drift by itself while the device is still.
- Use **Invert axes** in the menu if up/down or left/right is reversed for the way you hold it.
- **Sensitivity** (1-10) changes the speed; the PC's own pointer speed also applies.

## The screen turns off

That's intended: after the launcher's idle time (30 s by default) AirKeys turns the backlight off
to save battery. Typing and the mouse keep working; any key turns the screen back on.

## Keys stay pressed on the PC

This should never happen (AirKeys releases everything when it changes screens, exits or loses
the connection). If it does, press and release the key again, and please
[open an issue](https://github.com/nikeon6/airkeys-zero/issues) with the logs below.

## AirKeys says "Bluetooth setup needed"

PCs can't connect to AirKeys until the one-time Bluetooth setup is done: open the menu, choose
**Bluetooth setup** and press Enter. On a stock CardputerZero no password is needed. If your user
needs one for sudo, AirKeys asks for your CardputerZero user's password (the one `sudo` asks for);
it is passed straight to `sudo` and never shown or stored. If your user may not use sudo, an
administrator can run `sudo airkeys-zero-bluetooth enable`. AirKeys offers the setup each time it
opens until it is done. If you used AirKeys 0.1.0, it asks again after updating: 0.1.0 made this
change by itself, newer versions ask first.

Until then the AirKeys service keeps running and waits for the setup. (With 0.1.1 it exited and
restarted every few seconds instead, and the app could say *Bluetooth service stopped*: the setup
fixes that too.) Right after the setup, the status line says *Getting Bluetooth ready…* for a few
seconds while Bluetooth restarts.

## AirKeys says "HID channels busy (Bluetooth setup)"

The Bluetooth setup is done, but something else on the CardputerZero still holds the Bluetooth
keyboard (HID) profile or channels, so PCs can't connect to AirKeys.
`journalctl -u airkeys-zero -n 20` says what is taken. Stop the program that uses it, or restart
the CardputerZero; AirKeys tries again by itself at least every 30 seconds.

## AirKeys says "HID channels unavailable"

The AirKeys service cannot open the Bluetooth keyboard (HID) channels, and not because another
program holds them. This should not happen on a CardputerZero: the service lacks the permission it
is installed with (for example its systemd unit was changed), or the system has no Bluetooth
support. `journalctl -u airkeys-zero -n 20` says why. Removing your changes to the
`airkeys-zero` service, or reinstalling AirKeys from the Store, fixes the permission; AirKeys tries
again by itself at least every 30 seconds.

## AirKeys can't connect after an update ("Bluetooth chip not responding")

Twice on a CardputerZero, right when an update restarted AirKeys' service, the Bluetooth chip
itself stopped answering. Bluetooth and AirKeys keep running, but nothing reaches the PC, pressing
keys never reconnects, and only restarting the chip (or the CardputerZero) brings it back.

**What AirKeys does by itself.** The AirKeys service asks the chip for its version a few seconds
after Bluetooth is ready, and again when a reconnect or a Bluetooth call times out. If the chip does
not answer twice in a row (3 seconds each), AirKeys takes it as frozen:

- If the AirKeys app is open, it restarts the chip by itself: the status line says *Restarting the
  Bluetooth chip…*, then *Bluetooth chip restarted*, and AirKeys reconnects to the last PC. It does
  this at most twice an hour, through sudo without a password (it never shows the password screen
  for it), and only from the main screen or the menu. Restarting the chip drops every Bluetooth
  connection of the CardputerZero (headphones, a phone using it as a speaker), which are not working
  at that point anyway.
- After an update installed from the Store app or with `apt`, the package also checks the chip 45
  seconds after it restarted AirKeys' service, as root, and restarts it only if it does not answer
  twice. That runs even if AirKeys is closed.

**When AirKeys asks you.** If sudo needs a password, if the chip froze a third time within the
hour, or if a restart failed, the status line says *Bluetooth chip not responding* in red with
*Enter: restart the chip* below it. Press Enter (or choose **Restart Bluetooth chip** at the top of
the menu); AirKeys asks for your password only if sudo needs one. Restarting takes up to 20 seconds.

**"Restart the CardputerZero."** AirKeys says this when restarting the chip failed twice, when a
failed restart left no Bluetooth adapter at all, or when the Bluetooth chip is not one it can
restart (only a chip on a serial port, like the CardputerZero's own, can be). Restarting the
CardputerZero always fixes it.

By hand, over SSH: `sudo airkeys-zero-bluetooth reset-controller`. To see what happened:
`journalctl -u airkeys-zero | grep -i controller` (the service's checks),
`journalctl -u airkeys-zero-btcheck` (the check after an update) and
`journalctl --user -u APPLaunch.service | grep 'bluetooth chip'` (the app's restarts, with their
times and results).

## AirKeys says "Another Bluetooth setting overrides it"

Another `bluetooth.service` setting on the CardputerZero (a drop-in file, for example from
`systemctl edit bluetooth`) decides how `bluetoothd` starts, so AirKeys' setup has no effect.
Run `systemctl cat bluetooth` to see which file it is. Then either remove that file or add
`--noplugin=input` to its `ExecStart=` line, and run the Bluetooth setup again. If the message
appears when restoring normal Bluetooth, that file is what keeps the input plugin off: remove
`--noplugin=input` from it (or the whole file) and restart Bluetooth.

## My Bluetooth keyboard/gamepad no longer connects to the CardputerZero

After the Bluetooth setup, `bluetoothd` runs without its `input` plugin (it would take the channels
a Bluetooth keyboard needs), so classic Bluetooth input devices can't connect *to* the
CardputerZero; BLE ones still can. To get it back, choose **Bluetooth setup** in AirKeys' menu and
press Enter, run `sudo airkeys-zero-bluetooth disable`, or uninstall AirKeys Zero.

## The PC lists the CardputerZero as a speaker

That's the CardputerZero's own Bluetooth audio (A2DP), not AirKeys. If the PC switches its sound
to it, pick your usual output again: on Windows from the speaker icon in the taskbar, on Linux in
the sound settings.

## No update notice appears

- The check runs only while AirKeys is open, at most once a day (an hour later after a failed
  attempt), and only while **Check for updates** says *Auto*. It waits while you are in mouse mode,
  on the pairing, setup or update screens, or while the CardputerZero has no network connection.
- The notice is shown once per version, on the main screen or the menu while the screen is on. The
  green **↑ X** badge in the header and the **Update to X** menu item stay afterwards.
- To check right away, press Enter on **Check for updates**.
- A new version still under review in the Store is offered only once it is approved.
- AirKeys never offers again a version whose download failed its checks: update from the Store app.
  From then on that version shows as **AirKeys X is in the Store**.
- A yellow **AirKeys X is in the Store** at the top of the menu (and the one-time notice *AirKeys
  X: use the Store app*) means the Store has a newer version that AirKeys cannot install by
  itself: update it from the Store app (see *Check for updates* below).

## "Check for updates" says…

| Message | What it means |
| --- | --- |
| *AirKeys X is up to date* | The Store has no newer version. |
| *Update X available* | **Update to X** is now at the top of the menu. |
| *AirKeys X: use the Store app* | The Store has a newer version that AirKeys does not install by itself: its download address is not one AirKeys knows (for example the Store moved its files, or a release built for another architecture), its size or checksums are not what AirKeys accepts (for example a package over 50 MB), or its download already failed AirKeys' checks once. AirKeys never downloads or installs it: there is no **Update to X**. **AirKeys X is in the Store** is now at the top of the menu. Update from the Store app: **Installed → AirKeys Zero**, Enter, then **7**. |
| *No connection: could not check* | Neither of the Store's servers could be reached: no network, no DNS, or a wrong date and time (HTTPS needs them; the CardputerZero sets its clock from the network). It also happens if the system's CA certificates are missing: install them with `sudo apt install ca-certificates`. |
| *Could not check for updates* | A server answered, but not with the app list: for example a public Wi-Fi login page, a server error, or a redirect to a plain HTTP address, which AirKeys refuses. Try again later. |

AirKeys does not use proxy settings, so the root installer never takes its download path from the
environment. On a network that reaches the internet only through a proxy, update from the Store app.

## The update stops with an error

The error screen says what went wrong and, below, either *Try again later from the menu.* or
*Update it from the Store app instead.* Enter or Esc goes back to the menu.

| Message | What it means | What to do |
| --- | --- | --- |
| *Battery too low: charge it first.* | Less than 15 % battery and not charging. | Charge it and try again. |
| *No connection to the Store.* | Before installing, AirKeys checks the Store again and could not reach it. | Check the network (and the date and time, and that `ca-certificates` is installed) and try again. |
| *That update is no longer offered.* | The Store no longer offers a version newer than the installed one (it was withdrawn or is already installed), or its newest version is one only the Store app may install (then the screen also says *Update it from the Store app instead.*). | Nothing: the menu item goes away. In the second case, update from the Store app. |
| *Another installation is running.* | Another AirKeys update is running, or the package system is busy (the Store app, `apt` or automatic system updates are installing something); AirKeys waited 2 minutes for it. | Wait until it ends and try again. |
| *The download failed.* | The installer could not download the Store's app list or the package (it also tries the same package from the Store's other server), or the file it got had another size than the Store lists. | Try again later. |
| *The download did not pass the checks.* | The downloaded package's checksums or package fields do not match what the Store lists. Nothing was installed, and AirKeys will not offer this version again. | Update from the Store app, and please [open an issue](https://github.com/nikeon6/airkeys-zero/issues). |
| *The installation failed.* | `apt-get` could not install the package (for example a missing dependency, no free space, or it would have had to remove another package, which AirKeys never lets it do). | Look at the logs below. Update from the Store app, or over SSH run `sudo dpkg --configure -a` and `sudo apt-get -f install`. |
| *sudo did not answer in time.* | sudo did not start the installer within 90 seconds. | Try again; if it keeps happening, check that `sudo true` works over SSH. |
| *Wrong password* | The password was wrong three times. | Use your CardputerZero user's password (the one `sudo` asks for). |
| *Your user may not use sudo.* | Your user is not allowed to use sudo. | Ask an administrator to update AirKeys (Store app or `sudo apt install`). |
| *Your password or account has expired.* | sudo refuses the expired password or account. | Change your password (`passwd`, over SSH) and try again. |
| *sudo or the helper is missing.* | `/usr/bin/sudo` or `/usr/bin/airkeys-zero-update` is not there. | Update or reinstall AirKeys Zero from the Store app, or install `sudo`. |
| *The update could not be done.* | Any other error. | Try again later; if it keeps failing, look at the logs and update from the Store app. |

*Update cancelled* means you pressed Esc while AirKeys was still checking the Store or waiting for
sudo: nothing changed. Once sudo has started the installer, Esc does nothing and AirKeys never stops
it.

## The update was interrupted

- If AirKeys is closed during the installation (for example by the launcher), the installation still
  finishes; the next time AirKeys opens it says *Updated to X*. *AirKeys will close when the update
  ends* means it was asked to close: it does so by itself once the update is installed.
- *Updated to X. Open AirKeys again.*: the update was installed but AirKeys could not restart by
  itself. Open it again from APPLaunch.
- If the CardputerZero switched off during the installation (for example with a flat battery), the
  package may be half installed. Over SSH run
  `sudo dpkg --configure -a`, then `sudo apt-get -f install`, or reinstall AirKeys Zero from the
  Store app.

## Updating by hand

- In the Store app: **Installed → AirKeys Zero**, Enter, then **7**.
- Or download `airkeys-zero_X_all.deb` from the
  [releases page](https://github.com/nikeon6/airkeys-zero/releases) and run
  `sudo apt install ./airkeys-zero_X_all.deb` on the CardputerZero.

## Logs

```sh
journalctl -u airkeys-zero -n 100 --no-pager                                  # Bluetooth service
journalctl --user -u APPLaunch.service -n 200 --no-pager | grep -i -A5 airkeys   # screen app
journalctl --user -u APPLaunch.service -n 300 --no-pager | grep 'update:'      # update check and updates
```
