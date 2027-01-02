"""Host pressure is an observation, never a budget, ownership receipt or exit proof."""

from __future__ import annotations

import ctypes
import math
import os
import sys
import time
import uuid
from dataclasses import dataclass
from fractions import Fraction


def generation(value: str) -> str:
    """Require a full provisioned host ID or OS boot UUID, never a hostname or a PID."""
    if not isinstance(value, str) or not value or len(value) != 36:
        raise ValueError("invalid host or boot UUID")
    parsed = uuid.UUID(value)
    if not parsed.int or str(parsed) != value.lower():
        raise ValueError("invalid host or boot UUID")
    return str(parsed)


def finite(value: object) -> bool:
    if not isinstance(value, (int, float)) or type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


@dataclass(frozen=True)
class Pressure:
    boot: str | None
    load1: float | None
    cpus: int | None
    started: float | None
    sampled: float | None
    error: str | None = None

    def diagnostic(self, boot: str | None, reason: str, *, now: float | None = None) -> Pressure:
        """Select only valid observation fields tied to this boot, never adapter text."""
        try:
            if self.boot is None or boot is None or generation(self.boot) != generation(boot):
                raise ValueError("unbound pressure")
        except ValueError:
            return Pressure(None, None, None, None, None, reason)
        def observed(value: float | None) -> float | None:
            return value if value is not None and finite(value) and value >= 0 else None

        load = observed(self.load1)
        cpus = self.cpus if type(self.cpus) is int and 0 < self.cpus <= 2**31 - 1 else None
        started, sampled = observed(self.started), observed(self.sampled)
        if started is not None and sampled is not None and started > sampled:
            started = sampled = None
        if now is not None and finite(now):
            if started is not None and started > now:
                started = None
            if sampled is not None and sampled > now:
                sampled = None
        return Pressure(boot, load, cpus, started, sampled, reason)

    def normalized(self, boot: str, now: float, max_age: float) -> float:
        # Age includes collection. A slow read cannot make itself fresh by timestamping
        # only its last syscall. All three timestamps use this boot's monotonic clock.
        if (self.error or self.boot is None or self.load1 is None or self.cpus is None
                or self.started is None or self.sampled is None):
            raise ValueError("incomplete pressure observation")
        if generation(self.boot) != generation(boot):
            raise ValueError("cross-boot pressure")
        if (type(self.cpus) is not int or not 0 < self.cpus <= 2**31 - 1
                or not all(map(finite, (self.load1, self.started, self.sampled, now, max_age)))
                or self.load1 < 0 or max_age <= 0
                or not 0 <= self.started <= self.sampled <= now
                # Float subtraction can round a stale age down to the limit.
                or Fraction(now) - Fraction(self.started) > Fraction(max_age)):
            raise ValueError("invalid, stale, future or slow pressure observation")
        return self.load1 / self.cpus


def _sysctl(name: bytes, size: int) -> bytes:
    """Read a fixed-size kernel value without consulting PATH or spawning a helper."""
    if sys.platform != "darwin":
        raise ValueError("no pressure adapter for this platform")
    sysctl = ctypes.CDLL(None, use_errno=True).sysctlbyname
    sysctl.argtypes = (ctypes.c_char_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t),
                       ctypes.c_void_p, ctypes.c_size_t)
    sysctl.restype = ctypes.c_int
    buf = ctypes.create_string_buffer(size)
    length = ctypes.c_size_t(size)
    if sysctl(name, buf, ctypes.byref(length), None, 0):
        raise OSError(ctypes.get_errno(), f"cannot observe {name.decode()}")
    if length.value != size:
        raise ValueError(f"invalid {name.decode()} size")
    return buf.raw


def darwin_boot() -> str:
    raw = _sysctl(b"kern.bootsessionuuid", 37)
    if raw[-1] != 0:
        raise ValueError("invalid boot observation")
    return generation(raw[:-1].decode("ascii"))


def darwin_pressure() -> Pressure:
    """Keep partial observations diagnostic only, including on a sandboxed Mac."""
    started = time.monotonic()
    if sys.platform != "darwin":
        raise ValueError("no pressure adapter for this platform")
    boot = cpus = load = None
    unavailable = False
    try:
        boot = darwin_boot()
    except (OSError, ValueError):
        unavailable = True
    try:
        cpus = int.from_bytes(_sysctl(b"hw.logicalcpu", 4), sys.byteorder, signed=True)
    except (OSError, ValueError):
        unavailable = True
    try:
        load = os.getloadavg()[0]
        if not finite(load) or load < 0:
            load = None
            raise ValueError("invalid one-minute load")
    except (OSError, ValueError, IndexError):
        unavailable = True
    if boot is not None:
        try:
            if darwin_boot() != boot:
                raise ValueError("boot changed during sampling")
        except (OSError, ValueError):
            boot = None
            unavailable = True
    sample = Pressure(boot, load, cpus, started, time.monotonic())
    if not unavailable and boot is not None:
        try:
            # Collection bound, independent of the owner's tighter freshness policy.
            sample.normalized(boot, time.monotonic(), 1.0)
        except ValueError:
            unavailable = True
    return sample.diagnostic(boot, "pressure observation unavailable") if unavailable else sample
