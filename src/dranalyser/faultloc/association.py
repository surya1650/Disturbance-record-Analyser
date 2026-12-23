"""Could two records be the same fault? Electrical evidence, no clocks (section 5.2).

Each record is reduced to a Signature: its settled pre-fault and fault
sequence phasors on its OWN time origin. Two records differ by one unknown
rotation. For opposite ends of a line the pre-fault voltage and load fix that
rotation through the line equation, and the fault phasors must then satisfy
the two-ended equations at one real m between 0 and 1. Nothing is fitted to
the fault data except m, so a record of a different event has several ways
to fail and a record of the same event has none.

The trigger time is carried but never decides: the skew measured between two
relays in one bay of the source corpus is 1418 seconds.

One thing it cannot see: a pair whose two end labels are BOTH swapped. The
line equation is symmetrical, so that pair fits as well as the true one and
its location is mirrored. End placement stays with the registry and operator.

Passing means "consistent with one event", never "proven to be one", and it is
no check on location accuracy: where source and line angles are alike, a wrong
current magnitude moves m instead of breaking the fit. Limits
are project policy, graded in tests/test_association.py.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np

from ..dsp.pipeline import Analysed, half_cycle_view

# All in per unit of pre-fault voltage. Two 3P voltage transformers can differ
# by 6 %; a class error unbalances V2 by about a third of that.
VOLTAGE_LIMIT = 0.08
LOAD_LIMIT = 0.015
FAULT_LIMIT = 0.035
SAME_BUS_LIMIT = 0.05
SAME_BUS_LOAD = 0.10            # fraction of load current, as workbench XR-02
# Line charging appears as I_S + I_R even on a healthy line: b1 * x1 * L^2
# with 2.7 uS/km and 0.4 ohm/km, typical of overhead lines at any voltage.
CHARGING_PER_KM2 = 1.1e-6
MIN_FAULT_DROP = 0.10           # below this the fault says nothing about the pair
SLG = ("AG", "BG", "CG")


@dataclass(frozen=True)
class Signature:
    fault_type: str
    v1_pre: complex
    i1_pre: complex
    v1: complex
    i1: complex
    v2: complex
    i2: complex
    saturated: Optional[bool] = None


@dataclass
class Association:
    verdict: str                                # consistent | inconsistent | undetermined
    relation: str                               # opposite ends | same terminal
    reasons: List[str] = field(default_factory=list)
    tests: Dict[str, float] = field(default_factory=dict)


def signature(an: Analysed) -> Optional[Signature]:
    """Reduce one analysed record, or None when it has no usable fault window."""
    if an.inception is None:
        return None
    idx = an.indices()
    if len(idx) < 2:
        an = half_cycle_view(an)
        idx = an.indices()
    if len(idx) < 2:
        return None

    def med(name: str) -> complex:
        x = np.asarray(an.ps.phasors[name])[idx]
        return complex(float(np.median(x.real)), float(np.median(x.imag)))

    if any(k not in an.ps.phasors for k in ("V1", "I1", "V2", "I2")):
        return None
    out = Signature(an.fault_type, complex(an.ref.get("V1", 0j)), complex(an.ref.get("I1", 0j)),
                    med("V1"), med("I1"), med("V2"), med("I2"), an.saturation.suspect or an.saturation.detected)
    values = (out.v1_pre, out.i1_pre, out.v1, out.i1, out.v2, out.i2)
    if not all(math.isfinite(abs(x)) for x in values) or abs(out.v1_pre) <= 0:
        return None
    return out


def _conflicting_types(a: Signature, b: Signature) -> bool:
    # Any other difference is what weak infeed looks like, see _fault_consensus.
    return a.fault_type in SLG and b.fault_type in SLG and a.fault_type != b.fault_type


def _opposite(s: Signature, r: Signature, z1: complex, km: float,
              ps: int, pr: int) -> Dict[str, float]:
    is0, ir0 = s.i1_pre * ps, r.i1_pre * pr
    far = s.v1_pre - z1 * is0                   # what end R must have measured
    base = abs(s.v1_pre)
    rot = far / r.v1_pre
    rot = rot / abs(rot) if abs(rot) > 0 else 1 + 0j
    out = {"voltage": abs(abs(far) - abs(r.v1_pre)) / base,
           "load": abs(ir0 * rot + is0) * abs(z1) / base,
           "load_limit": LOAD_LIMIT + CHARGING_PER_KM2 * km * km}
    pairs = (("negative", s.v2, s.i2 * ps, r.v2 * rot, r.i2 * pr * rot),
             ("superimposed", s.v1 - s.v1_pre, s.i1 * ps - is0,
              (r.v1 - r.v1_pre) * rot, (r.i1 * pr - ir0) * rot))
    drop = 0.0
    eqs = {}
    for name, vs, i_s, vr, ir in pairs:
        eqs[name] = (vs - vr + z1 * ir, z1 * (i_s + ir))
        drop = max(drop, (abs(i_s) + abs(ir)) * abs(z1) / base)
    # One position for both sequences: separate fits would let each absorb
    # its own error and accept a pair that no single fault explains.
    size = sum(abs(den) ** 2 for _, den in eqs.values())
    m = sum((num * den.conjugate()).real for num, den in eqs.values()) / size \
        if size > (1e-6 * base) ** 2 else 0.0
    m = min(max(m, 0.0), 1.0)
    for name, (num, den) in eqs.items():
        out[name] = abs(num - m * den) / base
    out["fault_drop"] = drop
    return out


def _passes(t: Dict[str, float]) -> bool:
    return (t["voltage"] <= VOLTAGE_LIMIT and t["load"] <= t["load_limit"]
            and max(t["negative"], t["superimposed"]) <= FAULT_LIMIT)


def compare_opposite(s: Signature, r: Signature, z1: complex, length_km: float,
                     polarity_s: int = 1, polarity_r: int = 1) -> Association:
    """Test a record from end S against one from end R of the same line."""
    t = _opposite(s, r, z1, length_km, polarity_s, polarity_r)
    res = Association("consistent", "opposite ends", tests=t)
    if t["voltage"] > VOLTAGE_LIMIT:
        res.reasons.append("pre-fault voltages do not fit the line at the measured load")
    if t["load"] > t["load_limit"]:
        res.reasons.append("pre-fault load does not leave one end and enter the other")
    if _conflicting_types(s, r):
        res.reasons.append(f"ground faults on different phases ({s.fault_type} and {r.fault_type})")
    prefault_fails = bool(res.reasons)
    fault_fails = max(t["negative"], t["superimposed"]) > FAULT_LIMIT
    if fault_fails:
        res.reasons.append("no single fault position on the line explains both records")

    if prefault_fails or fault_fails:
        res.verdict = "inconsistent"
        for flip_s, flip_r in ((-1, 1), (1, -1)):
            if not _conflicting_types(s, r) and t["fault_drop"] >= MIN_FAULT_DROP and _passes(
                    _opposite(s, r, z1, length_km, polarity_s * flip_s, polarity_r * flip_r)):
                res.verdict = "undetermined"
                res.reasons.append("everything fits if the currents at end "
                                   + ("S" if flip_s < 0 else "R") + " are reversed - check that CT's "
                                   "polarity; it has not been corrected here")
        if (res.verdict == "inconsistent" and not prefault_fails
                and not (s.saturated is False and r.saturated is False)):
            res.verdict = "undetermined"
            res.reasons.append("a CT that is saturated, or could not be checked, makes the fault comparison unreliable")
        return res
    if t["fault_drop"] < MIN_FAULT_DROP:
        res.verdict = "undetermined"
        res.reasons.append("too little fault current at either end to tell one event from another")
        return res
    if s.fault_type != r.fault_type:
        res.reasons.append(f"fault type is called {s.fault_type} at S and {r.fault_type} at R; "
                           "the phasors agree, so this looks like weak infeed at one end")
    res.reasons.append("voltage, load and fault phasors at both ends fit one event on this line")
    return res


def compare_same_terminal(a: Signature, b: Signature, z1: complex) -> Association:
    """Test two relays at one terminal (Main-1 and Main-2): everything must match."""
    base = abs(a.v1_pre)
    rot = a.v1_pre / b.v1_pre
    rot = rot / abs(rot)
    z = abs(z1)
    load = max(abs(a.i1_pre), abs(b.i1_pre))
    t = {"voltage": abs(abs(a.v1_pre) - abs(b.v1_pre)) / base,
         "load": abs(a.i1_pre - b.i1_pre * rot) * z / base,
         "load_limit": LOAD_LIMIT + SAME_BUS_LOAD * load * z / base,
         "fault_voltage": max(abs(a.v2 - b.v2 * rot),
                              abs((a.v1 - a.v1_pre) - (b.v1 - b.v1_pre) * rot)) / base}
    di = [(a.i2, b.i2 * rot), (a.i1 - a.i1_pre, (b.i1 - b.i1_pre) * rot)]
    size = max(max(abs(x), abs(y)) for x, y in di)
    t["fault_current"] = max(abs(x - y) for x, y in di) / size if size > 0 else 0.0
    t["fault_drop"] = size * z / base
    res = Association("consistent", "same terminal", tests=t)
    if t["voltage"] > VOLTAGE_LIMIT:
        res.reasons.append("pre-fault voltages differ")
    if t["load"] > t["load_limit"]:
        res.reasons.append("pre-fault load currents differ")
    if _conflicting_types(a, b):
        res.reasons.append(f"ground faults on different phases ({a.fault_type} and {b.fault_type})")
    prefault_fails = bool(res.reasons)
    if t["fault_voltage"] > SAME_BUS_LIMIT or t["fault_current"] > 0.10:
        res.reasons.append("fault voltages or currents differ")
    if res.reasons:
        res.verdict = "undetermined" if not prefault_fails and (a.saturated or b.saturated) else "inconsistent"
    elif t["fault_drop"] < MIN_FAULT_DROP:
        res.verdict = "undetermined"
        res.reasons.append("too little fault current to tell one event from another")
    else:
        res.reasons.append("both relays measured the same voltage, load and fault")
    return res
