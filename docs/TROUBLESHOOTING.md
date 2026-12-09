# Troubleshooting

[Leer en español](TROUBLESHOOTING.es.md)

## The PC does not find "AirKeys Zero"

- AirKeys says first if something is wrong here: *Bluetooth is off: turn it on in Settings*
  ([below](#airkeys-says-bluetooth-is-off-turn-it-on-in-settings)), *AirKeys' service is not running*
  ([below](#airkeys-says-airkeys-service-is-not-running)) or, rarely, *Bluetooth setup needed*
  ([below](#airkeys-says-bluetooth-setup-needed)).
- Open AirKeys Zero, press **Ctrl+Alt+Esc**, choose **Pair a new PC** and the PC's system. The
  CardputerZero is visible only while the pairing screen shows the countdown (3 minutes). Keep it
  close to the PC.
- Windows: use **Settings → Bluetooth & devices → Add device → Bluetooth** (not "Everything else").
- Linux: keep the Bluetooth settings page (GNOME) or the *Pair Device…* window (KDE) open while
  AirKeys shows the countdown; in Blueman press *Search*; in `bluetoothctl` run `scan on`. The PC's
  Bluetooth must be on and not blocked: `rfkill list` must not say `Soft blocked: yes` (fix it with
  `rfkill unblock bluetooth`) and `bluetoothctl show` must say `Powered: yes`.
- Android: **Settings → Connected devices → Pair new device**, and keep that page open while AirKeys
  shows the countdown.
- If the PC already has AirKeys Zero in its list from before, remove it there first.
- *Bluetooth service stopped* in red means that the CardputerZero's Bluetooth itself is not running:
  restart the CardputerZero, or see `systemctl status bluetooth`. AirKeys sets itself up again when
  it is back.

## It was paired before but no longer connects

- Press any key in AirKeys Zero: it pages the last PC automatically, like a real Bluetooth keyboard.
  If you disconnected it in AirKeys, only Enter does, or choosing it in Menu > Devices.
- If the PC shows AirKeys Zero as paired but never connected, remove **AirKeys Zero** from the PC's
  Bluetooth devices, open Menu > Devices in AirKeys, press → on that PC, choose **Forget this
  device**, and pair again. (*Forget this device* only tells the PC to drop its pairing when that PC
  is connected at that moment.)
- If you changed the CardputerZero's microSD card or its system since then, see
  [The PC has an old pairing of AirKeys Zero](#the-pc-has-an-old-pairing-of-airkeys-zero).
- On Linux, see also [Linux pairs but does not type or reconnect](#linux-pairs-but-does-not-type-or-reconnect).

## The PC has an old pairing of AirKeys Zero

Pairings are stored on the microSD card, but the CardputerZero's Bluetooth address never changes.
After you change the card, install another system or write the image again, the PC still lists
**AirKeys Zero** and tries its old pairing, which the CardputerZero no longer has. The PC gives up
without a useful message (Windows just does not connect), and may not show AirKeys Zero when you add
a device, because it already has it.

While its pairing screen is open, AirKeys notices it and says *… has an old pairing of AirKeys Zero*.

1. Remove **AirKeys Zero** on the PC:
   - Windows 11: **Settings → Bluetooth & devices → Devices**, the three dots next to it,
     **Remove device**.
   - Windows 10: **Settings → Devices → Bluetooth & other devices**, click on it, **Remove device**.
   - Linux: in the Bluetooth settings, or `bluetoothctl remove <address>`.
   - A phone: in its Bluetooth settings, *Forget* or *Unpair*.
2. In AirKeys choose **Pair a new PC**, and add it again on the PC.

If you use two cards in turn, you have to do this at every change: a PC keeps one pairing for each
Bluetooth address.

## It paired, but its keyboard did not open

The PC paired, but it did not open the keyboard part of the connection. On Windows its Bluetooth
keyboard driver can get stuck: Windows then says *Connected*, but nothing you type arrives. AirKeys
keeps calling the PC while the pairing screen is open, and the PC is already in Menu > Devices. If
it does not connect within a few seconds:

1. Remove **AirKeys Zero** from the PC's Bluetooth devices and add it again. If the PC then says
   that it could not pair, see the next section.
2. Still the same: turn the PC's Bluetooth off and on, or restart the PC. Then choose the PC in
   Menu > Devices.

If the pairing window ends first, AirKeys says *Time is up: not connected to …*: the PC stays in
Menu > Devices, and Enter on it calls it again. (*Time is up: nothing connected*: no device paired
in the 3 minutes. *Pairing stopped: try again*: the AirKeys service ended it earlier, or could not
start it.)

## Pairing a PC again fails without any message

When AirKeys already knows a PC and that PC has lost its side of the pairing (you removed AirKeys
Zero from its Bluetooth settings, reinstalled its system, or started the other system of a
dual-boot PC), pairing it again can fail with no message in AirKeys, or the PC only says that
pairing failed. The CardputerZero still keeps the old pairing for that Bluetooth address and refuses
a new one from it.

On the pairing screen AirKeys notices it, removes its old pairing and says *Almost there: add
AirKeys Zero again on …*. Add it again on the PC: this time it works. If you do not see that:

1. In AirKeys open Menu > Devices, press → on that PC and choose **Forget this device**.
2. Remove **AirKeys Zero** from the PC's Bluetooth settings too, if it is still listed.
3. Choose **Pair a new PC** again.

If that PC is not in Menu > Devices (it was paired with the CardputerZero for something else, for
example to use it as a speaker), remove it on the CardputerZero by hand: `sudo bluetoothctl devices`
lists the paired devices with their names, then `sudo bluetoothctl remove <address>`.

## Pairing a second PC

AirKeys remembers several PCs but types on one at a time. Choosing **Pair a new PC** disconnects
the current one, and the new PC becomes the active one as soon as it pairs. Cancelling pairing (Esc)
before any PC has paired reconnects the previous one.

## Switching to another device

Open Menu > Devices (**Ctrl+Alt+Esc, ↓, Enter**), select the device and press Enter: AirKeys lets go
of the one connected and calls that one. If it does not connect, AirKeys says why:

| Message | What to do |
| --- | --- |
| *… does not answer: is it on and near?* | It is off, asleep, too far, or its Bluetooth is off. Turn it on or wake it, bring it closer and choose it again. |
| *… refused: open its Bluetooth settings* | It answered but did not take the connection. Open its Bluetooth settings and choose **Connect** on AirKeys Zero there. On Linux, see also the next section. |
| *… is no longer paired: forget it and pair it again* | The pairing was removed on one of the two sides (for example in the desktop's Bluetooth settings), or each has a different one. Press → on it, choose **Forget this device**, and pair it again (remove AirKeys Zero on that device first). |

You can also connect from the other device: disconnect the current one (Enter on it in Menu >
Devices: **Ctrl+Alt+Esc, ↓, Enter, Enter**) and click **Connect** on AirKeys Zero in the other one's
Bluetooth settings. While a device is connected, or being called because you chose it, the others
are refused. So is the one you have just disconnected, for 20 seconds.

## Linux pairs but does not type or reconnect

- The PC must trust AirKeys Zero, or it may refuse AirKeys when it reconnects. GNOME and KDE trust
  it when you pair from their settings; in `bluetoothctl` run `trust <address>`, in Blueman choose
  *Trust*.
- The PC's Bluetooth service needs its `input` plugin, which desktop distributions enable by
  default. On the PC, `journalctl -b -u bluetooth` shows why a keyboard connection was refused.
- Otherwise open Menu > Devices in AirKeys, press → on that PC, choose **Forget this device**,
  remove AirKeys Zero on the PC, and pair again.

## `~`, `€` or other symbols come out wrong on Linux

- In AirKeys, **PC system** (Menu > General) must say **Linux** for this PC (PCs paired before
  AirKeys 0.2.0 count as Windows), and **PC keyboard layout** (Menu > PC keyboard) must match the
  PC's layout.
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

Open the menu, choose **General**, select **PC system** and press ← or → (or Enter) to switch
between Windows, Linux and Android. (A phone paired with an earlier version counts as Windows or
Linux: choose Android there.) It changes the connected PC or, if none is connected, the last one;
with several PCs the bottom line says which (*Applies to: …*). With no PC paired it says *Pair a PC
first*. In keyboard mode the main screen shows the system.

## Dual boot (Windows and Linux on one PC)

Both systems use the PC's Bluetooth address but each keeps its own pairing, so AirKeys can be paired
with only one of them at a time. Before switching, while the current system is connected, open
Menu > Devices, press → on that PC and choose **Forget this device** (that system drops its pairing
too); then start the other system and choose **Pair a new PC** with that system. If you already
switched without forgetting, see
[Pairing a PC again fails without any message](#pairing-a-pc-again-fails-without-any-message) (and
later remove AirKeys Zero from the first system's Bluetooth settings before pairing it again).

## Symbols come out wrong (e.g. `@` types `"`)

AirKeys must know the keyboard layout the PC uses. In AirKeys' Menu > PC keyboard set **PC keyboard
layout** to **Spanish (Spain)** or **English (US)** so it matches the PC, and check that **PC
system** (Menu > General: Windows, Linux or Android) is right for that PC. AirKeys asks for the layout only
once, the first time you pair a PC without having changed any setting. Letters and digits work with
any layout; only the Sym-layer symbols depend on it. On Linux, see also the section above about `~`
and `€`.

On an Android phone the layout is in the phone's settings, under **Physical keyboard**, with AirKeys
connected: choose there the same one as in AirKeys (see [Android](../README.md#android)). With Spanish
in AirKeys and English on the phone, for example, the symbols come out wrong.

## The air mouse drifts or moves the wrong way

- Put the CardputerZero down for a second and press **R** in mouse mode to recalibrate the
  gyroscope. AirKeys also corrects slow drift by itself while the device is still.
- Use **Invert axes** (Menu > Mouse) if up/down or left/right is reversed for the way you hold it.
- **Sensitivity** (1-10) changes the speed; the PC's own pointer speed also applies.

## The screen turns off

That's intended: after the launcher's idle time (30 s by default) AirKeys turns the backlight off
to save battery. Typing and the mouse keep working; any key turns the screen back on. While the
microphone is on for voice dictation, the screen stays lit. On Gh0st OS it is the same: while
AirKeys is in front, the system does not darken or lock the device by itself.

## Keys stay pressed on the PC

This should never happen (AirKeys releases everything when it changes screens, exits or loses
the connection). If it does, press and release the key again, and please
[open an issue](https://github.com/nikeon6/airkeys-zero/issues) with the logs below.

## AirKeys says "Bluetooth setup needed"

Normally no setup is needed ([why](../README.md#bluetooth-nothing-to-set-up)). AirKeys asks for it in
two cases, because PCs can't connect to it then:

- AirKeys' service could not start before `bluetoothd`. Restart the CardputerZero: normally that is
  enough.
- A classic Bluetooth keyboard, mouse or gamepad is paired with the CardputerZero, and no PC with
  AirKeys yet. The setup keeps those out, so you decide. If you no longer use that device, remove it
  in the CardputerZero's Bluetooth settings and restart the CardputerZero instead.

To do the setup, once: open the menu, choose **Devices**, then **Bluetooth setup** (it says
*Needed*), and press Enter. On Gh0st OS AirKeys shows the command to type in Terminal. On a stock
CardputerZero no password is needed. If your user needs one for sudo, AirKeys asks for your
CardputerZero user's password (the one `sudo` asks for); it is passed straight to `sudo` and never
shown or stored. If your user may not use sudo, an administrator can run `sudo
airkeys-zero-bluetooth enable`. AirKeys offers it each time it opens while it is needed. Right after
it, the status line says *Getting Bluetooth ready…* for a few seconds while Bluetooth restarts.

If you did the setup with an earlier version, you may leave it or undo it (Menu > Devices >
**Bluetooth setup**): AirKeys works both ways.

## AirKeys says "AirKeys' service is not running"

The part of AirKeys that keeps the Bluetooth connection in the background is not running. Restart the
CardputerZero. If it still says so, start it in a terminal with
`sudo systemctl enable --now airkeys-zero`; `systemctl status airkeys-zero` says why it does not
start. On Gh0st OS AirKeys shows the command to type in Terminal, and goes on by itself when you come
back.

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

## AirKeys says "Bluetooth is off: turn it on in Settings"

The CardputerZero's Bluetooth is turned off, so no PC can see or reach AirKeys. Open the system's
**Settings** app (not AirKeys' menu), then **Bluetooth**, and turn it on. AirKeys notices by itself
within a few seconds. On Gh0st OS Bluetooth is off until you turn it on there, and its Keyboard app
turns it off again when it closes if it was off before. In a terminal, `bluetoothctl show` must say
`Powered: yes`. AirKeys never unblocks the radio by itself.

## AirKeys stops typing or can't connect ("Bluetooth chip not responding")

The CardputerZero's Bluetooth chip itself can stop answering. Bluetooth and AirKeys keep running,
but nothing reaches the PC, pressing keys never reconnects, and only restarting the chip (or the
CardputerZero) brings it back. It has happened while connected to a PC, and some updates found it
that way when they restarted AirKeys.

**Why it happens, and what makes it less likely.** The CardputerZero has a single chip, with one radio
and one antenna, for both its WiFi and its Bluetooth, and the chip's stock settings have
WiFi/Bluetooth coexistence (the two taking turns on the radio) off. With it off, the WiFi corrupts
Bluetooth frames while it is busy, and when the PC plays its sound through the CardputerZero that
can freeze the chip: every freeze whose time is known came while the PC was playing (or starting to
play) its sound there with the WiFi on 2.4 GHz, and in a test with coexistence off, switching the
PC's sound to the CardputerZero froze the chip within 4 minutes. Since 0.2.1 AirKeys turns
coexistence on by default; with it on, the chip did not freeze in our tests (see
[WiFi/Bluetooth coexistence](../README.md#wifibluetooth-coexistence)). So:

- Keep **WiFi/BT coexistence** on: its row in Menu > Devices should say *On*. If it says *Off*
  or *Pending*, see [The "WiFi/BT coexistence" menu row](#the-wifibt-coexistence-menu-row).
- If the chip still freezes, choose the PC's own speakers instead of the CardputerZero in the PC's
  sound settings (on Windows: **Settings > System > Sound > Output**; see also
  [The PC lists the CardputerZero as a speaker](#the-pc-lists-the-cardputerzero-as-a-speaker)). A
  5 GHz USB WiFi adapter for the CardputerZero's WiFi (instead of its built-in WiFi), or its WiFi
  turned off, also keeps the chip from being shared.

**What AirKeys does by itself.** The AirKeys service asks the chip for its version a few seconds
after Bluetooth is ready; while a PC is connected, every minute, and when you type or move the
mouse if the chip has not answered in the last 10 seconds; and when a reconnect or a Bluetooth
call times out. If the chip does not answer twice in a row (3 seconds each), AirKeys takes it as
frozen and drops the connection to the PC (which receives nothing through a frozen chip anyway):

- If the AirKeys app is open, it restarts the chip by itself: the status line says *Restarting the
  Bluetooth chip…*, then *Bluetooth chip restarted*, and AirKeys reconnects to the last PC. It does
  this at most twice an hour, through sudo without a password (it never shows the password screen
  for it), and only from the main screen or the menu. Restarting the chip drops every Bluetooth
  connection of the CardputerZero (headphones, a phone using it as a speaker), which are not working
  at that point anyway. While you type, AirKeys notices about 6 to 16 seconds after the first key
  that does not arrive, and the restart and reconnection take about 10 to 15 seconds more; a
  connection left idle is checked every minute, so it is usually fixed before you notice.
- After an update installed from the Store app or with `apt`, the package also checks the chip 45
  seconds after it restarted AirKeys' service, as root, and restarts it only if it does not answer
  twice. That runs even if AirKeys is closed.

**When AirKeys asks you.** If sudo needs a password, if the chip froze a third time within the
hour, or if a restart failed, the status line says *Bluetooth chip not responding* in red with
*Enter: restart the chip* below it. Stop typing, then press Enter (or choose **Restart Bluetooth
chip** at the top of the menu); AirKeys asks for your password only if sudo needs one. Restarting
takes up to 20 seconds. Enter does this only once the message has been on screen for 2 seconds with
no other key pressed (in mouse mode, also no click and no pointer movement), so an Enter at the end
of a line you are typing goes to the PC as usual.

**"Restart the CardputerZero."** AirKeys says this when restarting the chip failed twice, when a
failed restart left no Bluetooth adapter at all, or when the Bluetooth chip is not one it can
restart (only a chip on a serial port, like the CardputerZero's own, can be). On Gh0st OS it always
says this, because apps may not restart the chip there. Restarting the CardputerZero always fixes it.

By hand, over SSH: `sudo airkeys-zero-bluetooth reset-controller`. To see what happened:
`journalctl -u airkeys-zero | grep -i controller` (the service's checks),
`journalctl -u airkeys-zero-btcheck` (the check after an update) and
`journalctl --user -u APPLaunch.service | grep 'bluetooth chip'` (the app's restarts, with their
times and results). The service's *not responding* line and each automatic restart's line end with
the coexistence state at that moment, for example `WiFi/BT coexistence: on since 21:04
(1/30000/20000)`. A state starting with `on` (also `on by the chip's own settings`) means it was in
effect. Anything else (`off`, `pending`, `waiting`, `error`, `mode on, rest pending`) means it was
not, or only partly.

## AirKeys says "Another Bluetooth setting overrides it"

Another `bluetooth.service` setting on the CardputerZero (a drop-in file, for example from
`systemctl edit bluetooth`) decides how `bluetoothd` starts, so AirKeys' setup has no effect.
Run `systemctl cat bluetooth` to see which file it is. Then either remove that file or add
`--noplugin=input` to its `ExecStart=` line, and run the Bluetooth setup again. If the message
appears when restoring normal Bluetooth, that file is what keeps the input plugin off: remove
`--noplugin=input` from it (or the whole file) and restart Bluetooth.

## My Bluetooth keyboard/gamepad no longer connects to the CardputerZero

Only *classic* Bluetooth keyboards, mice and gamepads can have this problem; BLE ones and Bluetooth
audio are not affected.

- **If the Bluetooth setup is done** (Menu > Devices > **Bluetooth setup** says *Done*), classic ones
  can't connect *to* the CardputerZero. Undo it: press Enter on that row, or run
  `sudo airkeys-zero-bluetooth disable`. AirKeys normally works without it.
- **Without the setup**, a classic one comes to AirKeys when it reconnects, and AirKeys asks Bluetooth
  to call it back. If it does not come back, connect it from the CardputerZero's Bluetooth settings.
  One that only connects by itself, and answers no call, may not connect while AirKeys is installed:
  uninstall AirKeys Zero to use it.

## The PC lists the CardputerZero as a speaker

That's the CardputerZero's own Bluetooth audio (A2DP), not AirKeys. If the PC switches its sound
to it, pick your usual output again: on Windows in **Settings > System > Sound > Output** (or from
the speaker icon in the taskbar), on Linux in the sound settings. Sound sent to the CardputerZero
shares its radio chip with AirKeys and with the CardputerZero's WiFi. With WiFi/BT coexistence off,
it froze the Bluetooth chip within minutes in our tests; with coexistence on (the default) the
sound played well and the chip did not freeze (see
[above](#airkeys-stops-typing-or-cant-connect-bluetooth-chip-not-responding)). Keep coexistence on
if you want to use the CardputerZero as a speaker.

## The air mouse stutters or the CardputerZero's sound crackles

Check that **WiFi/BT coexistence** in AirKeys' Menu > Devices says *On*. With it off, the
CardputerZero's own WiFi corrupts Bluetooth frames whenever it is busy: the pointer stops for a
moment, a drag can drop, and sound sent to the CardputerZero crackles. In our tests that meant
hundreds of corrupted frames a minute while the PC sent its sound to the CardputerZero, and none
with coexistence on. The kernel logs each one; to count them since the last restart:

```sh
sudo journalctl -k -b | grep -c 'Unexpected continuation frame'
```

If the row says *On* and the count still grows, look at `airkeys-zero-bluetooth coex-status` (see
the next section). With coexistence on, Bluetooth also has to wait its turn now and then, so a
pointer that is only a little uneven, with no such errors, is not something coexistence changes.

## The "WiFi/BT coexistence" menu row

The row (the last of Menu > Devices) is there only on a CardputerZero's built-in WiFi chip. Its
value and the line below it say:

| Row | Line below | What it means |
| --- | --- | --- |
| *On* | *WiFi and Bluetooth take turns on one radio.* | In effect. |
| *On* | *Applies when the built-in WiFi connects.* | The WiFi is not connected (off, or on but not connected to a network). The chip keeps two of the three values only when they are set while the WiFi is connected, so the service sets them as soon as it connects. Nothing to do. |
| *On* | *The WiFi chip already has it on.* | The chip had coexistence on before AirKeys (set by hand, or a future chip settings file), so AirKeys leaves it alone and cannot turn it off. |
| *Off* | *WiFi and Bluetooth take turns on one radio.* | You turned it off. Enter turns it on again. |
| *Pending* | *Not in effect yet: it keeps trying.* | The service runs but the chip did not take the setting (all of it, or two of the values while the WiFi is connected), or it keeps being changed back. The service tries again after 5 s, 30 s and 2 minutes, then every 10 minutes; if the values are changed back more than 20 times in an hour, it pauses for at least 10 minutes. Enter only says so. |
| *Pending* | *Not in effect yet: Enter tries again.* | The service is not running (it failed, or it was stopped). Enter starts it again, through sudo, like `sudo airkeys-zero-bluetooth coex-on`. |

The coexistence service is started whenever AirKeys' Bluetooth service starts. An install or update
restarts it only if it is already running; it never starts it by itself. Stopping Bluetooth or
AirKeys' service does not stop it. After a restart of the CardputerZero with AirKeys' service
disabled (or Bluetooth off), it does not start, and the row says *Pending* with *Not in effect yet:
Enter tries again.*: Enter starts it. To see what happened:

```sh
airkeys-zero-bluetooth coex-status                     # what the service last reported (no sudo)
journalctl -u airkeys-zero-coex -n 30 --no-pager       # the service's log
cat /run/airkeys-zero-coex/status.json                 # its full report
```

What turning it off or on can answer:

| Message | What it means |
| --- | --- |
| *WiFi/BT coexistence on* | Done. |
| *Saved: applies when WiFi connects* | It is on, and the service sets the rest when the built-in WiFi connects. |
| *WiFi/BT coexistence off* | Done: the chip has its own values back. (Turned off while the WiFi is not connected, only the setting that turns coexistence on or off goes back at once: the chip keeps two values only when they are set while the WiFi is connected. Those two stay AirKeys' until the CardputerZero restarts, which changes nothing, because coexistence off does not use them.) |
| *Off; fully once the Cardputer restarts* | It is off from now on, and its service does not run again, but the chip could not take its own values back right now (for example it did not answer). They come back when the CardputerZero restarts. Harmless meanwhile: the chip just keeps coexistence on until then. |
| *The change could not be applied.* | Turning it on did not work. AirKeys keeps working as before. `journalctl -u airkeys-zero-coex` (and `sudo airkeys-zero-bluetooth coex-on` in a terminal) says why. If the service is running and keeps trying by itself, AirKeys says *Not in effect yet: it keeps trying.* instead and goes back to the menu. When turning it off, it means nothing could be changed at all. |
| *Only for the CardputerZero's own WiFi.* | Turning it on: no CardputerZero WiFi chip was found, so nothing was changed. |
| *It took too long; it may still be applying.* | Turning it on: sudo or the helper did not finish within a minute. Open Menu > Devices again in a moment: the row shows how it ended. (Turning it off says *Off; fully once the Cardputer restarts* instead.) |

The password and sudo messages are the same as for the
[Bluetooth setup](#airkeys-says-bluetooth-setup-needed). If your user may not use sudo, an
administrator can run `sudo airkeys-zero-bluetooth coex-off` or `coex-on`. While AirKeys is
restarting the Bluetooth chip or installing an update, the row only says it is busy: try again
when it has finished.

## WiFi and Bluetooth share one radio

The CardputerZero's WiFi and Bluetooth share one 2.4 GHz radio. With WiFi/BT coexistence on, the
chip takes turns between them, so that Bluetooth stays steady (for example while the PC sends its
sound to the CardputerZero). If you want to try the WiFi without it for a while, turn coexistence
off in Menu > Devices and on again afterwards; Bluetooth is less steady meanwhile. A 5 GHz USB
WiFi adapter avoids the shared radio altogether.

## No update notice appears

- The check runs only while AirKeys is open, at most once a day (an hour later after a failed
  attempt), and only while **Check for updates** (Menu > General) says *Auto*. It waits while you
  are in mouse mode, on the pairing, setup or update screens, or while the CardputerZero has no
  network connection.
- The notice is shown once per version, on the main screen or the menu while the screen is on. The
  green **↑ X** badge in the header and the **Update to X** menu item stay afterwards.
- To check right away, press Enter on Menu > General > **Check for updates**.
- A new version still under review in the Store is offered only once it is approved.
- AirKeys never offers again a version whose download failed its checks: update from the Store app.
  From then on that version shows as **AirKeys X is in the Store**.
- A yellow **AirKeys X is in the Store** at the top of the menu (and the one-time notice *AirKeys
  X: use the Store app*) means the Store has a newer version that AirKeys cannot install by
  itself: update it from the Store app (see *Check for updates* below). On Gh0st OS it is always so:
  apps have no administrator rights there.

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

## The update screen

One bar shows how far the whole update is, with its percentage beside it; the line above says what
it is doing: *Checking the Store…*, *Starting the installer…* (sudo), *Downloading X…* and
*Checking the download…*, *Preparing the install…*, *Installing…* and *Restarting AirKeys…*. The
download and the installation also show their own percentage next to their name. When a step has
nothing to report, the bar keeps creeping forward slowly and jumps ahead when real progress
arrives; it stops a little short of the end of each step until that step is done, and never goes
back.

*This can take a minute; it is normal* appears when a step takes much longer than usual: for example
*Preparing the install…* while `apt-get` reads all the system's package lists (it is only used when
the new version needs a package that is not installed yet; otherwise `dpkg` installs it straight
away), while another installation holds the package system (AirKeys waits up to 2 minutes for it),
or a download on a slow network. It also appears when a step's own percentage has not moved for a
while, for example while `apt-get` finishes its follow-up jobs after installing. Keep the
CardputerZero on and wait; once sudo has started the installer, nothing stops it.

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
| *The installation failed.* | `dpkg` or `apt-get` could not install the package (for example a missing dependency, no free space, a failing installation script, or it would have had to remove another package, which AirKeys never lets it do). AirKeys never tries to repair the package system by itself. | Look at the logs below. If the old version is still installed (*Update to X* is still in the menu), you can simply try again. Otherwise the package may be half installed: update from the Store app, or over SSH run `sudo dpkg --configure -a` and `sudo apt-get -f install`. |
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
- Or download the package from the
  [releases page](https://github.com/nikeon6/airkeys-zero/releases) and run
  `sudo apt install ./airkeys-zero_X_arm64.deb` on the CardputerZero
  (`airkeys-zero_X_all.deb` for versions before 0.3.0).

## Ctrl+Alt+V does not dictate

Ctrl+Alt+V dictates only while **Dictation** (Menu > Voice dictation) says *Spanish* or *English*;
with *Off* it goes to the PC as before. With dictation on:

| What you see | What it means |
| --- | --- |
| The download screen (*The … model: … MB, once.*) | The chosen speech engine has no model for that language yet: the first time, and also after you change **Voice engine** in the Voice dictation menu. Enter downloads it (see [The voice model download fails](#the-voice-model-download-fails)). |
| *Pair a PC first* | Dictation types on a paired PC: pair one first. |
| *Bluetooth service stopped*, *AirKeys' service is not running*, *Bluetooth is off: turn it on in Settings* or *Bluetooth setup needed* | The same as without dictation: see [The PC does not find "AirKeys Zero"](#the-pc-does-not-find-airkeys-zero). |
| *Disconnected* and *Enter connect · Esc menu* | You disconnected the PC in AirKeys, and dictation does not call it either. Press Enter to connect it, then Ctrl+Alt+V. |
| *Could not connect to …* | The PC was not connected, AirKeys called it for 20 seconds and it did not connect. Wake the PC, check that its Bluetooth is on, or press a key to reconnect and try again. |
| *Restart AirKeys to dictate* | See [below](#restart-airkeys-to-dictate). |
| *Pause the HDMI desktop?*, *What pauses while you dictate?* or *Low memory for dictation* | Memory screens shown before the model loads: see [Memory and the HDMI desktop](../README.md#memory-and-the-hdmi-desktop) and [below](#low-memory-for-dictation-or-dictation-stopped-low-memory). The list of the *other apps' services* they mention is in [Also pause other apps](../README.md#also-pause-other-apps). |

## "Restart AirKeys to dictate"

AirKeys was updated while it was open (for example from the Store app or with `apt`), so the app
that is running and the parts just installed are different versions: the speech process, or the
Bluetooth service, which types the dictated text. (A speech process that answers for another speech
engine than the one chosen counts as a different version too.) Close AirKeys (Ctrl+Alt+Q) and open
it again from APPLaunch. If it still says so, the Bluetooth service is still the old one: restart it
with `sudo systemctl restart airkeys-zero`, or restart the CardputerZero.

## The voice model download fails

Each model comes from AirKeys Zero's own releases on GitHub, over HTTPS: `voice-models-2` for the
*Accurate* engine's models, `voice-models-1` for the *Light* engine's (`github.com`, which hands the
download to `release-assets.githubusercontent.com`). The download screen names the model, its size
and its licence (*AirKeys Zero's own GitHub release · MIT*, or *Apache-2.0*), and says what went
wrong; Enter tries again and Esc goes back.

| Message | What it means | What to do |
| --- | --- | --- |
| *No connection: could not download.* | GitHub could not be reached: no network, no DNS, a wrong date and time (HTTPS needs them), missing CA certificates, or a network that reaches the internet only through a proxy (AirKeys does not use proxy settings). | Check the network, the date and time and `sudo apt install ca-certificates`, then Enter. A network that blocks GitHub cannot get any model. |
| *Not enough space: free 71 MB, retry.* | Installing needs that much free space on the SD card, because the download and the unpacked model are both there for a moment: 71 MB for *Accurate*'s Spanish model, 96 MB for its English one, 110 and 122 MB for *Light*'s. | Check with `df -h ~`, free some space (deleting a model you no longer use, in the Voice dictation menu, also helps), then Enter. |
| *The download is not the expected file: retry.* | What arrived does not have the size or SHA-256 AirKeys expects, or a file inside it does not match: for example a download cut short, or a network login page instead of the file. Nothing was installed. | Enter. If it keeps happening on a good network, please [open an issue](https://github.com/nikeon6/airkeys-zero/issues). |
| *The model could not be installed.* | Anything else, for example the models folder cannot be written. | Check that `~/.local/share/airkeys-zero` belongs to your user (`ls -ld ~/.local/share/airkeys-zero`), then Enter. |
| *Download cancelled* | You pressed Esc. What was downloaded is deleted. | Nothing. |

A download that was cut off (for example the CardputerZero switched off) leaves nothing usable:
AirKeys removes its leftovers at the next attempt. AirKeys only installs models it downloaded and
checked itself; a model copied by hand into that folder is not used.

## "Microphone unavailable"

*Microphone unavailable: another app using it?* (or the toast *Microphone unavailable*) means the
recorder did not start, stopped, or gave no sound for 3 seconds. AirKeys records through PipeWire
with `pw-record`.

- Another program may be using the microphone: close it and try again.
- Check that `pw-record` is there, `ls -l /usr/bin/pw-record` (Debian package `pipewire-bin`), and
  that PipeWire runs for your user: `systemctl --user status pipewire`.
- To try the microphone without AirKeys, over SSH as your user: `pw-record --rate 16000 --channels 1
  /tmp/mic-test.wav`, speak, press Ctrl+C, copy the file to your PC to listen to it (for example
  with `scp`), then delete it with `rm /tmp/mic-test.wav`.
- The level meter on the dictation screen shows the level after AirKeys' own
  [automatic level](../README.md#microphone-level), which raises a quiet voice up to 16 times. If it
  still hardly moves while you speak, the input volume is very low or muted. AirKeys never changes
  it; check it in PipeWire, for example with `wpctl status` and
  `wpctl get-volume @DEFAULT_AUDIO_SOURCE@`.
- AirKeys does not record through ALSA (`arecord`): on the CardputerZero that gave only noise in our
  tests.

## "Falling behind: pause a moment so it catches up"

*Falling behind: pause a moment so it catches up* shows while you dictate with the *Accurate*
engine (the default) when recognition is more than 2.5 seconds behind your voice. Dictation goes
on: pause for a moment between sentences and recognition catches up, and the line goes away. Only
if it gets about 24 seconds behind does AirKeys end the dictation, as Ctrl+Alt+V does, and say *It
fell behind: try the Light engine*: the microphone closes, what it already heard is still typed,
and the model stays loaded. Nothing you said is lost.

*Accurate* needs all four of the CardputerZero's processor cores while you speak, and only just
keeps up with your voice with all of them. Speaking for a long time without a pause makes it fall
behind, and so does anything else that keeps the processor busy: another app on the CardputerZero,
the HDMI desktop when it is not paused, or an installation running in the background.

- **Pause between sentences**: a second or two is enough for it to catch up.
- **If it keeps falling behind, switch to *Light***: Menu > Voice dictation > **Voice engine** →
  *Light*. It needs about half of one core, but makes more mistakes. The next Ctrl+Alt+V offers to
  download its model the first time (40 MB for Spanish, 41 MB for English). You can switch back at
  any time; each engine keeps its own models.
- **Or free the processor**: close other apps on the CardputerZero (`top` over SSH shows what uses
  it), and leave **Pause desktop** on *Always*. (**Also pause other apps** frees memory, not
  processor time: in our measurements its services used almost none.)
- Up to about a second behind is normal with *Accurate*: it recognizes in 1-second steps, so the grey
  words change about once a second. While it is behind it takes steps of up to 2 seconds (less
  processor per second of speech), so the grey words may change less often until it catches up.
- What you said while the model loaded is typed late at first, and does not count as falling behind
  while recognition catches up with it. If it does not catch up at all, the line shows within
  about 25 seconds of the model being ready (15 with *Light*).

With *Light*, falling behind shows as *Slow: the Cardputer is short of memory* instead: see the next
section.

## Dictation is slow or the text arrives late

- **The engine.** With *Accurate*, a phrase is typed about 2 seconds after you stop speaking (at
  most about 4 in our tests), and the grey words change about once a second. *Light* is quicker on
  a short phrase (about 1.3 seconds), but when your pause between two phrases is short it joins
  them and types both together, later. If *Accurate* falls behind, see
  [above](#falling-behind-pause-a-moment-so-it-catches-up).
- **Memory.** With the CardputerZero's HDMI desktop running, the text arrived 7 to 11 seconds after
  the speech in our first tests (with *Light*); with it paused, 2 to 4 seconds. Leave **Pause
  desktop** on *Always* (the default), or press Enter on *Pause the HDMI desktop?*. With *Light*,
  *Slow: the Cardputer is short of memory* means recognition is more than 1.5 seconds behind;
  dictation goes on, and stops only about 24 seconds behind. What you said while the model loaded
  does not count while recognition catches up with it.
- *HDMI screen in use: desktop not paused* and *Desktop in use over VNC/RDP: not paused*: the
  desktop is never paused while an HDMI screen or a VNC/RDP viewer is connected. Unplug it or
  disconnect the viewer while you dictate.
- *Low free RAM: it will be slower*: close other apps on the CardputerZero, or let the desktop pause
  (**Pause desktop** on *Always*, with no HDMI screen or VNC/RDP viewer connected) and, with it,
  **Also pause other apps** (on by default, or Enter on the choice before the first pause: up to
  about 12 MB more free memory in our measurements; it never pauses anything without the desktop; if
  the desktop is already paused, it applies from the next pause: close and open AirKeys again, or
  set **Pause desktop** to *Never* and back). Each model needs its own amount of free memory: about
  140 MB for *Accurate* in Spanish and 175 MB in English, 125 and 150 MB for *Light*.
- **The first dictation** after AirKeys opens, or 5 minutes after the last one, loads the model:
  several seconds (3.5 to 7 with *Accurate*, 7 to 10 with *Light*), more when memory is short. Speak
  anyway: it is typed once the model is ready. With *Accurate*, that text then catches up with your
  voice only gradually: if you want each phrase right away, wait for *Listening in …* before you
  speak.
- **Long phrases** are typed at around 35 to 40 characters a second; meanwhile the screen says
  *Typing on the PC…*.

## "Low memory for dictation" or "Dictation stopped: low memory"

Before it loads the model, AirKeys checks that the CardputerZero has enough free memory, so that it
never freezes. *Low memory for dictation* says how much is free and how much dictation needs, and
why:

| Second line | What to do |
| --- | --- |
| *not enough, even with the desktop paused.* | Close other apps on the CardputerZero (`free -m` and `top` over SSH show what uses memory) and try again. |
| *not enough without pausing the desktop.* | **Pause desktop** is *Never*, and pausing would be enough: set it to *Ask* or *Always* (Menu > Voice dictation > Pause desktop). |
| *with HDMI on, the desktop keeps running.* | Unplug the HDMI screen, or close other apps. |
| *with VNC/RDP on, the desktop keeps running.* | Disconnect the VNC or RDP viewer, or close other apps. |
| *not enough to load the model.* | The desktop cannot be paused here (no LightDM, or it is already stopped): close other apps. |

A last line *Or try the Light engine in the menu.* (or *the Accurate engine*) means that the other
engine's model would load with the memory there is now: Menu > Voice dictation > **Voice engine**.
AirKeys never switches engines by itself.

How much dictation needs depends on the model, that is, on the language and the **Voice engine**:
about 140 MB for *Accurate* in Spanish and 175 MB in English, 125 and 150 MB for *Light*. So when
memory is short:

- choose *Light* (Menu > Voice dictation > Voice engine), which needs less;
- leave **Also pause other apps** on (the default, and Enter on the choice before the first pause),
  which frees up to about 12 MB more when the desktop is paused (the screen's *It frees ~45 MB*
  counts only the desktop). If you chose the desktop only (D), turn it on in the menu: a running
  pause is never redone, so it applies from the next pause; close and open AirKeys again, or set
  **Pause desktop** to *Never* and back, before you dictate.
- to see why it was refused, or why it is slow: the app's log (see [Logs](#logs)) has a line *voice:
  memory guard: … MB available, zram … MB free, …, need … MB …: ok|tight|refuse* each time it
  decides whether to load a model, and *voice: model ready: load … s, rss … MB, peak … MB, …* once
  it has loaded, with the free memory when the load started.

*Dictation stopped: low memory* means memory ran short while the model was loaded: the swap on the
SD card started to fill, the system stalled on memory, or less than 24 MB were free; then AirKeys
unloads the model at once (a paused desktop stays paused until AirKeys closes). It also shows when
the desktop came back under a model that would not have loaded next to it: then the dictation ends
as with Ctrl+Alt+V, what it already heard is still typed, and only then is the model unloaded (at
once if it was still loading). With *Light* it also means recognition fell about 24 seconds behind:
then the dictation ends the same way, and the model stays loaded. *The recognizer stopped
(memory?).* means the speech process was stopped from outside, most often because the system ran out
of memory, or that it did not close the microphone in time at the end of a dictation (2
seconds, longer for a speech process that was already slow, up to about 10), so AirKeys stopped it
(what it had not typed yet is lost); the [logs](#logs) say how it ended.

## "The recognizer failed: see Troubleshooting"

The speech process could not start, or ended with an error. What it had not typed yet is lost; the
keyboard and the mouse keep working. Press Ctrl+Alt+V to try again. If it fails again:

1. Close AirKeys (Ctrl+Alt+Q) and open it again.
2. In the Voice dictation menu, delete the model and download it again, or choose the other **Voice
   engine**.
3. Install AirKeys Zero again from the Store. It only loads its speech libraries if nobody else can
   change them, so a copy with other permissions is refused.

The reason is in AirKeys' [log](#logs), in the line `voice: the worker exited (…)`. If none of this
helps, please [open an issue](https://github.com/nikeon6/airkeys-zero/issues) with that line.

## Dictation gets words wrong

- Check **Dictation** (Menu > Voice dictation): it is the language you speak, and it does not follow
  the screen's language.
- Check **Voice engine** in the Voice dictation menu: in our Spanish test *Accurate* (the default)
  got about 95 % of the words right, *Light* 85 to 90 %. If you use *Light*, try *Accurate*.
- The models are small enough to run on the CardputerZero. Short words, names and foreign words are
  the usual mistakes. Speak at a normal pace, close to the CardputerZero, with little noise around,
  and pause between phrases. There is no need to raise your voice: AirKeys sets the microphone
  level by itself ([Microphone level](../README.md#microphone-level)).
- *Cardputer*, *AirKeys* and *M5Stack* are put right when the recognizer gets them wrong in the
  usual ways, on screen and in what is typed ([Product names](../README.md#product-names)). That
  works on whole words only. In English, *air kiss* is typed as `AirKeys` too.
- *Accurate*'s own punctuation is removed on purpose: say the punctuation you want (*comma*,
  *period*…), as with *Light*.
- Numbers come as words (*veintitrés*, *twenty three*).
- A command typed as words is on purpose: commands that press Enter only count at the end of a
  phrase, editing commands only on their own, a command right after *el*, *la*, *un*, *a*, *en*…
  (*the*, *a*…) or before *de* / *of* is a word, and, with *Light*, when the recognizer is not sure
  of every word of such a command, it types the words. See
  [Spoken commands](../README.md#spoken-commands).
- With *Light*, a phrase of one word that the recognizer is unsure of (usually a click or a noise)
  is not typed.
- *Accurate* does not say how sure it is of each word: with it a lone word is always typed, and a
  command where it is allowed always counts. Say commands deliberately, and use *scratch that* if
  one was misheard.
- *Scratch that* / *borra eso*, said on its own within 30 seconds, deletes the last phrase.

## Dictated accents, ñ, ¿ or ¡ come out wrong

- **PC keyboard layout** in AirKeys (Menu > PC keyboard) must match the PC. With *English (US)*,
  Spanish dictation types no accents on purpose (`á` → `a`, `ñ` → `n`, no `¿` `¡`), and the
  dictation screen says so: set the PC and AirKeys to *Spanish (Spain)* to get them.
- The Latin American Spanish layout is not supported: accented letters come out as other characters.
  Add the *Spanish (Spain)* layout on the PC and use it while you dictate.
- On Linux the PC's layout must be *Spanish* or *Spanish (Windows)*: with *Spanish (no dead keys)*,
  `á` comes out as `´a`.
- Capital letters follow the PC's Caps Lock as the PC reports it.

## A spoken "new line" sent my chat message

*Nueva línea*, *salto de línea*, *nuevo párrafo*, *punto y aparte*, *new line* and *new paragraph*
press **Enter**, and in chat apps (and many message boxes) Enter sends the message; in a terminal it
runs the command. They only count as the last words of a phrase, so a sentence that merely contains
them is typed as words. If you do not want to press Enter by voice, do not end a phrase with them,
or turn **Spoken commands** off in the Voice dictation menu (then no command works, and every word
is typed as it is).

## "Nothing to delete: you typed since"

*Borra eso* / *scratch that* only deletes the last phrase of the current dictation, and only if it
was fully typed less than 30 seconds ago and nothing else was typed or clicked through AirKeys after
it (another editing command, a key, a click, or a phrase that was cut off). AirKeys never sends
Backspaces blindly. Delete it by hand instead, or with *borra palabra* / *delete word*.

## The PC disconnected while dictating

- *Paused: PC disconnected*: the microphone is off. *Not typed: "…"* shows what the PC never got.
  **Enter** reconnects, types it (if it is less than 60 seconds old) and listens again; **Esc** ends
  dictation.
- *Cut off: check the PC*: a phrase was cut halfway. Check what arrived; AirKeys does not type it
  again, so it is never typed twice.
- *Keys not sent: typing was cut off*: keys you pressed while a phrase was on its way were waiting
  for it, and were dropped when its typing was cut off (so they never land in the wrong place). Press
  them again.
- *Typing stopped*: you pressed Esc while a phrase was being typed.

## Dictation stops by itself

| Message | Why |
| --- | --- |
| *Dictation stopped: no speech heard* | 15 seconds without new words (the last 5 seconds count down). |
| *Dictation stopped: 3 min limit* | One dictation lasts at most 3 minutes (the last 10 seconds count down), so noise or a TV never keeps the microphone on. Start it again to go on. |
| *Dictation stopped: low memory* | See [above](#low-memory-for-dictation-or-dictation-stopped-low-memory). |
| *It fell behind: try the Light engine* | Recognition with *Accurate* fell about 24 seconds behind your voice: see [above](#falling-behind-pause-a-moment-so-it-catches-up). |
| *HDMI plugged in: dictation stopped* | An HDMI screen was plugged in while the desktop was paused: the dictation finishes (what it heard is typed), the model is unloaded and the desktop comes back. |
| *Could not connect to …* | See [Ctrl+Alt+V does not dictate](#ctrlaltv-does-not-dictate). |

## "Could not pause the desktop"

AirKeys tried to pause the HDMI desktop and could not. If memory is enough without the pause,
dictation goes on (more slowly); otherwise it does not start. If the pause itself failed or took too
long (the desktop may still be stopping and will start again), dictation does not start this time,
so that the model never loads while the desktop restarts; the next Ctrl+Alt+V waits for it
(*Waiting for the desktop…*, up to 15 seconds) and dictates without the pause when memory is enough.
The first dictation right after AirKeys starts waits the same way if the last pause is still ending
(AirKeys opened again just after closing it, or after an update), and also if LightDM is simply not
running (stopped by hand, or failed), which AirKeys cannot tell apart; with **Pause desktop** on
*Never* it does not wait.
Common reasons:

- an HDMI screen, or a VNC or RDP viewer, is connected to the CardputerZero's desktop;
- the system does not use LightDM, or the desktop is already stopped or paused;
- LightDM did not stop within 20 seconds (it is started again; `journalctl -u lightdm` says why);
- sudo needs a password and it was wrong three times (*Wrong password*), or your user may not use
  sudo;
- `/usr/bin/sudo` or `/usr/bin/airkeys-zero-desktop` is missing: reinstall AirKeys Zero.

With **Also pause other apps** on, AirKeys waits up to 55 seconds for the pause (30 without it). One
of those services that does not stop never makes the pause fail: it just keeps running, and AirKeys
logs what systemctl said (see [Logs](#logs)).

`airkeys-zero-desktop status` (no sudo) prints what the helper sees: `available`, `paused`, `hdmi`,
`inactive` (no LightDM desktop running) or `unsupported`. The pause's own log:
`journalctl -u airkeys-zero-desktop-pause`.

## The HDMI desktop did not come back

It stays paused while AirKeys is open, from your first dictation, with no time limit, and comes
back by itself when you close AirKeys, set **Pause desktop** to *Never* (Menu > Voice dictation),
plug in an HDMI screen, or if AirKeys stops responding for about 5 minutes (AirKeys tells the
pause it is still there every 30 seconds). The menu's **Pause desktop** row says *Paused now · back
when you exit AirKeys* while it is paused. To bring it back right away:

```sh
sudo airkeys-zero-desktop resume       # ends AirKeys' pause (other paused apps come back too)
sudo systemctl start lightdm           # if LightDM is still stopped
```

Restarting the CardputerZero always brings it back: the pause changes nothing on disk.

## RaspyJack, Desk Mode, caddy or lldpd did not come back

With **Also pause other apps** on, AirKeys pauses those services together with the HDMI desktop, and
they come back by themselves with it (*HDMI desktop and other apps resumed*): systemd starts again
exactly the ones that were running when the pause started, in reverse order, and tries once more if
one fails to start. Services that were not running then are never touched, and neither is one that
other running services need (stopping it would stop them too, and they would not come back): that
one keeps running, and AirKeys' log says *left running: other running services need it*.

If one is still stopped after the desktop came back:

```sh
systemctl status raspyjack-device      # or raspyjack-webui, caddy, cz-desk-mode, lldpd
journalctl -u raspyjack-device -n 50   # why it did not start
sudo systemctl start raspyjack-device  # start it by hand
```

Restarting the CardputerZero also starts them as always: they are never disabled. If you need them
running while you dictate, turn **Also pause other apps** off (Menu > Voice dictation). If they are
paused right now, that applies from the next pause: to have them back at once, set **Pause desktop**
to *Never* (and back to *Always* if you want the desktop paused again), or close AirKeys. A task
RaspyJack was running in the background stops with its service, as it would with any stop of that
service.

## Apps on the HDMI desktop closed

That is what the pause does: it stops LightDM and the desktop session it started, with every app
open on it (they are closed, not frozen). AirKeys said so on the one-time choice before the first
pause and announces each pause. If you use apps on that desktop, set **Pause desktop** to *Ask* (it
asks only when memory is short) or *Never* (Menu > Voice dictation > Pause desktop). The background
services that **Also pause other apps** adds (on by default, or as you chose before the first pause)
are only stopped while the pause lasts:
see [above](#raspyjack-desk-mode-caddy-or-lldpd-did-not-come-back).

## Logs

```sh
journalctl -u airkeys-zero -n 100 --no-pager                                  # Bluetooth service
journalctl --user -u APPLaunch.service -n 200 --no-pager | grep -i -A5 airkeys   # screen app
journalctl --user -u APPLaunch.service -n 300 --no-pager | grep 'update:'      # update check and updates
journalctl -u airkeys-zero-coex -n 50 --no-pager                              # WiFi/BT coexistence
journalctl --user -u APPLaunch.service -n 300 --no-pager | grep 'voice:'       # voice dictation
journalctl --user -u APPLaunch.service -n 300 --no-pager | grep 'desktop:'     # desktop pause (app)
journalctl -u airkeys-zero-desktop-pause -n 30 --no-pager                     # HDMI desktop pause
```

Gh0st OS keeps no logs until you turn them on in its Settings app (**Privacy → Logs**).

The voice dictation lines say what failed (error codes, and the speech engine's own messages
when it stops) and numbers about memory and the model (the memory guard's verdict, the model's
load time and size, each dictation's end), never what you said.
