"""I-POLARITY must follow neutral current, not which noise sample is larger."""
import numpy as np
import pytest

from dranalyser.comtrade.conformance import check
from dranalyser.synth.generator import SynthSpec, TerminalSpec, generate


def flagged(seed, fault, reverse):
    term = TerminalSpec(adc_bits=12, noise_pct=.2)
    rec = generate(SynthSpec(seed=seed, fault=fault, rf=5, S=term, R=term)).records["S"]
    # An independently digitised neutral channel, as real relays record it.
    noise = np.random.default_rng(seed).normal(0, 3, rec.t.size)
    rec.analog["IN"] = rec.analog["IN"] * (-1 if reverse else 1) + noise
    check(rec)
    return any(f.code == "I-POLARITY" for f in rec.flags)


@pytest.mark.parametrize("fault", ["AG", "BCG", "AB", "ABC"])
def test_healthy_neutral_is_never_called_reversed(fault):
    assert not any(flagged(s, fault, False) for s in range(25))


@pytest.mark.parametrize("fault", ["AG", "BCG"])
def test_reversed_neutral_is_found_from_the_ground_fault(fault):
    assert all(flagged(s, fault, True) for s in range(25))


def test_no_neutral_current_means_no_verdict():
    assert not any(flagged(s, "AB", True) for s in range(25))
