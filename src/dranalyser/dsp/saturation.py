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


@dataclass
class Saturation:
    """detected is None when there was too little fault data to judge."""

    detected: Optional[bool]
    channels: List[str] = field(default_factory=list)
    severity: float = 0.0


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


def detect_saturation(
    currents: Dict[str, np.ndarray], fs: float, freq: float,
    lo: int, hi: int, prefault_end: int = 0,
) -> Saturation:
    """Judge samples [lo, hi). [0, prefault_end) supplies the noise baseline."""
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
                      float(np.median(base)) if base.size else 0.0, _quantum(finite))
    if not fits:
        return Saturation(detected=None)
    peak = max(f[1] for f in fits.values())
    if peak <= 0.0:
        return Saturation(detected=None)
    hits, severity = [], 0.0
    for name, (rms, _, base, quantum) in fits.items():
        limit = max(RESIDUAL_LIMIT * peak, min(3.0 * base, BASELINE_CAP * peak), 0.5 * quantum)
        if rms > limit:
            hits.append(name)
            severity = max(severity, rms / limit)
    return Saturation(detected=bool(hits), channels=hits, severity=severity)
