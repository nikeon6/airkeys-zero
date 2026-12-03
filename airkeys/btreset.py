"""Restart a Bluetooth controller that stopped answering (root side).

On the CardputerZero the Bluetooth chip, a Broadcom BCM4343A2, sits on a
UART: the kernel's hci_uart_bcm serdev driver runs it (device "serial0-0"
under /sys/bus/serial/drivers/hci_uart_bcm, adapter hci0). On real hardware
the chip stopped answering HCI commands on PC links that had been up for a
while, at times noticed only when airkeysd restarted during a package
install ("command 0x0c24 tx timeout"; see daemon.py, "is the controller
alive?"). bluetoothd and airkeysd kept running, but nothing reached the PC
until the chip was reset. Unbinding the driver from the device and binding
it again reloads the chip's firmware without restarting the CardputerZero,
and bluetoothd and airkeysd pick up the new adapter by themselves.
/usr/bin/airkeys-zero-bluetooth runs this module as root for two actions:

    reset   rebind every Bluetooth controller on a UART. The app runs
            "airkeys-zero-bluetooth reset-controller" through sudo when
            airkeysd says the chip is stuck: by itself with "sudo -n" (at
            most twice an hour), or when the user presses Enter on
            "Enter: restart the chip".
    check   ask each one for its version, and rebind only one that does not
            answer twice in a row. This is "check-controller", which the
            package's postinst schedules after an update restarted airkeysd.

Nothing comes from the caller: there is no argument besides the action, and
the driver and device names written to sysfs are read from sysfs and checked
first. Sysfs is an object only so that the tests can use a fake tree; main()
always uses the real /sys.
"""

import collections
import errno
import os
import re
import socket
import sys
import time

from . import hidp

SYSFS = "/sys"
OK, FAILED, USAGE, NOT_UART = 0, 1, 2, 5    # exit statuses (btsetup.run_helper reads 5)
PROBE_SECONDS = 3.0     # how long one probe waits for the controller's answer
PROBE_STRIKES = 2       # probes in a row without an answer before a check resets it
# Between unbind and bind, as in the manual recovery that worked on the device.
UNBOUND_SECONDS = 2.0
BIND_TRIES = 3          # a bind refused for a moment is tried again, 1 s apart
WAIT_SECONDS = 15.0     # for the adapter to come back after bind
POLL_SECONDS = 0.25

_HCI = re.compile(r"hci(\d{1,4})\Z")
_DRIVER = re.compile(r"hci_uart_[a-z0-9_]{1,32}\Z")
_DEVICE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")
_DRIVERS = ("bus", "serial", "drivers")     # serdev (UART) drivers, under the sysfs root

# A Bluetooth adapter on a UART: "hci0", 0, "hci_uart_bcm", "serial0-0".
Controller = collections.namedtuple("Controller", "hci index driver device")


def log(text, problem=False):
    """One line for the journal (check-controller runs in a transient
    systemd unit) or for the app's log (reset-controller, through sudo:
    problems go to stderr, which the app logs when the helper fails)."""
    print("airkeys-zero-bluetooth: " + text, file=sys.stderr if problem else sys.stdout, flush=True)


class Sysfs:
    """The few sysfs operations a reset needs, under `root`: /sys, or a fake
    tree in the tests."""

    def __init__(self, root=SYSFS):
        self.root = root

    def _path(self, parts):
        return os.path.join(self.root, *parts)

    def listdir(self, *parts):
        return os.listdir(self._path(parts))

    def readlink(self, *parts):
        return os.readlink(self._path(parts))

    def lexists(self, *parts):
        return os.path.lexists(self._path(parts))

    def write(self, value, *parts):
        """Write a driver's bind or unbind attribute. These are plain files,
        so a symlink there is refused (O_NOFOLLOW) instead of followed."""
        flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        fd = os.open(self._path(parts), flags)
        try:
            os.write(fd, value.encode("ascii"))
        finally:
            os.close(fd)


def adapters(sysfs):
    """Names of the Bluetooth adapters (hciN) sysfs lists, by index."""
    try:
        names = sysfs.listdir("class", "bluetooth")
    except OSError:
        return []
    found = [(int(m.group(1)), name) for name, m in ((n, _HCI.match(n)) for n in names) if m]
    return [name for _, name in sorted(found)]


def controllers(sysfs):
    """[Controller] for every Bluetooth adapter whose device is bound to a
    UART HCI driver (/sys/bus/serial/drivers/hci_uart_*), by adapter index.
    Only the links' own text is read, not followed. Each name is checked
    before it is used: the driver must be an hci_uart_* driver on the serial
    (serdev) bus, and the device name must be plain and listed in that
    driver's directory, i.e. bound to it."""
    found = []
    for hci in adapters(sysfs):
        try:
            device = sysfs.readlink("class", "bluetooth", hci, "device").rstrip("/").split("/")[-1]
            driver = sysfs.readlink("class", "bluetooth", hci, "device", "driver").rstrip("/").split("/")
        except OSError:
            continue                # no device, or no driver bound to it
        if (len(driver) < 4 or tuple(driver[-4:-1]) != _DRIVERS or not _DRIVER.match(driver[-1])
                or not _DEVICE.match(device)
                or not sysfs.lexists(*_DRIVERS, driver[-1], device)):
            continue                # e.g. a USB adapter (btusb): not ours to rebind
        found.append(Controller(hci, int(hci[3:]), driver[-1], device))
    return found


def hci_socket(index):
    """A raw HCI socket on adapter number index."""
    s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
    try:
        s.bind((index,))
    except OSError:
        s.close()
        raise
    return s


