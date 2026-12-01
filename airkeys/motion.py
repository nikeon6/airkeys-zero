"""BMI270 IMU (via the kernel IIO driver) -> mouse movement.

Two pointer styles:

* air:  the gyroscope, like a TV air mouse. Turning the CardputerZero left or
        right (around the gravity axis) moves the pointer sideways; tilting it
        forwards or backwards moves it up and down. Both are measured against
        gravity, so it keeps working when the device is tilted, held upright
        or stood on a short edge.
* tilt: the accelerometer, like a joystick. The pointer keeps moving while the
        device is tilted away from the position it had when tilt started.

The gyroscope reads a small non-zero rate (bias) at rest, which would make the
pointer creep. reset() measures it once the device has been still for about a
second, and while the device rests small changes of the bias are followed. A
slow, steady turn of the hand looks much like a bias to the gyroscope alone, so
a reading that would change a known bias by a visible amount (or a first one
that is unusually large) needs several seconds of rest instead, and changing
it without R also needs a quiet accelerometer.
"""

import glob
import math
import os

IIO_GLOB = "/sys/bus/iio/devices/iio:device*"


def find_bmi270():
    for path in sorted(glob.glob(IIO_GLOB)):
        try:
            with open(os.path.join(path, "name")) as f:
                if f.read().strip() == "bmi270":
                    return path
        except OSError:
            continue
    return None


class Imu:
    """Reads raw accel/gyro channels through persistent sysfs file handles."""

    def __init__(self, path):
        self.path = path
        self.fds = {}
        for kind in ("accel", "anglvel"):
            for axis in "xyz":
                name = "in_%s_%s_raw" % (kind, axis)
                self.fds[kind + axis] = os.open(os.path.join(path, name), os.O_RDONLY)
        self.accel_scale = self._read_float("in_accel_scale")     # m/s^2 per LSB
        self.gyro_scale = self._read_float("in_anglvel_scale")    # rad/s per LSB

    def _read_float(self, name):
        with open(os.path.join(self.path, name)) as f:
            return float(f.read().strip())

    def _raw(self, key):
        return int(os.pread(self.fds[key], 32, 0))

    def gyro(self):
        s = self.gyro_scale
        return (self._raw("anglvelx") * s, self._raw("anglvely") * s, self._raw("anglvelz") * s)

    def accel(self):
        s = self.accel_scale
        return (self._raw("accelx") * s, self._raw("accely") * s, self._raw("accelz") * s)

    def close(self):
        for fd in self.fds.values():
            os.close(fd)
        self.fds = {}


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _length(v):
    return math.sqrt(_dot(v, v))


def _norm(v):
    n = _length(v)
    return (v[0] / n, v[1] / n, v[2] / n) if n > 1e-6 else (0.0, 0.0, 1.0)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _reject(v, n):
    """v with its component along the unit vector n removed."""
    d = _dot(v, n)
    return (v[0] - d * n[0], v[1] - d * n[1], v[2] - d * n[2])


def _asin(x):
    return math.asin(max(-1.0, min(1.0, x)))


def _close(a, b, tol):
    return all(abs(x - y) < tol for x, y in zip(a, b))


def _apart(a, b, angle):
    """True if the unit vectors a and b are more than angle (rad) apart."""
    return _dot(a, b) < math.cos(angle)


def _width(vectors):
    """Largest max-min difference of the vectors, on any axis."""
    return max(max(c) - min(c) for c in zip(*vectors))


class _Window:
    """Mean, spread and noise of a run of 3-axis samples (O(1) per sample)."""

    def __init__(self):
        self.n = 0
        self.time = 0.0
        self.sum = [0.0, 0.0, 0.0]
        self.sq = [0.0, 0.0, 0.0]
        self.lo = [math.inf] * 3
        self.hi = [-math.inf] * 3

    def add(self, w, dt):
        self.n += 1
        self.time += dt
        for i in range(3):
            v = w[i]
            self.sum[i] += v
            self.sq[i] += v * v
            if v < self.lo[i]:
                self.lo[i] = v
            if v > self.hi[i]:
                self.hi[i] = v

    def mean(self):
        return [s / self.n for s in self.sum]

    def spread(self):
        """Largest distance of any sample from the mean, on any axis."""
        return max(max(h - m, m - l) for h, l, m in zip(self.hi, self.lo, self.mean()))

    def std(self):
        """Largest per-axis standard deviation."""
        return max(math.sqrt(max(0.0, q / self.n - m * m)) for q, m in zip(self.sq, self.mean()))


