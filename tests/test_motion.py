import math
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from airkeys.motion import Pointer  # noqa: E402

DT = 0.01
X, Y, Z = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)


def unit(v):
    n = math.sqrt(sum(c * c for c in v))
    return tuple(c / n for c in v)


def rotate(v, axis, angle):
    """Rodrigues: v turned by angle (rad) around axis."""
    k = unit(axis)
    c, s = math.cos(angle), math.sin(angle)
    kv = sum(a * b for a, b in zip(k, v))
    kxv = (k[1] * v[2] - k[2] * v[1], k[2] * v[0] - k[0] * v[2], k[0] * v[1] - k[1] * v[0])
    return tuple(v[i] * c + kxv[i] * s + k[i] * kv * (1 - c) for i in range(3))


def tilted(n, axis, angle):
    """Gravity seen by the device after it turns by angle around its own axis."""
    return rotate(n, axis, -angle)


class FakeImu:
    """Device with a true angular rate; gravity turns with it in device axes."""

    def __init__(self, gravity=Z, bias=(0.0, 0.0, 0.0), noise=0.0015, accel_noise=0.0):
        self.gravity = unit(gravity)   # "up" in device coordinates (accel / g)
        self.rate = (0.0, 0.0, 0.0)    # true angular velocity, rad/s
        self.bias = bias
        self.noise = noise
        self.accel_noise = accel_noise  # m/s^2
        self.rng = random.Random(7)

    def gyro(self):
        return tuple(r + b + self.rng.gauss(0.0, self.noise) for r, b in zip(self.rate, self.bias))

    def accel(self):
        if not self.accel_noise:
            return tuple(9.81 * c for c in self.gravity)
        return tuple(9.81 * c + self.rng.gauss(0.0, self.accel_noise) for c in self.gravity)

    def advance(self, dt):
        w = math.sqrt(sum(c * c for c in self.rate))
        if w > 0:
            self.gravity = unit(rotate(self.gravity, self.rate, -w * dt))


def run(p, imu, seconds, rate=None):
    """Ticks the pointer; rate(t) optionally sets the true rate each tick."""
    dx = dy = 0
    for i in range(int(round(seconds / DT))):
        if rate is not None:
            imu.rate = rate(i * DT)
        x, y = p.update(DT)
        dx += x
        dy += y
        imu.advance(DT)
    return dx, dy


def settled(seconds=1.5, **kw):
    imu = FakeImu(**kw)
    p = Pointer(imu)
    run(p, imu, seconds)
    return p, imu


def hand_aim(rate, tremor=0.0, wobble=0.0, hz=1.0, seed=5):
    """A slow yaw to the right like a hand's: rate +-wobble at hz, plus tremor."""
    rng = random.Random(seed)
    return lambda t: (0.0, 0.0, -(rate * (1 + wobble * math.sin(2 * math.pi * hz * t)) + rng.gauss(0.0, tremor)))


def deadzone_px(rate, seconds):
    """Pointer travel the dead zone and curve give for a steady rate (sensitivity 5)."""
    a = max(0.0, rate - Pointer.DEADZONE)
    return a * (1 + 0.8 * a) * 1300 * seconds


