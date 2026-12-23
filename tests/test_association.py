"""Pairing evidence graded on the synthetic oracle, with true and false pairs."""
from __future__ import annotations

import datetime as dt
from dataclasses import asdict, replace

import numpy as np
import pytest

from dranalyser.dsp.pipeline import analyse
from dranalyser.faultloc.association import (compare_opposite,
                                             compare_same_terminal, signature)
from dranalyser.registry.model import Line
from dranalyser.synth.generator import SynthSpec, TerminalSpec, generate
from dranalyser.workbench.pairing import COMPLEX, group, placed_records

FAULTS = ("AG", "BG", "CG", "AB", "BC", "CA", "ABG", "BCG", "CAG", "ABC")
Z1 = SynthSpec().z1_per_km * SynthSpec().line_km


def event(seed, **over):
    """Signatures of one random event, with instrument-class errors applied."""
    r = np.random.default_rng(seed)

    def term():
        return TerminalSpec(fs=float(r.choice([1000, 1200, 2400])), prefault_s=float(r.uniform(.06, .2)),
                            post_s=.3, breaker_time_s=float(r.uniform(.04, .07)), adc_bits=16,
                            sample_phase=float(r.uniform()), noise_pct=.2)
    values = dict(m=float(r.uniform(.03, .97)), fault=str(r.choice(FAULTS)), rf=float(r.choice([0, 2, 10, 30])),
                  load_angle_deg=float(r.uniform(-15, 15)), inception_angle_deg=float(r.uniform(0, 360)),
                  S=term(), R=term(), seed=seed)
    out = {}
    for end, rec in generate(SynthSpec(**{**values, **over})).records.items():
        for ch in rec.analog:
            rec.analog[ch] = rec.analog[ch] * (1 + r.uniform(*((-.03, .03) if ch[0] == "V" else (-.01, .01))))
        out[end] = signature(analyse(rec))
    return out


@pytest.fixture(scope="module")
def events():
    return [event(i) for i in range(60)]


def reverse(sig):
    return replace(sig, i1_pre=-sig.i1_pre, i1=-sig.i1, i2=-sig.i2)


@pytest.mark.parametrize("z_error", [0.9, 1.0, 1.1])
def test_true_pairs_fit_and_false_pairs_do_not(events, z_error):
    truth = [compare_opposite(e["S"], e["R"], Z1 * z_error, 100).verdict for e in events]
    assert truth.count("consistent") == len(events)
    false = [compare_opposite(a["S"], b["R"], Z1 * z_error, 100).verdict
             for i, a in enumerate(events) for j, b in enumerate(events) if i != j]
    assert false.count("consistent") / len(false) < 0.02


def test_a_reversed_ct_is_named_not_corrected(events):
    for e in events[:25]:
        for s, r, end in ((e["S"], reverse(e["R"]), "R"), (reverse(e["S"]), e["R"], "S")):
            res = compare_opposite(s, r, Z1, 100)
            assert res.verdict == "undetermined"
            assert any(f"currents at end {end} are reversed" in t for t in res.reasons)


def test_both_end_labels_swapped_is_a_documented_blind_spot(events):
    """Guards the docstring's claim: placement cannot be delegated to this test."""
    for e in events[:10]:
        assert compare_opposite(e["R"], e["S"], Z1, 100).verdict == "consistent"


def test_unassessed_saturation_cannot_reject_a_pair_on_fault_phasors(events):
    def verdicts(state):
        return [compare_opposite(e["S"], replace(e["R"], i1=e["R"].i1 * .5, i2=e["R"].i2 * .5, saturated=state),
                                 Z1, 100) for e in events]
    # Load is untouched, so only the fault comparison can object.
    healthy = [i for i, v in enumerate(verdicts(False)) if v.verdict == "inconsistent"]
    # A minority: in a near-homogeneous network a pure magnitude error moves m
    # rather than breaking the fit, so most halved currents still pass.
    assert len(healthy) >= 5
    for state in (True, None):
        got = verdicts(state)
        assert {got[i].verdict for i in healthy} == {"undetermined"}


def test_two_relays_at_one_terminal(events):
    turn = np.exp(1j * 1.234)
    for i, e in enumerate(events[:20]):
        s = e["S"]
        twin = replace(s, **{k: getattr(s, k) * turn for k in COMPLEX})
        assert compare_same_terminal(s, twin, Z1).verdict == "consistent"
        assert compare_same_terminal(s, events[i + 20]["S"], Z1).verdict == "inconsistent"