class _Rest:
    """A run of resting gyro blocks in a row (see Pointer._track_drift)."""

    def __init__(self, gravity):
        self.gravity = gravity      # gravity when the run started
        self.time = 0.0             # s of blocks that agreed with the one before
        self.recent = []            # (mean, accelerometer quiet) of the latest blocks

    def add(self, mean, calm, keep):
        self.recent = (self.recent + [(mean, calm)])[-keep:]

    def last(self):
        return self.recent[-1][0]


class Pointer:
    """Turns IMU samples into integer mouse deltas.

    sensitivity: 1..10. invert_x / invert_y flip directions. Feed it one
    sample per tick with update(dt); it returns (dx, dy).
    """

    SIDE_AXIS = (0.0, 1.0, 0.0)    # device left-right axis in IMU coordinates
    FRONT_AXIS = (1.0, 0.0, 0.0)   # device front-back axis
    DEADZONE = 0.02         # rad/s
    TILT_DEADZONE = 0.07    # rad (~4 degrees)

    # reset() runs on a key-down (Ctrl+Alt+M, R), so the device is still being
    # jostled by the fingers: freeze and ignore the IMU for a moment first.
    SETTLE = 0.3            # s
    # A gyro alone cannot tell a resting device from one turning at a steady
    # speed, so "still" also needs gravity not to move (catches every slow
    # turn except one around gravity) and a steady rate over a long time (a
    # hand's slow turn wobbles; a bias does not).
    STILL_TILT = 0.015      # rad (~0.9 degrees): max gravity change while still
    # Gyro bias calibration: CAL_WINDOWS windows in a row in which every sample
    # stays close to its window mean and whose means agree.
    CAL_SAMPLES = 25        # samples per window (~0.25 s)
    CAL_WINDOWS = 4         # windows in a row (~1 s)
    CAL_LONG = 18           # windows (~4.5 s) for a result we have reason to doubt
    CAL_SPREAD = 0.025      # rad/s: max distance of a sample from its window mean
    CAL_STEADY = 0.003      # rad/s: max spread of the window means
    BIAS_LIMIT = 0.035      # rad/s (2 deg/s): first calibrations above this are doubted
                            # (a BMI270's zero-rate offset is typically 0.5 deg/s)
    # Drift tracking, judged on the raw gyro (not bias-corrected), so that a
    # wrong bias is noticed as well.
    REST_SAMPLES = 50       # samples per block (~0.5 s)
    REST_STD = 0.01         # rad/s: max per-axis noise of a resting block
    STEADY = 0.004          # rad/s: how well block means of a resting device agree
    REST_TIME = 1.0         # s of steady resting blocks before the bias moves
    STILL_RATE = 0.015      # rad/s: below DEADZONE, so only invisible drift is followed slowly
    TRACK_TAU = 5.0         # s: time constant of that slow following
    # An offset the pointer would show (a bad calibration) is replaced only
    # after a rest long and quiet enough that a hand is unlikely to fake it;
    # otherwise a slow steady turn would be eaten and then run back when it
    # stops.
    REPAIR_BLOCKS = 9       # resting blocks in a row (~4.5 s)
    ACCEL_QUIET = 0.05      # m/s^2: max per-axis accelerometer noise (a table, not a hand)

    def __init__(self, imu, style="air", sensitivity=5, invert_x=False, invert_y=False):
        self.imu = imu
        self.style = style
        self.sensitivity = sensitivity
        self.invert_x = invert_x
        self.invert_y = invert_y
        self.gravity = None
        self.bias = [0.0, 0.0, 0.0]
        self.calibrated = False     # bias measured at least once
        self.accel_tick = 0
        self.pitch_fallback = False
        self.reset()

    def reset(self):
        """Recalibrate: gyro bias for air, neutral tilt for tilt."""
        self.settle = self.SETTLE
        self.calibrating = True
        self.cal_window = _Window()
        self.cal_start = None       # gravity when the current window started
        self.cal_means = []         # (mean, start gravity) of the last still windows
        self.neutral = None
        self.frame = None
        self.rest = [0.0, 0.0]
        self._restart_tracking()

    def _restart_tracking(self):
        self.still_window = _Window()
        self.accel_window = _Window()
        self.resting = None         # current _Rest run, if any

    def _gravity_update(self, force=False, sink=None):
        self.accel_tick += 1
        if self.gravity is None or force or self.accel_tick % 4 == 0:
            raw = self.imu.accel()
            if sink is not None:
                sink.add(raw, 0.0)
            a = _norm(raw)
            if self.gravity is None:
                self.gravity = a
            else:
                k = 0.25
                self.gravity = _norm(tuple(g * (1 - k) + n * k for g, n in zip(self.gravity, a)))
        return self.gravity

    def _emit(self, vx, vy):
        if self.invert_x:
            vx = -vx
        if self.invert_y:
            vy = -vy
        self.rest[0] += vx
        self.rest[1] += vy
        dx, dy = int(self.rest[0]), int(self.rest[1])
        self.rest[0] -= dx
        self.rest[1] -= dy
        return dx, dy

    def update(self, dt):
        if self.style == "tilt":
            return self._tilt(dt)
        return self._air(dt)

    # ------------------------------------------------------------ air
    def _air(self, dt):
        g = self._gravity_update(sink=self.accel_window)
        if self.settle > 0:
            self.settle -= dt
            return 0, 0
        w = self.imu.gyro()
        if self.calibrating:
            self._calibrate(w, dt, g)
        else:
            self._track_drift(w, dt, g)
        w = [v - b for v, b in zip(w, self.bias)]
        # yaw: rotation around gravity; pitch: around a horizontal axis that
        # is normally the device's left-right axis (see _pitch_axis).
        yaw = _dot(w, g)
        pitch = _dot(w, self._pitch_axis(g))
        gain = 1000.0 * (0.3 + 0.2 * self.sensitivity)   # pixels per radian (1300 at 5)
        return self._emit(self._curve(-yaw) * gain * dt, self._curve(-pitch) * gain * dt)

    def _calibrate(self, w, dt, g):
        """Measures the gyro bias from about a second of stillness.

        A window counts only if no sample strays from its mean (a thumb jolt
        or lifting the device rejects it). CAL_WINDOWS such windows in a row
        must have nearly the same mean, so the wobble of a slow hand turn
        keeps it from being taken for the bias, and gravity must not have
        moved, which rejects any slow turn except one around gravity. Until
        then the previous bias stays in use and the pointer works normally.

        A yaw as steady as a turntable's still passes that. Calibration runs
        on every switch to mouse mode, just when the user starts aiming, so a
        doubtful result needs CAL_LONG windows of the same kind instead: one
        that differs from a known bias by more than drift could explain
        (STILL_RATE), or a first one above BIAS_LIMIT. On a table that takes
        a few seconds; a hand does not turn that evenly for that long. The
        accelerometer is not used here so that R always works, even if the
        device is noisier than ACCEL_QUIET expects.
        """
        win = self.cal_window
        if win.n == 0:
            self.cal_start = g
        win.add(w, dt)
        if win.n < self.CAL_SAMPLES:
            return
        self.cal_window = _Window()
        if win.spread() > self.CAL_SPREAD:
            self.cal_means = []
            return
        self.cal_means = (self.cal_means + [(win.mean(), self.cal_start)])[-self.CAL_LONG:]
        bias = self._steady_mean(self.CAL_WINDOWS, g)
        if bias is None:
            return                  # slide on by one window
        # Before the first calibration self.bias is zero: only "small" is known.
        limit = self.STILL_RATE if self.calibrated else self.BIAS_LIMIT
        if _length([a - b for a, b in zip(bias, self.bias)]) >= limit:
            bias = self._steady_mean(self.CAL_LONG, g)
            if bias is None:
                return
        self.bias = bias
        self.calibrated = True
        self.calibrating = False
        self._restart_tracking()

    def _steady_mean(self, count, g):
        """Mean of the last count still windows, if they agree and gravity stayed put."""
        last = self.cal_means[-count:]
        if len(last) < count:
            return None
        means = [m for m, _ in last]
        if _width(means) > self.CAL_STEADY or _apart(g, last[0][1], self.STILL_TILT):
            return None
        return [sum(c) / count for c in zip(*means)]

    def _track_drift(self, w, dt, g):
        """Follows the gyro bias while the device rests.

        Rest is a run of low-noise blocks whose means agree with the one
        before and during which gravity does not move. It is judged on the
        raw gyro, so a wrong bias is seen as well (the pointer would be
        drifting). Two cases:

        * An offset hidden by the dead zone (real drift) is followed slowly
          after REST_TIME. A turn slow enough to be in it moves nothing
          anyway, so nothing visible is eaten and nothing runs back.
        * A bigger offset would mean the calibration was fooled. It is
          replaced only when the last REPAIR_BLOCKS blocks all rested, their
          means spread by less than STEADY and the accelerometer was quiet in
          each. A hand fails the accelerometer test (it shakes far more than
          a table) and a hand's slow turn usually fails the spread test too.
          What still gets through is a turn around gravity, as even as a
          turntable's, for over 4.5 s with the device as quiet as on a table.
        """
        win = self.still_window
        win.add(w, dt)
        if win.n < self.REST_SAMPLES:
            return
        acc = self.accel_window
        self.still_window, self.accel_window = _Window(), _Window()
        if win.std() >= self.REST_STD:
            self.resting = None     # moving
            return
        mean = win.mean()
        calm = acc.n < 2 or acc.std() < self.ACCEL_QUIET
        run = self.resting
        if run is None or not _close(mean, run.last(), self.STEADY) or _apart(g, run.gravity, self.STILL_TILT):
            run = self.resting = _Rest(g)   # this block may start a rest
        else:
            run.time += win.time
        run.add(mean, calm, self.REPAIR_BLOCKS)
        if run.time < self.REST_TIME:
            return
        offset = [m - b for m, b in zip(mean, self.bias)]
        if _length(offset) < self.STILL_RATE:
            k = min(1.0, win.time / self.TRACK_TAU)
            self.bias = [b + o * k for b, o in zip(self.bias, offset)]
            return
        means = [m for m, _ in run.recent]
        if len(means) == self.REPAIR_BLOCKS and all(c for _, c in run.recent) and _width(means) < self.STEADY:
            self.bias = [sum(c) / len(means) for c in zip(*means)]

    def _pitch_axis(self, g):
        """Horizontal axis whose rotation moves the pointer up and down.

        Normally the device's left-right axis (Y) without its vertical part.
        When Y points nearly straight up or down (device on a short edge) that
        leftover is tiny and its direction is just noise, so use cross(g, X),
        the horizontal axis across the front-back axis, instead. The two limits
        (Y within ~30 degrees of vertical to switch, ~37 to switch back) stop
        it from flickering between them.

        The two agree while the device is rolled less than 90 degrees from
        flat, so flat -> portrait is smooth. Past 90 (on the way to screen
        down) they point opposite ways, so up/down flips where the Y-based
        axis takes over again: at about 127 degrees of roll going towards
        screen down, 120 coming back. No horizontal axis can follow gravity
        smoothly through every pose, so some flip is unavoidable; this puts it
        away from the flat, upright and portrait poses.
        """
        side = _reject(self.SIDE_AXIS, g)
        self.pitch_fallback = _length(side) < (0.6 if self.pitch_fallback else 0.5)
        if self.pitch_fallback:
            side = _cross(g, self.FRONT_AXIS)
        n = _length(side)
        return (side[0] / n, side[1] / n, side[2] / n) if n > 1e-6 else (0.0, 0.0, 0.0)

    def _curve(self, rate):
        """Dead zone plus mild acceleration (slow = precise, fast = far)."""
        a = abs(rate)
        if a < self.DEADZONE:
            return 0.0
        a -= self.DEADZONE
        out = a * (1.0 + 0.8 * a)
        return out if rate > 0 else -out

    # ------------------------------------------------------------ tilt
    def _tilt_frame(self, n):
        """Side and front axes perpendicular to the neutral gravity n.

        Tilt is then asin of gravity along them: no branch cut, and the same
        sensitivity whether the device starts flat, upright or screen down.
        In the flat pose they are Y and X, as before.

        The frame is fixed when tilt starts. Starting with Y within 30 degrees
        of vertical uses the X-based frame, which matches the Y-based one on
        the flat side but is opposite on the screen-down side. So a start
        rolled 121 degrees from flat (Y 31 degrees past vertical, towards
        screen down) gets both directions reversed compared with a start at
        120. Some such break is unavoidable; this keeps it away from flat,
        upright, portrait and screen down.
        """
        side = _reject(self.SIDE_AXIS, n)
        if _length(side) > 0.5:
            side = _norm(side)
            front = _cross(side, n)
        else:
            # Y (nearly) vertical in the neutral pose: start from X instead.
            front = _norm(_reject(self.FRONT_AXIS, n))
            side = _cross(n, front)
        return side, front

    def _tilt(self, dt):
        g = self._gravity_update(force=True)
        if self.settle > 0:
            self.settle -= dt
            return 0, 0
        if self.neutral is None:
            self.neutral = g
            self.frame = self._tilt_frame(g)
            return 0, 0
        # Side tilt -> horizontal, nose up/down -> vertical.
        side = _asin(_dot(g, self.frame[0]))
        nose = _asin(_dot(g, self.frame[1]))

        def axis(angle):
            a = abs(angle)
            if a < self.TILT_DEADZONE:
                return 0.0
            a -= self.TILT_DEADZONE
            v = a * (1.0 + 3.0 * a)
            return v if angle > 0 else -v

        speed = 450.0 * (0.4 + 0.2 * self.sensitivity)    # pixels per second per radian
        return self._emit(-axis(side) * speed * dt, axis(nose) * speed * dt)