class AirCalibrationTest(unittest.TestCase):
    def test_rest_does_not_drift(self):
        p, imu = settled(bias=(0.004, -0.007, 0.009))     # a typical BMI270 offset
        self.assertFalse(p.calibrating)
        for got, want in zip(p.bias, imu.bias):
            self.assertAlmostEqual(got, want, delta=0.002)
        self.assertEqual(run(p, imu, 20.0), (0, 0))

    def test_large_first_bias_needs_a_longer_rest(self):
        # Above BIAS_LIMIT a first result could be a steady aim: it is taken
        # only after a few seconds of the same reading.
        p, imu = settled(bias=(0.004, -0.03, 0.05))
        self.assertTrue(p.calibrating)
        run(p, imu, 4.0)
        self.assertFalse(p.calibrating)
        for got, want in zip(p.bias, imu.bias):
            self.assertAlmostEqual(got, want, delta=0.002)
        self.assertEqual(run(p, imu, 20.0), (0, 0))

    def test_frozen_while_settling(self):
        p, imu = settled()
        imu.rate = (0.0, 0.0, -1.0)
        p.reset()
        self.assertEqual(run(p, imu, 0.25), (0, 0))
        dx, _ = run(p, imu, 0.2)
        self.assertGreater(dx, 0)       # live again, with the old bias

    def test_jolt_during_calibration_is_rejected(self):
        # The case from the review: a 0.3 rad/s thumb jolt of 100 ms inside
        # the calibration window used to leave a 0.12 rad/s bias error.
        # Jolt while the keys are released, or right after the settle delay.
        for start in (0.1, 0.35):
            with self.subTest(start=start):
                p, imu = settled(bias=(0.0, 0.0, 0.02))
                p.reset()
                run(p, imu, 2.0, rate=lambda t: (0.0, 0.0, 0.3 if start <= t < start + 0.1 else 0.0))
                self.assertFalse(p.calibrating)
                self.assertAlmostEqual(p.bias[2], 0.02, delta=0.002)
                self.assertEqual(run(p, imu, 10.0), (0, 0))

    def test_moving_hand_keeps_previous_bias(self):
        p, imu = settled(bias=(0.01, 0.0, -0.02))
        old = list(p.bias)
        rng = random.Random(3)
        p.reset()
        run(p, imu, 3.0, rate=lambda t: tuple(rng.gauss(0.0, 0.08) for _ in range(3)))
        self.assertTrue(p.calibrating)
        self.assertEqual(p.bias, old)
        imu.rate = (0.0, 0.0, 0.0)
        run(p, imu, 1.5)
        self.assertFalse(p.calibrating)
        self.assertEqual(run(p, imu, 10.0), (0, 0))

    def test_smooth_turn_is_not_taken_for_bias(self):
        # Windows of a slow, smooth turn whose speed changes do not agree.
        p, imu = settled()
        old = list(p.bias)
        p.reset()
        run(p, imu, 1.5, rate=lambda t: (0.0, 0.0, 0.05 + 0.05 * t))
        self.assertTrue(p.calibrating)
        self.assertEqual(p.bias, old)

    def test_wobbly_slow_aim_is_not_taken_for_bias(self):
        # First calibration, small enough to be believable: only the wobble
        # of the hand's speed gives it away.
        imu = FakeImu()
        p = Pointer(imu)
        run(p, imu, 3.0, rate=hand_aim(0.03, tremor=0.003, wobble=0.2))
        self.assertTrue(p.calibrating)
        self.assertEqual(p.bias, [0.0, 0.0, 0.0])

    def test_slow_pitch_is_not_taken_for_bias(self):
        # Perfectly steady, but gravity moves: not a resting device.
        imu = FakeImu()
        p = Pointer(imu)
        run(p, imu, 2.0, rate=lambda t: (0.0, 0.025, 0.0))
        self.assertTrue(p.calibrating)
        self.assertEqual(p.bias, [0.0, 0.0, 0.0])

    def test_slow_aim_after_reset_keeps_known_bias(self):
        # Review scenario: press R (or switch to mouse mode), then aim slowly.
        # It used to be taken as the bias within 0.8 s, and the pointer ran
        # back 54 px once the hand stopped. Even a perfectly steady aim (a
        # turntable) must not replace a known bias.
        for name, aim in (("hand", hand_aim(0.05, tremor=0.005, wobble=0.1)),
                          ("turntable", hand_aim(0.05))):
            with self.subTest(name):
                p, imu = settled(bias=(0.003, -0.004, 0.006))
                old = list(p.bias)
                p.reset()
                dx, _ = run(p, imu, 3.0, rate=aim)
                self.assertTrue(p.calibrating)
                self.assertEqual(p.bias, old)
                self.assertAlmostEqual(dx, deadzone_px(0.05, 2.7), delta=12)   # live after the settle
                imu.rate = (0.0, 0.0, 0.0)
                self.assertEqual(run(p, imu, 3.0), (0, 0))      # no run-back
                self.assertFalse(p.calibrating)

    def test_wrong_bias_is_corrected_at_rest(self):
        p, imu = settled(bias=(0.0, 0.0, 0.01))
        p.bias[2] += 0.12           # as if a calibration had been fooled
        run(p, imu, 6.0)
        self.assertAlmostEqual(p.bias[2], 0.01, delta=0.002)
        self.assertEqual(run(p, imu, 10.0), (0, 0))

    def test_repair_after_a_bump_at_the_start_of_a_rest(self):
        # The checks cover the last few seconds, not the whole rest: a bump
        # as the device is put down must not block the repair for good.
        p, imu = settled(bias=(0.0, 0.0, 0.01))
        p.bias[2] += 0.06
        imu.accel_noise = 0.06      # above ACCEL_QUIET, gyro still quiet
        run(p, imu, 1.0)
        imu.accel_noise = 0.0
        run(p, imu, 6.0)
        self.assertAlmostEqual(p.bias[2], 0.01, delta=0.002)

    def test_wrong_bias_is_kept_while_hand_held(self):
        # A hand never rests as quietly as a table: no repair from it, so a
        # steady turn cannot be mistaken for one either.
        p, imu = settled(bias=(0.0, 0.0, 0.01), accel_noise=0.1)
        p.bias[2] += 0.06
        run(p, imu, 10.0)
        self.assertAlmostEqual(p.bias[2], 0.07, delta=0.002)

    def test_r_on_a_table_fixes_a_wrong_bias(self):
        # Recalibration does not need the accelerometer, only a long rest.
        p, imu = settled(bias=(0.0, 0.0, 0.01), accel_noise=0.1)
        p.bias[2] += 0.06
        p.reset()
        run(p, imu, 6.0)
        self.assertFalse(p.calibrating)
        self.assertAlmostEqual(p.bias[2], 0.01, delta=0.002)
        self.assertEqual(run(p, imu, 10.0), (0, 0))

    def test_slow_bias_change_is_followed(self):
        p, imu = settled()
        total = run(p, imu, 30.0, rate=lambda t: (0.0, 0.0, 0.0004 * t))   # warming up
        self.assertEqual(total, (0, 0))
        self.assertAlmostEqual(p.bias[2], 0.012, delta=0.004)