def test_an_unfaulted_record_has_no_signature():
    rec = generate(SynthSpec(seed=1)).records["S"]
    n = int(.08 * rec.fs)
    rec.t, rec.analog = rec.t[:n], {k: v[:n] for k, v in rec.analog.items()}
    rec.digital = {k: v[:n] for k, v in rec.digital.items()}
    assert signature(analyse(rec)) is None


# -- grouping ---------------------------------------------------------------
def record(sig, end, at=0.0, name=None):
    raw = asdict(sig)
    for k in COMPLEX:
        raw[k] = [raw[k].real, raw[k].imag]
    when = dt.datetime(2026, 8, 20, 12) + dt.timedelta(seconds=at)
    return [{"name": name or end + ".cfg", "line_id": "L", "end": end, "basis": "assignment",
             "trigger_time": str(when), "signature": raw}]


@pytest.fixture(scope="module")
def line(tmp_path_factory):
    import yaml

    from dranalyser.registry.loader import load_line
    spec = SynthSpec()
    path = tmp_path_factory.mktemp("line") / "l.yaml"
    path.write_text(yaml.safe_dump({
        "id": "L", "name": "L", "kv": 220,
        "sections": [{"from_km": 0, "to_km": spec.line_km, "r1": spec.z1_per_km.real, "x1": spec.z1_per_km.imag,
                      "r0": spec.z0_per_km.real, "x0": spec.z0_per_km.imag}],
        "terminals": {e: {"substation": e, "vt_type": "CVT", "zs1": [1, 12], "zs0": [2, 20]} for e in "SR"}}),
        encoding="utf-8")
    out = load_line(str(path))
    assert isinstance(out, Line)
    return out


def test_large_clock_skew_does_not_prevent_a_unique_match(events, line):
    pool = {"a": record(events[0]["S"], "S"), "b": record(events[0]["R"], "R", 1418),
            "c": record(events[1]["R"], "R", 1)}
    got = group("a", pool, line)
    assert (got["status"], got["members"]) == ("unique", ["a", "b"])
    assert "1418 s" in " ".join(got["candidates"][0]["checks"][0]["reasons"])
    assert group("b", pool, line)["members"] == ["a", "b"]
    assert group("c", pool, line)["status"] == "none"


def test_two_events_competing_for_one_record_are_ambiguous(events, line):
    s, r = events[2]["S"], events[2]["R"]
    # A second record at R that fits S but, by a hair, not the first at R:
    # exactly what a repeated shot onto one permanent fault looks like.
    near = {k: getattr(r, k) for k in COMPLEX}
    lo = replace(r, **{**near, "v2": r.v2 - .027 * abs(r.v1_pre)})
    hi = replace(r, **{**near, "v2": r.v2 + .027 * abs(r.v1_pre)})
    pool = {"s": record(s, "S"), "lo": record(lo, "R"), "hi": record(hi, "R")}
    got = group("s", pool, line)
    assert got["status"] == "ambiguous", got
    assert {c["incident_id"] for c in got["candidates"]} == {"lo", "hi"}


def test_records_days_apart_need_an_operator(events, line):
    pool = {"a": record(events[0]["S"], "S"), "b": record(events[0]["R"], "R", 5 * 86400)}
    got = group("a", pool, line)
    assert got["status"] == "none"
    assert got["candidates"][0]["verdict"] == "undetermined"


def test_a_record_without_a_known_end_is_left_out_with_its_reason(events):
    sig = record(events[0]["S"], "S")[0]["signature"]
    base = {"kind": "comtrade", "signature": sig}
    placed, left = placed_records({"files": [
        {**base, "name": "a", "suggested_line_id": "L", "suggested_end": "S"},
        {**base, "name": "b", "suggested_reason": "two circuits fit"},
        {**base, "name": "c", "signature": {"unavailable": "no VT"}},
        {**base, "name": "d"}]}, {"line_id": "L", "assignments": {"d": {"end": "", "role": "excluded"}}})
    assert [p["name"] for p in placed] == ["a"]
    assert {x["name"]: x["reason"] for x in left}["c"] == "no VT"
    assert "two circuits fit" in {x["name"]: x["reason"] for x in left}["b"]
    assert len(left) == 3
