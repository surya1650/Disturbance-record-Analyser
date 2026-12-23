"""How far E5 would move if the declared inputs were wrong.

The published interval covers measurement error seen inside the window. It
says nothing about a wrong line constant or instrument-transformer error,
which are constant across the window and leave no trace in the residual. Here
each input is moved by its tolerance, E5 is solved again, and the shifts are
combined as a root sum of squares.

The instrument tolerances are class limits, not measurements: protection CT
class 5P (1 %, 60 min) and VT class 3P (3 %, 120 min) from IEC 61869. The line
impedance tolerance is an assumption and is always printed with the result.
"""
from __future__ import annotations

import cmath
import math
from typing import Dict, Optional

from .estimators import e5_roots

TOLERANCE = {"line_impedance": 0.02, "ct_ratio": 0.01, "ct_angle_deg": 1.0,
             "vt_ratio": 0.03, "vt_angle_deg": 2.0}
BASIS = ("line impedance 2 % (assumed), CT 5P 1 % / 1 deg and VT 3P 3 % / 2 deg "
         "(IEC 61869 class limits)")


def input_sensitivity(m: float, v2s: complex, i2s: complex, v2r: complex, i2r: complex,
                      z1_line: complex) -> Optional[Dict[str, float]]:
    """Per-unit shift for each tolerance group, or None if E5 stops solving."""
    def solve(vs, is_, vr, ir, z):
        roots, _, _ = e5_roots(vs, is_, vr, ir, z)
        return min(roots, key=lambda x: abs(x - m)) if roots else None

    base = solve(v2s, i2s, v2r, i2r, z1_line)
    if base is None or not all(cmath.isfinite(v) for v in (v2s, i2s, v2r, i2r, z1_line)):
        return None
    nominal = [v2s, i2s, v2r, i2r, z1_line]

    def shift(index: int, factor: complex) -> float:
        moved = []
        for f in (factor, 1.0 / factor):
            trial = list(nominal)
            trial[index] = trial[index] * f
            moved.append(solve(*trial))
        if any(v is None for v in moved):
            return math.inf
        return max(abs(v - base) for v in moved)

    def rotate(degrees: float) -> complex:
        return cmath.exp(1j * math.radians(degrees))

    t = TOLERANCE
    out = {
        "line_impedance": shift(4, 1.0 + t["line_impedance"]),
        "ct": math.hypot(*(shift(i, f) for i in (1, 3)
                           for f in (1.0 + t["ct_ratio"], rotate(t["ct_angle_deg"])))),
        "vt": math.hypot(*(shift(i, f) for i in (0, 2)
                           for f in (1.0 + t["vt_ratio"], rotate(t["vt_angle_deg"])))),
    }
    out["total"] = math.hypot(out["line_impedance"], out["ct"], out["vt"])
    return out if math.isfinite(out["total"]) else None
