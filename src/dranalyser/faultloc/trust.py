"""When a location may be published, and how wide its interval must be.

Two questions the estimators cannot answer about themselves.

Saturation. A corrupted current can satisfy the E5 magnitude equality at a
badly wrong m with a small residual, so neither the residual nor a reduced
weight is a defence. What does separate good answers from bad ones, on both
synthetic CT models, is agreement with an estimate that never touched the
corrupted current: Takagi at the healthy terminal. When the two agree the
healthy-end estimate is published with the disagreement inside its interval;
when they do not, nothing is.

Interval. Window spread understates error when the window barely exceeds the
DFT length, because the phasor has hardly moved and a slow transient looks
like a constant. The spread is scaled by the travel actually observed.

The constants were fitted on synthetic sweeps and checked on separate seeds.
The interval covers measurement error ONLY. Wrong line constants, CT/VT ratios
or polarity are not in it; faultloc/sensitivity.py reports what those would do.
"""
from __future__ import annotations

import math
from typing import List, Optional, Sequence, Tuple

from .estimators import Estimate

AGREEMENT_LIMIT_PU = 0.10
AGREEMENT_MARGIN_PU = 0.015
REFERENCE_ORDER = ("E2", "E3", "E1")


def spread_factor(cycles: float, dft_cycles: float) -> float:
    """Widening for a spread seen over (cycles - dft_cycles) of travel."""
    if not math.isfinite(cycles):
        return 1.0
    return max(1.0, 1.1 / (max(cycles - dft_cycles, 0.0) + 0.13))


def healthy_reference(estimates: Sequence[Estimate], end: str) -> Optional[Estimate]:
    for name in REFERENCE_ORDER:
        for e in estimates:
            if e.method == name + "@" + end and e.ok and math.isfinite(e.m):
                # off the line means this end cannot check anything; a lesser
                # method that happens to land inside is not a better witness
                return e if 0.0 <= e.m <= 1.0 else None
    return None


def contradiction(estimates: Sequence[Estimate], m: float) -> Tuple[float, List[str]]:
    """Distance from a two-ended answer to the NEAREST single-ended one.

    A CT that collapses completely leaves a clean, near-zero wave with nothing
    for the saturation detector to see, and E5 still balances. Every
    single-ended estimate then lies far from it. A wrong Z0 can do the same to
    a correct E5, so the interval is stretched rather than the answer withheld.
    """
    gaps = [abs(e.m - m) for e in estimates if e.ends == "single" and e.ok and math.isfinite(e.m)]
    if not gaps or min(gaps) <= AGREEMENT_LIMIT_PU:
        return 0.0, []
    return min(gaps), [
        "no single-ended estimate at either end comes within " + format(100.0 * min(gaps), ".0f")
        + " % of the line of the two-ended answer; the interval is stretched to include the "
        "nearest one. Check for an open or fully saturated CT, and the Z0 entered for the line."]


def resolve_saturation(
    estimates: Sequence[Estimate], ends: Sequence[str], saturated: Sequence[str],
    reasons: Sequence[str] = (),
) -> Tuple[Optional[Estimate], float, List[str]]:
    """(publishable estimate or None, minimum half interval, caveats)."""
    where = " and ".join(sorted(saturated))
    lead = "CT saturation at " + where + ": "
    unexplained = sorted({r for r in reasons if r})
    if unexplained:
        lead = "distorted current at " + where + " (" + "; ".join(unexplained) + "): "
    if len(ends) < 2:
        return None, 0.0, [lead + "this is the only record, so nothing independent of the "
                           "distorted current can check the distance. No location is reported; "
                           "obtain the far-end record."]
    if len(saturated) > 1:
        return None, 0.0, [lead + "both currents are distorted and no independent check "
                           "remains. No location is reported."]
    healthy = next(e for e in ends if e not in saturated)
    ref = healthy_reference(estimates, healthy)
    e5 = next((e for e in estimates if e.method == "E5" and e.ok and math.isfinite(e.m)), None)
    if ref is None or e5 is None:
        return None, 0.0, [lead + "the two-ended and healthy-end estimates are not both "
                           "available to check each other. No location is reported."]
    gap = abs(ref.m - e5.m)
    detail = (ref.method + " gives m=" + format(ref.m, ".3f") + " and E5 gives m="
              + format(e5.m, ".3f"))
    if gap > AGREEMENT_LIMIT_PU:
        return None, 0.0, [lead + detail + ". They disagree by " + format(100.0 * gap, ".0f")
                           + " % of the line and neither can be trusted. No location is reported."]
    return ref, gap + AGREEMENT_MARGIN_PU, [
        lead + "location taken from the healthy end " + healthy + " alone and cross-checked "
        "against E5 (" + detail + "). The interval includes that disagreement."]
