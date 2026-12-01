# Troubleshooting

[Leer en español](TROUBLESHOOTING.es.md)

## Windows does not find "AirKeys Zero"

- If AirKeys says *Bluetooth setup needed*, do that first (see below).
- Open AirKeys Zero, press **Ctrl+Alt+Esc** and choose **Pair a new PC**. The CardputerZero is
  visible only while that screen shows the countdown (3 minutes).
- In Windows use **Settings → Bluetooth & devices → Add device → Bluetooth** (not "Everything
  else"), and keep the CardputerZero close to the PC.
- Check that the service runs: `systemctl status airkeys-zero` on the device. The app shows
  *Bluetooth service stopped* in red when it can't reach it.

## It was paired before but no longer connects

- Press any key in AirKeys Zero: it pages the last PC automatically, like a real Bluetooth keyboard.
- If Windows shows "Paired" but never "Connected", remove **AirKeys Zero** from Windows' Bluetooth
  devices, choose **Forget this PC** in AirKeys' menu, and pair again. (*Forget this PC* only tells
  the PC to drop its pairing when that PC is connected at that moment.)
- If you reinstalled the CardputerZero image, Windows still has an old pairing key: remove the
  device in Windows first.

## Pairing a second PC

AirKeys remembers several PCs but types on one at a time. Choosing **Pair a new PC** disconnects
the current one; the new PC becomes the active one, and cancelling pairing (Esc) reconnects the
previous PC. To switch to another remembered PC, choose **Disconnect** in AirKeys' menu (or turn off
the current PC's Bluetooth) and then click **Connect** on AirKeys Zero in the other PC's Bluetooth
settings. While a PC is connected, the others are refused.

## Symbols come out wrong (e.g. `@` types `"`)

AirKeys must know the keyboard layout Windows uses. In AirKeys' menu set **PC keyboard layout** to
**Spanish (Spain)** or **English (US)** so it matches Windows. Letters and digits work with any
layout; only the Sym-layer symbols depend on it.

## The air mouse drifts or moves the wrong way

- Put the CardputerZero down for a second and press **R** in mouse mode to recalibrate the
  gyroscope. AirKeys also corrects slow drift by itself while the device is still.
- Use **Invert axes** in the menu if up/down or left/right is reversed for the way you hold it.
- **Sensitivity** (1-10) changes the speed; Windows' own pointer speed also applies.

## The screen turns off

That's intended: after the launcher's idle time (30 s by default) AirKeys turns the backlight off
to save battery. Typing and the mouse keep working; any key turns the screen back on.

## Keys stay pressed on the PC

This should never happen (AirKeys releases everything when it changes screens, exits or loses
the connection). If it does, press and release the key again, and please
[open an issue](https://github.com/nikeon6/airkeys-zero/issues) with the logs below.

## AirKeys says "Bluetooth setup needed"

PCs can't connect to AirKeys until the one-time Bluetooth setup is done: open the menu, choose
**Bluetooth setup** and press Enter. It asks for your CardputerZero user's password (the one `sudo`
asks for); it is passed straight to `sudo` and never shown or stored. If your user may not use sudo,
an administrator can run `sudo airkeys-zero-bluetooth enable`. AirKeys asks for it each time it opens
until it is done. If you used AirKeys 0.1.0, it asks again after updating: 0.1.0 made this change by
itself, newer versions ask first.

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

## Windows lists the CardputerZero as a speaker

That's the CardputerZero's own Bluetooth audio (A2DP), not AirKeys. If Windows switches its sound
to it, pick your usual output from the speaker icon in the taskbar.

## Logs

```sh
journalctl -u airkeys-zero -n 100 --no-pager                                  # Bluetooth service
journalctl --user -u APPLaunch.service -n 200 --no-pager | grep -i -A5 airkeys   # screen app
```
