"""Which incidents hold records of the same fault (PROJECT_CONTEXT.md section 5.2).

Topology is the hard filter: only records already placed on the same registry
line, at a known end, are compared. Placement comes from the operator or the
AssetResolver; this module never works out an end from the electrical match,
because a swapped end mirrors the location.

Electrical evidence decides, clocks only annotate, and nothing is merged here.
The result is a proposal that an operator confirms. When more than one
grouping is possible every candidate is shown and none is preferred.
"""
from __future__ import annotations

import datetime as dt
import os
from dataclasses import asdict
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..comtrade.parser import read_cff, read_comtrade
from ..dsp.pipeline import analyse
from ..faultloc.association import (Signature, compare_opposite,
                                    compare_same_terminal, signature)
from ..registry.model import Line
from .bundle import Bundle

COMPLEX = ("v1_pre", "i1_pre", "v1", "i1", "v2", "i2")
# Skew alone never rejects a pair, but beyond a day one record's clock is lost
# or these are two events; an operator has to say which. Project policy.
CLOCK_REVIEW_S = 24 * 3600.0
CLOCK_NOTE_S = 60.0


def attach_signatures(bundle: Bundle) -> None:
    """Store each usable record's signature, or the reason it has none."""
    for f in bundle.usable():
        full = os.path.join(bundle.root, f.name.replace("/", os.sep))
        try:
            read = read_cff if full.lower().endswith(".cff") else read_comtrade
            sig = signature(analyse(read(full, channel_mapping=f.channel_mapping)))
        except Exception as exc:                # noqa: BLE001 - shown, not raised
            f.signature = {"unavailable": type(exc).__name__ + ": " + str(exc)[:150]}
            continue
        if sig is None:
            f.signature = {"unavailable": "no fault with a usable window and all "
                                          "voltages and currents in this record"}
            continue
        raw = asdict(sig)
        for k in COMPLEX:
            raw[k] = [raw[k].real, raw[k].imag]
        f.signature = raw


def _signature(raw: Dict[str, Any]) -> Signature:
    return Signature(**{k: complex(*v) if k in COMPLEX else v for k, v in raw.items()})


def placed_records(bundle: Dict[str, Any], metadata: Dict[str, Any]) -> Tuple[List[dict], List[dict]]:
    """(comparable, not comparable with a reason) for one stored bundle."""
    placed, left = [], []
    for f in bundle.get("files", []):
        if f.get("kind") != "comtrade":
            continue
        name, sig = f["name"], f.get("signature") or {}
        declared = metadata.get("assignments", {}).get(name)
        line = metadata.get("line_id") or ""
        if declared and line:
            end, basis = declared["end"], "assignment"
        else:
            line, end, basis = f.get("suggested_line_id", ""), f.get("suggested_end", ""), "resolver suggestion"
        if declared and declared["role"] == "excluded":
            left.append({"name": name, "reason": "excluded from the incident"})
        elif not sig or "unavailable" in sig:
            left.append({"name": name, "reason": sig.get("unavailable")
                         or "not usable, or inspected before pairing existed; review and rerun"})
        elif not (line and end):
            left.append({"name": name, "reason": "line and end are not known: "
                         + (f.get("suggested_reason") or "assign them first")})
        else:
            placed.append({"name": name, "line_id": line, "end": end, "basis": basis,
                           "trigger_time": f.get("trigger_time", ""), "signature": sig})
    return placed, left


def _clock_gap(a: str, b: str) -> Optional[float]:
    try:
        return abs((dt.datetime.fromisoformat(a) - dt.datetime.fromisoformat(b)).total_seconds())
    except (TypeError, ValueError):
        return None


def compare_records(a: dict, b: dict, line: Line) -> dict:
    sa, sb = _signature(a["signature"]), _signature(b["signature"])
    if a["end"] == b["end"]:
        res = compare_same_terminal(sa, sb, line.z1)
    else:
        s, r = (sa, sb) if a["end"] == "S" else (sb, sa)
        res = compare_opposite(s, r, line.z1, line.length_km,
                               line.terminals["S"].i_polarity, line.terminals["R"].i_polarity)
    gap = _clock_gap(a["trigger_time"], b["trigger_time"])
    reasons, verdict = list(res.reasons), res.verdict
    if gap is None:
        reasons.append("trigger times could not be compared")
    elif gap > CLOCK_REVIEW_S:
        reasons.append(f"trigger times are {gap / 86400:.1f} days apart")
        if verdict == "consistent":
            verdict = "undetermined"
    elif gap > CLOCK_NOTE_S:
        reasons.append(f"trigger times differ by {gap:.0f} s; clock skew is common and was not used")
    return {"records": [a["name"], b["name"]], "ends": [a["end"], b["end"]], "relation": res.relation,
            "verdict": verdict, "reasons": reasons, "clock_gap_s": gap,
            "tests": {k: round(v, 5) for k, v in res.tests.items()}}


def compare_incidents(a: Sequence[dict], b: Sequence[dict], line: Line) -> dict:
    """Every record of one incident against every record of the other."""
    checks = [compare_records(x, y, line) for x in a for y in b]
    seen = {c["verdict"] for c in checks}
    if len(seen) == 1:
        verdict = seen.pop()
    else:
        # One agreeing pair beside a contradicting one is not agreement.
        verdict = "consistent" if seen == {"consistent", "undetermined"} else "undetermined"
    return {"verdict": verdict, "checks": checks}


def group(identity: str, incidents: Dict[str, Sequence[dict]], line: Line) -> dict:
    """The incidents that fit `identity`, and whether that grouping is unique.

    It is unique only when every incident reached through a match also matches
    every other one. Otherwise two different events compete for one record.
    """
    members, queue, seen = {identity}, [identity], {}

    def pair(x: str, y: str) -> dict:
        key = (min(x, y), max(x, y))
        if key not in seen:
            seen[key] = compare_incidents(incidents[key[0]], incidents[key[1]], line)
        return seen[key]

    while queue:
        x = queue.pop()
        for y in incidents:
            if y not in members and pair(x, y)["verdict"] == "consistent":
                members.add(y)
                queue.append(y)
    ordered = sorted(members)
    clique = all(pair(x, y)["verdict"] == "consistent"
                 for i, x in enumerate(ordered) for y in ordered[i + 1:])
    candidates = [{"incident_id": y, **pair(identity, y)} for y in incidents
                  if y != identity and pair(identity, y)["verdict"] != "inconsistent"]
    candidates.sort(key=lambda c: c["verdict"] != "consistent")
    status = "none" if len(members) == 1 else "unique" if clique else "ambiguous"
    return {"status": status, "members": ordered, "candidates": candidates,
            "rejected": sum(1 for y in incidents if y != identity
                            and pair(identity, y)["verdict"] == "inconsistent")}
