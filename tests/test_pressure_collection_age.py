"""Regression for U-chiron-3937-1 and docs/HARNESS.md, lines 157–161.

Rounding either the elapsed time or the cutoff can admit a stale observation.
Collection counts from its start, and a diagnostic must never supply usable pressure.
"""

import math
import unittest
from random import Random

from harness.capacity_pressure import Pressure

BOOT = "11111111-1111-4111-8111-111111111111"
OTHER_BOOT = "22222222-2222-4222-8222-222222222222"


def stale(started: float, now: float, max_age: float) -> bool:
    """Compare in whole ticks small enough to represent every supplied value exactly."""
    ratios = [value.as_integer_ratio() for value in (started, now, max_age)]
    ticks = math.lcm(*(denominator for _, denominator in ratios))
    start, end, limit = (numerator * (ticks // denominator) for numerator, denominator in ratios)
    return end > start + limit


def near_cutoffs(rng: Random):
    # Small integer multiples of a power of two give an exactly representable cutoff.
    for _ in range(7):
        unit = 2.0 ** rng.randint(-20, 20)
        cutoff = rng.randint(1, 32) * unit
        limit = rng.randint(1, 32) * unit
        now = cutoff + limit
        sampled = rng.choice((cutoff + limit / 2, now))
        load, cpus = rng.randint(0, 128) / 8, rng.randint(1, 16)
        for started, max_age in (
            (math.nextafter(cutoff, 0.0), limit),
            (cutoff, limit),
            (math.nextafter(cutoff, math.inf), limit),
            (cutoff, math.nextafter(limit, 0.0)),
            (cutoff, math.nextafter(limit, math.inf)),
        ):
            yield load, cpus, started, sampled, now, max_age


class TestPressureCollectionAge(unittest.TestCase):
    """Each seed starts with a literal load, CPU count, start, sample, now and age limit."""

    def test_immediately_before_cutoff(self):
        self.check_sequence(1, (3.0, 4, 0.9999999999999999, 1.5, 2.0, 1.0))

    def test_exact_cutoff(self):
        self.check_sequence(2, (3.0, 4, 1.0, 1.5, 2.0, 1.0))

    def test_two_steps_before_cutoff(self):
        self.check_sequence(3, (3.0, 4, 0.9999999999999998, 1.5, 2.0, 1.0))

    def test_immediately_after_cutoff(self):
        self.check_sequence(4, (3.0, 4, 1.0000000000000002, 1.5, 2.0, 1.0))

    def test_limit_just_under_quarter_second(self):
        self.check_sequence(5, (3.0, 4, 0.75, 0.875, 1.0, 0.24999999999999997))

    def test_exact_quarter_second(self):
        self.check_sequence(6, (3.0, 4, 0.75, 0.875, 1.0, 0.25))

    def test_proportional_load(self):
        self.check_sequence(7, (6.0, 8, 1.0, 1.5, 2.0, 1.0))

    def test_zero_load(self):
        self.check_sequence(8, (0.0, 4, 1.0, 1.5, 2.0, 1.0))

    def test_later_reading(self):
        self.check_sequence(9, (3.0, 4, 2.5, 2.75, 3.0, 1.0))

    def test_binary_values_of_decimal_inputs(self):
        # The binary values of 0.15 and 0.35 add to slightly less than 0.5.
        self.check_sequence(10, (3.0, 4, 0.15, 0.375, 0.5, 0.35))

    def check_sequence(self, seed, first):
        # 50 public calls per seed: 36 age checks, 5 rejection/diagnostic pairs,
        # one invalid clock or limit, a diagnostic and its rejection, then a valid read.
        rng = Random(seed)
        for step, values in enumerate((first, *near_cutoffs(rng)), 1):
            with self.subTest(seed=seed, step=step, observation=values):
                self.check_age(*values)

        load, cpus, started, sampled, now, _ = first
        self.check_omissions(seed, rng, load, cpus)
        bad_now, bad_limit = rng.choice(
            ((math.nan, 1.0), (math.inf, 1.0), (2.0, math.nan), (2.0, math.inf))
        )
        with self.subTest(seed=seed, now=bad_now, max_age=bad_limit):
            with self.assertRaises(ValueError):
                Pressure(BOOT, load, cpus, 1.0, 1.5).normalized(BOOT, bad_now, bad_limit)

        with self.subTest(seed=seed, diagnostic=first):
            fields = (BOOT, load, cpus, started, sampled)
            report = self.check_diagnostic(Pressure(*fields), "unavailable", now, fields)
            # A generous limit isolates the error flag from the freshness check.
            with self.assertRaises(ValueError):
                report.normalized(BOOT, now, now)
        with self.subTest(seed=seed, later_start=now):
            self.check_age(load, cpus, now, now + 0.5, now + 1.0, 1.0)

    def check_age(self, load, cpus, started, sampled, now, max_age):
        reading = Pressure(BOOT, load, cpus, started, sampled)
        if stale(started, now, max_age):
            with self.assertRaises(ValueError, msg="accepted stale collection"):
                reading.normalized(BOOT, now, max_age)
        else:
            pressure = reading.normalized(BOOT, now, max_age)
            self.assertIsInstance(pressure, float)
            self.assertEqual(pressure, load / cpus)

    def check_omissions(self, seed, rng, load, cpus):
        # Partial readings retain usable fields. No data from a different boot is usable.
        observations = (
            (Pressure(BOOT, None, cpus, 1.0, 1.5), (BOOT, None, cpus, 1.0, 1.5)),
            (Pressure(BOOT, -1.0, cpus, 1.0, 1.5), (BOOT, None, cpus, 1.0, 1.5)),
            (Pressure(BOOT, load, None, 1.0, 1.5), (BOOT, load, None, 1.0, 1.5)),
            (Pressure(BOOT, load, 0, 1.0, 1.5), (BOOT, load, None, 1.0, 1.5)),
            (Pressure(BOOT, load, cpus, None, 1.5), (BOOT, load, cpus, None, 1.5)),
            (Pressure(BOOT, load, cpus, math.nan, 1.5), (BOOT, load, cpus, None, 1.5)),
            (Pressure(BOOT, load, cpus, 1.0, None), (BOOT, load, cpus, 1.0, None)),
            (Pressure(BOOT, load, cpus, 1.0, 2.5), (BOOT, load, cpus, 1.0, None)),
            (Pressure(BOOT, load, cpus, 1.5, 1.0), (BOOT, load, cpus, None, None)),
            (Pressure(None, load, cpus, 1.0, 1.5), (None, None, None, None, None)),
            (Pressure(OTHER_BOOT, load, cpus, 1.0, 1.5), (None, None, None, None, None)),
        )
        for reading, expected in rng.sample(observations, k=5):
            with self.subTest(seed=seed, invalid=reading):
                with self.assertRaises(ValueError):
                    reading.normalized(BOOT, 2.0, 1.0)
            with self.subTest(seed=seed, diagnostic=reading):
                self.check_diagnostic(reading, "invalid observation", 2.0, expected)

    def check_diagnostic(self, reading, reason, now, expected):
        report = reading.diagnostic(BOOT, reason, now=now)
        self.assertEqual(report.error, reason)
        self.assertEqual(
            (report.boot, report.load1, report.cpus, report.started, report.sampled),
            expected,
        )
        return report
