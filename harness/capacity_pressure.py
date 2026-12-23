"""Host pressure is an observation, never a budget, ownership receipt or exit proof."""

from __future__ import annotations

import ctypes
import math
import os
import sys
import time
import uuid
from dataclasses import dataclass, replace


def generation(value: str) -> str:
    """Require a full provisioned host ID or OS boot UUID, never a hostname or a PID."""
    if not isinstance(value, str) or not value or len(value) != 36:
        raise ValueError("invalid host or boot UUID")
    parsed = uuid.UUID(value)
    if not parsed.int or str(parsed) != value.lower():
        raise ValueError("invalid host or boot UUID")
    return str(parsed)


def finite(value: float) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


@dataclass(frozen=True)
class Pressure:
    boot: str | None
    load1: float | None
    cpus: int | None
    started: float
    sampled: float
    error: str | None = None

    def normalized(self, boot: str, now: float, max_age: float) -> float:
        # Age includes collection. A slow read cannot make itself fresh by timestamping
        # only its last syscall. All three timestamps use this boot's monotonic clock.
        if self.error or self.boot is None or self.load1 is None or self.cpus is None:
            raise ValueError(self.error or "incomplete pressure observation")
        if generation(self.boot) != generation(boot):
            raise ValueError("cross-boot pressure")
        if (type(self.cpus) is not int or self.cpus <= 0
                or not all(map(finite, (self.load1, self.started, self.sampled, now, max_age)))
                or self.load1 < 0 or max_age <= 0
                or not 0 <= self.started <= self.sampled <= now
                or now - self.started > max_age):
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
    errors = []
    try:
        boot = darwin_boot()
    except (OSError, ValueError) as error:
        errors.append(str(error))
    try:
        cpus = int.from_bytes(_sysctl(b"hw.logicalcpu", 4), sys.byteorder, signed=True)
    except (OSError, ValueError) as error:
        errors.append(str(error))
    try:
        load = os.getloadavg()[0]
        if not finite(load) or load < 0:
            load = None
            raise ValueError("invalid one-minute load")
        if boot is not None and darwin_boot() != boot:
            raise ValueError("boot changed during sampling")
    except (OSError, ValueError, IndexError) as error:
        errors.append(str(error))
    sample = Pressure(boot, load, cpus, started, time.monotonic())
    if not errors and boot is not None:
        try:
            # Collection bound, independent of the owner's tighter freshness policy.
            sample.normalized(boot, time.monotonic(), 1.0)
        except ValueError as error:
            errors.append(str(error))
    return replace(sample, error=", ".join(errors) or None)
