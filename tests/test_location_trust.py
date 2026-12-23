"""Saturation detection, the publish/withhold policy and interval honesty."""
import math

import numpy as np
import pytest

from dranalyser import stagea
from dranalyser.dsp.pipeline import analyse
from dranalyser.dsp.saturation import detect_saturation
from dranalyser.faultloc.ensemble import TerminalInput, locate
from dranalyser.faultloc.estimators import Estimate
from dranalyser.faultloc.sensitivity import input_sensitivity
from dranalyser.faultloc.trust import contradiction, healthy_reference, resolve_saturation, spread_factor
from dranalyser.registry.model import uniform_line
from dranalyser.synth.generator import SynthSpec, TerminalSpec, generate


def incident(spec):
    line = uniform_line('T', 't', spec.kv, spec.line_km, spec.z1_per_km, spec.z0_per_km,
                        spec.zs1_S, spec.zs0_S, spec.zs1_R, spec.zs0_R)
    case = generate(spec)
    return line, {e: TerminalInput(analyse(case.records[e]), e, getattr(spec, 'zs1_'+e), getattr(spec, 'zs0_'+e))
                  for e in 'SR'}


def saturated(**kw):
    return TerminalSpec(ct_saturation=True, ct_model='iec', trip_delay_s=.06, **kw)


# -- detector -------------------------------------------------------------
@pytest.mark.parametrize('fs', [600., 1000., 1200., 2000., 4800.])
@pytest.mark.parametrize('noise', [.02, .25])
def test_healthy_record_is_not_called_saturated_at_any_sampling_rate(fs, noise):
    rec = generate(SynthSpec(S=TerminalSpec(fs=fs, noise_pct=noise))).records['S']
    assert analyse(rec).saturation.detected is False


@pytest.mark.parametrize('fs', [600., 1000., 2000., 4800.])
def test_saturated_core_is_found_at_every_sampling_rate(fs):
    rec = generate(SynthSpec(m=.1, S=saturated(fs=fs, ct_accuracy_limit=6, ct_remanence_pu=.6))).records['S']
    sat = analyse(rec).saturation
    assert sat.detected is True and 'IA' in sat.channels and sat.severity > 1


def test_core_already_saturated_on_load_is_never_certified_healthy():
    # Here even the inception is obscured, so 'unknown' is as good as 'detected'.
    rec = generate(SynthSpec(m=.2, S=TerminalSpec(fs=4800., ct_saturation=True))).records['S']
    assert analyse(rec).saturation.detected is not False


def test_prefault_distortion_raises_the_limit_only_up_to_the_cap():
    t = np.arange(400)/1000
    clean = np.sin(2*np.pi*49.3*t)   # off nominal, so samples do not repeat
    bent = np.clip(clean, -.3, .3)
    assert detect_saturation({'IA': bent}, 1000., 49.3, 200, 300, prefault_end=150).detected is True


def test_coarse_quantisation_of_a_small_current_is_not_saturation():
    t = np.arange(400)/1000
    wave = {'I'+p: np.round(3.3*np.sin(2*np.pi*50*t+a)) for p, a in zip('ABC', (0, -2.1, 2.1), strict=True)}
    assert detect_saturation(wave, 1000., 50., 200, 300, prefault_end=150).detected is False


@pytest.mark.parametrize('wave', [{}, {'IA': np.full(50, np.nan)}, {'IA': np.zeros(50)}, {'IA': np.ones(10)}])
def test_too_little_evidence_is_unknown_not_healthy(wave):
    assert detect_saturation(wave, 1000., 50., 0, 50).detected is None


# -- CT model used to grade it ---------------------------------------------
def test_iec_ct_error_is_ten_percent_at_its_accuracy_limit_and_rate_independent():
    from dranalyser.synth.generator import _ct_excitation
    losses = []
    for fs in (1200., 4800.):
        t = np.arange(int(.2*fs))/fs
        ip = math.sqrt(2)*20*800*np.cos(2*np.pi*50*t)   # symmetrical: no offset flux
        out = _ct_excitation(ip, t, 50., 800., 20., 0.)
        losses.append(float(np.max(np.abs(ip-out))/np.max(np.abs(ip))))
    assert losses[0] == pytest.approx(losses[1], rel=.15)
    assert .05 < losses[1] < .15


def test_unknown_ct_model_is_rejected():
    with pytest.raises(ValueError, match='unknown CT model'):
        generate(SynthSpec(S=TerminalSpec(ct_model='magic')))


# -- policy ----------------------------------------------------------------
def est(method, m, ends='single', ok=True):
    return Estimate(method, m, .001, ends=ends, ok=ok)


def test_agreeing_healthy_end_is_published_with_the_disagreement_inside_the_interval():
    ref, half, notes = resolve_saturation([est('E2@R', .42), est('E5', .45, 'two')], ['R', 'S'], ['S'])
    assert ref.method == 'E2@R' and half == pytest.approx(.045)
    assert 'healthy end R' in notes[0] and 'E2@R' in notes[0] and 'E5' in notes[0]