class AirMotionTest(unittest.TestCase):
    def test_turn_right_moves_right(self):
        p, imu = settled(seconds=6.0, bias=(0.01, 0.02, -0.03))
        dx, dy = run(p, imu, 0.5, rate=lambda t: (0.0, 0.0, -0.5))
        # Same gain and curve as before: 1300 px/rad at sensitivity 5.
        a = 0.5 - Pointer.DEADZONE
        self.assertAlmostEqual(dx, a * (1 + 0.8 * a) * 1300 * 0.5, delta=10)
        self.assertLessEqual(abs(dy), 2)

    def test_turn_left_moves_left(self):
        p, imu = settled()
        dx, dy = run(p, imu, 0.5, rate=lambda t: (0.0, 0.0, 0.5))
        self.assertLess(dx, -300)
        self.assertLessEqual(abs(dy), 2)

    def test_turn_right_when_tilted(self):
        up = unit((-0.4, 0.3, 0.86))
        p, imu = settled(gravity=up)
        dx, dy = run(p, imu, 0.5, rate=lambda t: tuple(-0.5 * c for c in up))
        self.assertGreater(dx, 300)
        self.assertLessEqual(abs(dy), 2)

    def test_nose_up_moves_up(self):
        p, imu = settled()
        dx, dy = run(p, imu, 0.3, rate=lambda t: (0.0, 0.5, 0.0))
        self.assertLess(dy, -150)
        self.assertLessEqual(abs(dx), 2)

    def test_slow_deliberate_turn_moves(self):
        # After a rest, a slow turn peaking at 0.045 rad/s over 3 s: the dead
        # zone math gives about 45 px. The old tracker ate it (about 1 px).
        p, imu = settled()
        run(p, imu, 2.0)
        dx, _ = run(p, imu, 3.0, rate=lambda t: (0.0, 0.0, -0.045 * math.sin(math.pi * t / 3.0)))
        self.assertGreater(dx, 35)
        self.assertAlmostEqual(p.bias[2], 0.0, delta=0.003)

    def test_steady_slow_turn_moves_and_does_not_run_back(self):
        # Review scenario (#28): after a rest, a steady slow yaw. The tracker
        # used to absorb it after 1.5 s and then run it back once it stopped.
        cases = [
            ("0.03 rad/s, 3 s", 0.03, 3.0, {}),
            ("0.03 rad/s, tremor, +-10% at 1 Hz", 0.03, 3.0, dict(tremor=0.005, wobble=0.1)),
            ("0.05 rad/s, tremor, +-5% at 0.5 Hz, 4 s", 0.05, 4.0, dict(tremor=0.006, wobble=0.05, hz=0.5)),
            ("0.2 rad/s, tremor, +-1% at 0.5 Hz", 0.2, 3.0, dict(tremor=0.006, wobble=0.01, hz=0.5)),
            ("0.2 rad/s, perfectly steady", 0.2, 3.0, {}),
        ]
        for name, rate, seconds, hand in cases:
            with self.subTest(name):
                p, imu = settled()
                run(p, imu, 2.0)
                dx, _ = run(p, imu, seconds, rate=hand_aim(rate, **hand))
                want = deadzone_px(rate, seconds)
                self.assertAlmostEqual(dx, want, delta=max(3.0, want * 0.03))
                imu.rate = (0.0, 0.0, 0.0)
                self.assertEqual(run(p, imu, 6.0), (0, 0))
                self.assertAlmostEqual(p.bias[2], 0.0, delta=0.002)

    def test_long_hand_held_turn_is_never_absorbed(self):
        # Even 8 s of a perfectly even turn (only the accelerometer can tell
        # it from a bias), as long as the accelerometer shows a hand.
        p, imu = settled(accel_noise=0.1)
        run(p, imu, 2.0)
        dx, _ = run(p, imu, 8.0, rate=hand_aim(0.05, tremor=0.003))
        self.assertAlmostEqual(dx, deadzone_px(0.05, 8.0), delta=10)
        imu.rate = (0.0, 0.0, 0.0)
        self.assertEqual(run(p, imu, 6.0), (0, 0))

    def test_portrait_vertical_motion_is_stable(self):
        # Device on a short edge (Y vertical): the same turn must give the
        # same vertical motion whichever way it leans slightly.
        results = []
        for lean in ((0.0, 1.0, 0.03), (0.0, 1.0, -0.03), (0.03, 1.0, 0.0), (-0.03, 1.0, 0.0)):
            p, imu = settled(gravity=lean)
            results.append(run(p, imu, 0.2, rate=lambda t: (0.0, 0.0, 0.5)))
        for dx, dy in results:
            self.assertEqual(dx, 0)
            self.assertAlmostEqual(dy, results[0][1], delta=3)
            self.assertGreater(abs(dy), 150)

    def test_pitch_axis_when_rolled_towards_screen_down(self):
        # Smooth from flat through portrait and on to 120 degrees of roll;
        # the one (unavoidable) flip is where the docstring says, ~127.
        p = Pointer(FakeImu())
        last = p._pitch_axis(Z)
        self.assertAlmostEqual(last[1], 1.0)
        flips = []
        for deg in range(1, 181):
            r = math.radians(deg)
            axis = p._pitch_axis((0.0, math.sin(r), math.cos(r)))
            if sum(a * b for a, b in zip(axis, last)) < 0.99:
                flips.append(deg)
            last = axis
        self.assertEqual(len(flips), 1)
        self.assertTrue(125 <= flips[0] <= 130, flips)
        self.assertAlmostEqual(last[1], 1.0)        # Y again when screen down