def probe(index, timeout=PROBE_SECONDS, open_socket=hci_socket, clock=time.monotonic):
    """Ask controller hci<index> for its version (hidp.read_local_version_command).

    ("answered", reply): it is alive. ("silent", None): the command went out
    but nothing came back within `timeout` s, as with a stuck controller.
    ("unknown", why): it could not be asked (adapter down or gone, no
    Bluetooth sockets...), which says nothing either way."""
    try:
        sock = open_socket(index)
    except (OSError, AttributeError) as e:      # AttributeError: no AF_BLUETOOTH here
        return "unknown", str(e) or type(e).__name__
    try:
        sock.setsockopt(hidp.SOL_HCI, hidp.HCI_FILTER,
                        hidp.hci_event_filter(hidp.PROBE_EVENTS, hidp.OP_READ_LOCAL_VERSION))
        sock.send(hidp.read_local_version_command())
        deadline = clock() + timeout
        while True:
            left = deadline - clock()
            if left <= 0:
                return "silent", None
            sock.settimeout(left)
            try:
                packet = sock.recv(260)
            except socket.timeout:
                return "silent", None
            if not packet:
                return "unknown", "socket closed"
            reply = hidp.local_version_reply(packet)
            if reply is not None:
                return "answered", reply
    except OSError as e:
        return "unknown", str(e) or type(e).__name__
    finally:
        sock.close()


def _bind(sysfs, c, sleep):
    """Bind c's driver to its device again. None when done, else the error."""
    error = None
    for attempt in range(BIND_TRIES):
        if attempt:
            sleep(1.0)
        try:
            sysfs.write(c.device, *_DRIVERS, c.driver, "bind")
            return None
        except OSError as e:
            if e.errno == errno.EBUSY:
                return None         # bound again meanwhile: what we wanted
            error = e
    return error


def reset(sysfs, found, sleep=time.sleep, clock=time.monotonic):
    """Rebind each controller in `found`: unbind its driver, wait
    UNBOUND_SECONDS, bind it again, then wait up to WAIT_SECONDS for its
    device to have a Bluetooth adapter again (the firmware reloads, and
    bluetoothd and airkeysd take the new adapter from there). OK or FAILED."""
    stopped = []
    for c in found:
        try:
            sysfs.write(c.device, *_DRIVERS, c.driver, "unbind")
        except OSError as e:
            log("could not stop %s (%s on %s): %s" % (c.hci, c.driver, c.device, e), True)
            continue
        log("%s stopped (%s on %s)" % (c.hci, c.driver, c.device))
        stopped.append(c)
    if not stopped:
        return FAILED
    sleep(UNBOUND_SECONDS)
    started = []
    for c in stopped:
        error = _bind(sysfs, c, sleep)
        if error:
            log("could not start %s again (%s on %s): %s; restart the CardputerZero"
                % (c.hci, c.driver, c.device, error), True)
        else:
            started.append(c)
    deadline = clock() + WAIT_SECONDS
    while started:
        back = {c.device: c.hci for c in controllers(sysfs)}
        missing = [c for c in started if c.device not in back]
        if not missing:
            for c in started:
                log("%s restarted: Bluetooth adapter %s is back" % (c.device, back[c.device]))
            break
        if clock() >= deadline:
            log("no Bluetooth adapter came back for %s within %d s; restart the CardputerZero"
                % (", ".join(c.device for c in missing), WAIT_SECONDS), True)
            return FAILED
        sleep(POLL_SECONDS)
    return OK if len(started) == len(found) else FAILED


def not_uart(sysfs):
    """Why there is nothing to reset, for the log (exit status NOT_UART)."""
    others = adapters(sysfs)
    if others:
        log("%s not on a UART: AirKeys can only restart a UART Bluetooth chip; restart the "
            "CardputerZero instead" % ", ".join(others), True)
    else:
        log("no Bluetooth adapter found: restart the CardputerZero", True)


def check(sysfs, ask=probe, reset_fn=reset):
    """check-controller: ask each UART controller for its version, up to
    PROBE_STRIKES times in a row, and rebind only those that never answer.
    One that cannot be asked (down, gone) is left alone. Returns the reset's
    status, or OK when nothing needed one."""
    found = controllers(sysfs)
    if not found:
        log("no Bluetooth controller on a UART: nothing to check")
        return OK
    stuck = []
    for c in found:
        for strike in range(PROBE_STRIKES):
            kind, detail = ask(c.index)
            if kind != "silent":
                break
            log("%s did not answer within %d s (%d of %d)"
                % (c.hci, PROBE_SECONDS, strike + 1, PROBE_STRIKES))
        if kind == "answered":
            maker = detail.get("manufacturer")
            log("%s answers" % c.hci + (" (manufacturer 0x%04x)" % maker if maker is not None else ""))
        elif kind == "unknown":
            log("%s not checked: %s" % (c.hci, detail))
        else:
            stuck.append(c)
    if not stuck:
        return OK
    log("%s not answering HCI commands: restarting it" % ", ".join(c.hci for c in stuck))
    return reset_fn(sysfs, stuck)


def main(argv=None):
    """airkeys-zero-bluetooth's reset-controller ("reset") and
    check-controller ("check"). Always the real /sys: nothing from the
    command line or the environment chooses what is written."""
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv not in (["reset"], ["check"]):
        print("usage: python3 -m airkeys.btreset reset|check (as root)", file=sys.stderr)
        return USAGE
    if (os.geteuid() if hasattr(os, "geteuid") else -1) != 0:
        log("run it as root (sudo)", True)
        return FAILED
    sysfs = Sysfs(SYSFS)
    if argv == ["check"]:
        check(sysfs)
        return OK                   # it runs unattended: what it found is in the log
    found = controllers(sysfs)
    if not found:
        not_uart(sysfs)
        return NOT_UART
    return reset(sysfs, found)


if __name__ == "__main__":
    sys.exit(main())