@pytest.mark.parametrize('estimates,ends,sat', [
    ([est('E2@R', .2), est('E5', .45, 'two')], ['R', 'S'], ['S']),              # contradiction
    ([est('E2@R', .4), est('E5', .4, 'two')], ['R', 'S'], ['R', 'S']),          # no healthy end
    ([est('E2@S', .4)], ['S'], ['S']),                                          # single record
    ([est('E2@R', .4), est('E5', math.nan, 'two', False)], ['R', 'S'], ['S']),  # nothing to check with
    ([est('E1@R', .4), est('E2@R', 1.2), est('E5', .4, 'two')], ['R', 'S'], ['S']),
])
def test_unsupported_saturated_locations_are_withheld_with_a_reason(estimates, ends, sat):
    ref, _, notes = resolve_saturation(estimates, ends, sat)
    assert ref is None and 'No location is reported' in notes[0]


def test_lesser_method_does_not_replace_an_off_line_takagi_estimate():
    assert healthy_reference([est('E1@R', .4), est('E2@R', -.1)], 'R') is None


def test_contradicted_two_ended_answer_stretches_to_the_nearest_single_ended():
    gap, notes = contradiction([est('E1@S', .9), est('E2@R', .7), est('E5', .3, 'two')], .3)
    assert gap == pytest.approx(.4) and notes
    assert contradiction([est('E1@S', .9), est('E2@R', .35)], .3) == (0., [])
    assert contradiction([], .3) == (0., [])


def test_interval_widening_grows_as_the_window_approaches_the_dft_length():
    assert spread_factor(1.05, 1.) > spread_factor(1.5, 1.) > spread_factor(3., 1.) == 1.
    assert spread_factor(float('inf'), 1.) == 1.


# -- end to end --------------------------------------------------------------
def test_saturated_incident_uses_healthy_end_and_covers_the_truth():
    spec = SynthSpec(m=.3, S=saturated(ct_accuracy_limit=8, ct_remanence_pu=.5),
                     R=TerminalSpec(fs=1200., prefault_s=.14, trip_delay_s=.06))
    line, terms = incident(spec)
    assert terms['S'].sat and not terms['R'].sat
    res = locate(line, terms)
    assert res.ok and res.method.endswith('@R') and res.diagnostics['cross_checked_end'] == 'R'
    assert res.interval_pu[0] <= spec.m <= res.interval_pu[1]
    alone = locate(line, {'S': terms['S']})
    assert not alone.ok and alone.diagnostics['withheld'] == 'ct_saturation' and alone.estimates


def test_window_under_one_cycle_stays_two_ended_on_half_cycle_phasors():
    fast = dict(trip_delay_s=.012, breaker_time_s=.043, noise_pct=.02)
    spec = SynthSpec(m=.35, S=TerminalSpec(**fast), R=TerminalSpec(fs=1200., prefault_s=.14, **fast))
    line, terms = incident(spec)
    assert .5 < min(t.analysed.window.cycles for t in terms.values()) < 1
    res = locate(line, terms)
    assert res.mode == 'two-ended' and res.m == pytest.approx(.35, abs=.03)
    assert any('half-cycle' in c for c in res.caveats)
    assert not any(t.analysed.ps.half_cycle for t in terms.values()), 'caller data must not change'


def test_input_tolerance_is_reported_apart_from_the_measurement_interval():
    line, terms = incident(SynthSpec(m=.35))
    res = locate(line, terms)
    e5 = next(e for e in res.estimates if e.method == 'E5')
    assert res.diagnostics['input_tolerance_pu'] == e5.diagnostics['input_total']
    parts = [e5.diagnostics['input_'+k] for k in ('line_impedance', 'ct', 'vt')]
    assert e5.diagnostics['input_total'] == pytest.approx(math.hypot(*parts))
    assert 'assumed' in res.diagnostics['input_tolerance_basis']
    assert (res.interval_pu[1]-res.interval_pu[0])/2 < e5.diagnostics['input_total']


def test_input_sensitivity_reflects_a_real_impedance_error():
    truth = generate(SynthSpec(m=.35, zs1_R=1.5+30j)).truth
    p, z = truth.phasors, truth.z1_line
    out = input_sensitivity(.35, p['V2S'], p['I2S'], p['V2R'], p['I2R'], z)
    from dranalyser.faultloc.estimators import e5_roots
    moved = min(e5_roots(p['V2S'], p['I2S'], p['V2R'], p['I2R'], z*1.02)[0], key=lambda x: abs(x-.35))
    assert out['line_impedance'] >= abs(moved-.35) > 0
    assert input_sensitivity(.3, math.nan, 1, 1, 1, z) is None


# -- the acceptance gate itself ------------------------------------------------
@pytest.mark.parametrize('model', ['legacy', 'iec'])
def test_sweep_intervals_are_honest_on_both_ct_models(model):
    summ = stagea.run(cases=500, workers=1, seed=21, ct_model=model)
    assert summ.coverage() >= stagea.MIN_COVERAGE
    assert summ.silent_gross_rate() == 0


def test_gate_fails_when_intervals_are_dishonest():
    summ = stagea.run(cases=60, workers=1, seed=4)
    assert summ.passed()
    for r in summ.results:
        r.half_pct = 1e-9
    assert not summ.passed()
