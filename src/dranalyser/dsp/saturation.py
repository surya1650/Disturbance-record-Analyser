"""CT saturation, step 9 of the brief's section 6.

Each one-cycle window of a phase current is fitted with a fundamental plus a
straight line, which is what a healthy CT delivers during a fault: a sinusoid
on a decaying offset. A saturated core leaves missing half-cycle area the
model cannot absorb, so the fit residual is the evidence.

This replaces a third-difference threshold proportional to (pi/N)**3. That
bound falls below ADC and measurement noise as the sampling rate rises, so it
declared saturation on every healthy 96-sample-per-cycle record and on 54 % of
healthy synthetic records overall. A warning that is always on is no warning.

A residual shows distortion, not its cause. An evolving fault inside the span
also raises it. Mild saturation that costs a few percent of the phasor without
visibly distorting the wave is NOT seen: absence of a detection is not proof
of a healthy CT.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

# Residual RMS over fundamental peak of the largest phase current.
RESIDUAL_LIMIT = 0.01
# Pre-fault distortion raises the limit, but never beyond this: a core already
# saturated on load must not certify its own fault current.
BASELINE_CAP = 0.05
# Below this multiple of a clean pre-fault load peak the core is doing work it
# was just seen doing without distortion, so an arc is as likely a cause.
LOAD_MULTIPLE = 2.0
CLEAN_LOAD = 0.02
# One change of fault level disturbs only the windows that straddle it. It is
# ignored when it is this short AND this small a share of the span. Whether the
# two levels may be mixed in one estimate is window_quality's question.
STEP_CYCLES = 1.25
STEP_SHARE = 0.20


@dataclass
class Saturation:
    """detected is None when it could not be judged; reason says why."""

    detected: Optional[bool]
    channels: List[str] = field(default_factory=list)
    severity: float = 0.0
    reason: str = ""                # why it could not be judged

    @property
    def suspect(self) -> bool:
        """The current is distorted, whether or not the CT is to blame.

        Location gates use this, never detected: an unexplained distortion
        must not be trusted more than an explained one.
        """
        return bool(self.detected) or bool(self.channels)


def _fit(x: np.ndarray, n: int, w: float) -> Tuple[np.ndarray, np.ndarray]:
    """Residual RMS and fundamental peak for every n-sample window of x."""
    if x.size < n:
        return np.empty(0), np.empty(0)
    k = np.arange(n)
    basis = np.column_stack([np.cos(w * k), np.sin(w * k), np.ones(n), k / n])
    seg = np.lib.stride_tricks.sliding_window_view(x, n)
    coef = seg @ np.linalg.pinv(basis).T
    resid = seg - coef @ basis.T
    rms = np.sqrt(np.sum(resid * resid, axis=1) / max(n - 4, 1))
    return rms, np.hypot(coef[:, 0], coef[:, 1])


def _quantum(x: np.ndarray) -> float:
    """Recorder step size, read off the smallest gap between sample values."""
    gaps = np.diff(np.unique(x))
    gaps = gaps[gaps > 1e-9 * max(float(np.max(np.abs(x))), 1e-300)]
    return float(np.min(gaps)) if gaps.size else 0.0


def _single_step(over: np.ndarray, n: int) -> bool:
    """One short run of bad windows, with good ones on both sides of it."""
    at = np.nonzero(over)[0]
    span = at[-1] - at[0] + 1 if at.size else 0
    return bool(at.size and at[0] > 0 and at[-1] < over.size - 1
                and span <= STEP_CYCLES * n and span <= STEP_SHARE * over.size)


def detect_saturation(
    currents: Dict[str, np.ndarray], fs: float, freq: float,
    lo: int, hi: int, prefault_end: int = 0, rated: Optional[Dict[str, float]] = None,
) -> Saturation:
    """Judge samples [lo, hi). [0, prefault_end) supplies the noise baseline.

    rated is the CT primary rating per channel, where the record states it. A
    protection CT is built to carry many times that, offset included, so
    distortion below it is not evidence against the core.
    """
    n = max(int(round(fs / freq)), 6)
    w = 2.0 * math.pi * freq / fs
    fits = {}
    for name in ("IA", "IB", "IC"):
        if name not in currents:
            continue
        x = np.asarray(currents[name], dtype=float)
        rms, amp = _fit(x[lo:hi], n, w)
        if not rms.size or not np.all(np.isfinite(rms)):
            continue
        base, _ = _fit(x[:prefault_end], n, w)
        finite = x[np.isfinite(x)]
        fits[name] = (float(np.max(rms)), float(np.median(amp)),
                      float(np.median(base)) if base.size else 0.0, _quantum(finite), rms)
    if not fits:
        return Saturation(detected=None, reason="too little fault data")
    peak = max(f[1] for f in fits.values())
    if peak <= 0.0:
        return Saturation(detected=None, reason="too little fault data")
    hits, small, severity = [], [], 0.0
    for name, (rms, _, base, quantum, trace) in fits.items():
        limit = max(RESIDUAL_LIMIT * peak, min(3.0 * base, BASELINE_CAP * peak), 0.5 * quantum)
        if rms > limit:
            x = np.asarray(currents[name], dtype=float)
            load = float(np.max(np.abs(x[:prefault_end]))) if prefault_end >= n else 0.0
            proven = LOAD_MULTIPLE * load if base <= CLEAN_LOAD * load else 0.0
            proven = max(proven, math.sqrt(2.0) * (rated or {}).get(name, 0.0))
            if _single_step(trace > limit, n):
                continue
            if float(np.max(np.abs(x[lo:hi]))) < proven:
                small.append(name)
            else:
                hits.append(name)
                severity = max(severity, rms / limit)
    if hits:
        return Saturation(detected=True, channels=hits, severity=severity)
    if small:
        return Saturation(detected=None, channels=small, reason="the current is distorted but too small to "
                          "saturate a CT; an arc, a transformer or an inverter also does this")
    return Saturation(detected=False)