class TiltTest(unittest.TestCase):
    def rate(self, neutral, axis, angle):
        """Pointer speed (px/s) after tilting by angle from the neutral pose."""
        imu = FakeImu(gravity=neutral)
        p = Pointer(imu, style="tilt")
        self.assertEqual(run(p, imu, 0.5), (0, 0))
        imu.gravity = unit(tilted(imu.gravity, axis, angle))
        run(p, imu, 0.5)
        return run(p, imu, 1.0)

    def test_flat_signs(self):
        dx, dy = self.rate(Z, X, -0.2)          # +Y (right) edge dips
        self.assertGreater(dx, 50)
        self.assertEqual(dy, 0)
        dx, dy = self.rate(Z, Y, 0.2)           # nose up
        self.assertLess(dy, -50)
        self.assertEqual(dx, 0)

    def test_same_sensitivity_and_sign_in_every_pose(self):
        flat, _ = self.rate(Z, X, -0.2)
        # Pose, and the device axis that dips the +Y (right) edge in it.
        poses = [
            ("upright, reclined", unit((1.0, 0.0, 0.05)), Z),
            ("upright, leaning forward", unit((1.0, 0.0, -0.05)), Z),
            ("upright, other way up", unit((-1.0, 0.0, 0.05)), Z, -1),
            ("screen down", (0.0, 0.0, -1.0), X),
        ]
        for pose in poses:
            name, n, axis = pose[:3]
            sign = pose[3] if len(pose) > 3 else 1
            with self.subTest(name):
                dx, dy = self.rate(n, axis, 0.2 * sign)
                self.assertAlmostEqual(dx, flat, delta=flat * 0.1)
                self.assertLessEqual(abs(dy), 5)

    def test_small_tilt_near_vertical_or_screen_down_stays_small(self):
        # These used to give thousands of px/s (and flip direction).
        for n, axis, angle in ((unit((1.0, 0.0, 0.05)), Z, math.radians(5)),
                               (unit((1.0, 0.0, -0.05)), Z, math.radians(1)),
                               ((0.0, 0.0, -1.0), X, math.radians(2)),
                               (unit((0.0, 1.0, 0.02)), Z, math.radians(3))):
            dx, dy = self.rate(n, axis, angle)
            self.assertLess(abs(dx) + abs(dy), 30)

    def test_screen_down_nose_up_moves_up(self):
        dx, dy = self.rate((0.0, 0.0, -1.0), Y, 0.2)
        self.assertLess(dy, -50)
        self.assertLessEqual(abs(dx), 5)

    def test_portrait_neutral_is_bounded(self):
        for axis in (X, Z):
            dx, dy = self.rate(Y, axis, 0.3)
            self.assertGreater(abs(dx) + abs(dy), 50)
            self.assertLess(abs(dx) + abs(dy), 400)

    def test_frame_continuous_from_flat_to_120_degrees_of_roll(self):
        # The frame break (see _tilt_frame) is only past 120 degrees.
        p = Pointer(FakeImu(), style="tilt")
        last = p._tilt_frame(Z)
        self.assertEqual(last, (Y, X))
        for deg in range(1, 121):
            r = math.radians(deg)
            frame = p._tilt_frame((0.0, math.sin(r), math.cos(r)))
            for new, old in zip(frame, last):
                self.assertGreater(sum(a * b for a, b in zip(new, old)), 0.99)
            last = frame

    def test_large_tilt_is_bounded(self):
        a = math.pi / 2 - Pointer.TILT_DEADZONE
        top = a * (1 + 3 * a) * 450 * (0.4 + 0.2 * 5)
        for n in (Z, (0.0, 0.0, -1.0), unit((1.0, 0.0, 0.05))):
            dx, dy = self.rate(n, Y, 1.5)
            self.assertLessEqual(abs(dx) + abs(dy), top + 2)


if __name__ == "__main__":
    unittest.main()
