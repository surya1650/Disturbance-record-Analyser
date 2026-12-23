"""Behaviour of real vendor exports, reproduced with synthetic signals only."""
import numpy as np
import pytest

from dranalyser.comtrade.parser import detect_phase_naming, map_channel, read_comtrade
from dranalyser.dsp.detect import pegged_samples
from dranalyser.dsp.pipeline import analyse
from dranalyser.dsp.saturation import detect_saturation
from dranalyser.synth.generator import SynthSpec, TerminalSpec, generate

CHANNELS = ('VA', 'VB', 'VC', 'IA', 'IB', 'IC')


def write(directory, names, units, columns, stamps, scale=None):
    directory.mkdir(parents=True, exist_ok=True)
    n, scale = len(stamps), scale or [1.] * len(names)
    cfg = ['Synthetic,Vendor,1999', f'{len(names)},{len(names)}A,0D']
    cfg += [f'{i},{nm},,,{u},{s!r},0,0,-32768,32767,1,1,P'
            for i, (nm, u, s) in enumerate(zip(names, units, scale, strict=True), 1)]
    cfg += ['50', '0', f'0,{n}', '01/01/2026,00:00:00.000000', '01/01/2026,00:00:00.500000', 'ASCII', '1']
    (directory / 'r.cfg').write_text('\n'.join(cfg) + '\n')
    data = np.column_stack(columns)
    (directory / 'r.dat').write_text(''.join(
        f'{i},{int(t)},' + ','.join(str(int(v)) for v in line) + '\n'
        for i, (t, line) in enumerate(zip(stamps, data, strict=True), 1)))
    return read_comtrade(str(directory / 'r.cfg'))


def test_phase_is_not_read_from_the_word_current_or_voltage():
    ids = ['Voltage -VA', 'Voltage -VB', 'Voltage -VC', 'Voltage -V4th', 'Current -IA', 'Current -IB',
           'Current -IC', 'Current -IN1']
    naming = detect_phase_naming(ids)
    got = [map_channel(i, 'V' if i[0] == 'V' else 'A', '', naming) for i in ids]
    assert got == ['VA', 'VB', 'VC', None, 'IA', 'IB', 'IC', 'IN']


def test_far_end_current_is_never_taken_for_the_local_one():
    assert map_channel('REM_LINE_IL1', 'A', 'L1', 'IEC') is None
    assert map_channel('LINE_CT_IL1', 'A', '', 'IEC') == 'IA'
    assert map_channel('LINE_CT_ILN', 'A', '', 'IEC') == 'IN'


def test_magnitude_trace_is_not_mapped_as_a_waveform(tmp_path):
    n, k = 800, np.arange(800)
    wave = [1000 * np.cos(2 * np.pi * k / 20 - s * 2 * np.pi / 3) for s in range(3)] * 2
    rec = write(tmp_path, [*CHANNELS, 'VN'], ['V'] * 3 + ['A'] * 3 + ['V'],
                [*wave, np.full(n, 500.)], k * 1000)
    assert 'VN' not in rec.analog and 'CH-MAGNITUDE' in rec.flag_codes()


def drifting_record(tmp_path, name, wander_us):
    """A fault on a steady 50 Hz system, sampled at slowly drifting instants.

    This is the hard case for keeping the sample index as the time base: the
    drift is then a real timing error, not the relay following the system.
    """
    src = generate(SynthSpec(m=.3, S=TerminalSpec(fs=12000.))).records['S']
    n = int(src.t[-1] * 1200) - 2
    k = np.arange(n)
    stamps = np.round(k * 1e6 / 1200 + wander_us * (1 - np.cos(2 * np.pi * k / n)))
    wave = {c: np.interp(stamps * 1e-6, src.t - src.t[0], src.analog[c]) for c in CHANNELS}
    scale = [float(np.max(np.abs(wave[c]))) / 30000 for c in CHANNELS]
    return write(tmp_path / name, CHANNELS, ['V'] * 3 + ['A'] * 3,
                 [np.round(wave[c] / s) for c, s in zip(CHANNELS, scale, strict=True)], stamps, scale)


def test_slow_drift_is_accepted_flagged_and_does_not_move_the_impedance(tmp_path):
    steady, drifting = drifting_record(tmp_path, 'a', 0.), drifting_record(tmp_path, 'b', 110.)
    assert not drifting.blocked()
    assert 'TIME-WANDER' in drifting.flag_codes() and 'TIME-WANDER' not in steady.flag_codes()
    assert not drifting.notes['timestamp_recovery']['alignment_eligible']
    a, b = analyse(steady), analyse(drifting)
    assert a.fault_type == b.fault_type
    ia, ib = a.indices(), b.indices()
    for v, i in (('V1', 'I1'), ('V2', 'I2'), ('V0', 'I0')):
        za = np.median(np.abs(a.ps.phasors[v][ia] / a.ps.phasors[i][ia]))
        zb = np.median(np.abs(b.ps.phasors[v][ib] / b.ps.phasors[i][ib]))
        assert zb == pytest.approx(za, rel=5e-3)


def test_blockwise_rate_jumps_are_still_refused(tmp_path):
    steps = np.full(799, 832.)
    steps[300:348] = 817.
    wave = [1000 * np.cos(2 * np.pi * np.arange(800) / 24 - s) for s in range(6)]
    rec = write(tmp_path, CHANNELS, ['V'] * 3 + ['A'] * 3, wave, np.r_[0, np.cumsum(steps)])
    assert rec.blocked() and 'TIME-DAT' in rec.flag_codes()


def test_peak_at_full_scale_is_not_clipping_but_a_held_limit_is():
    wave = np.round(32767 * np.cos(2 * np.pi * np.arange(400) / 20.1))
    assert pegged_samples(wave, -32768, 32767) == 0
    assert pegged_samples(np.clip(1.2 * wave, -32768, 32767), -32768, 32767) > 0


def test_window_ends_when_another_breaker_clears_the_fault():
    rec = generate(SynthSpec(m=.3)).records['S']
    before = analyse(rec)
    cleared = before.inception.t_refined + .08
    t = rec.t
    for c in ('VA', 'VB', 'VC'):
        pre, w = before.ref[c], 2 * np.pi * before.freq
        healthy = np.sqrt(2) * np.real(pre * np.exp(1j * w * t))
        rec.analog[c] = np.where(t < cleared, rec.analog[c], healthy)
    rec.digital.clear()                         # this relay did not trip
    after = analyse(rec)
    assert after.notes['voltage_recovery_t'] is not None
    assert after.window.t_end <= cleared + .002


def test_load_after_the_fault_means_this_breaker_did_not_open():
    rec = generate(SynthSpec(m=.3)).records['S']
    first = analyse(rec)
    assert first.t_open is not None
    w, t = 2 * np.pi * first.freq, rec.t
    for c in ('IA', 'IB', 'IC'):
        load = np.sqrt(2) * np.real(first.ref[c] * np.exp(1j * w * t))
        rec.analog[c] = np.where(t < first.t_open, rec.analog[c], load)
    rec.digital.clear()
    assert analyse(rec).t_open is None


def currents(peak_after, distort, fs=1200):
    t = np.arange(600) / fs
    wave = np.cos(2 * np.pi * 50 * t)
    amp = np.where(np.arange(600) < 240, 100., peak_after)
    third = np.where(np.arange(600) < 240, 0., distort * peak_after) * np.cos(2 * np.pi * 150 * t)
    return {'IA': amp * wave + third}


def test_arc_distortion_near_load_current_is_not_blamed_on_the_ct():
    small = detect_saturation(currents(150., .1), 1200., 50., 252, 600, prefault_end=238)
    assert small.detected is None and 'arc' in small.reason
    assert detect_saturation(currents(2000., .1), 1200., 50., 252, 600, prefault_end=238).detected is True


def test_distortion_below_ct_rating_is_not_blamed_on_the_ct():
    args = (currents(500., .1), 1200., 50., 252, 600)
    assert detect_saturation(*args, prefault_end=238).detected is True
    assert detect_saturation(*args, prefault_end=238, rated={'IA': 600.}).detected is None


def stepped(cycles, at=6):
    k = np.arange(252 + 24 * cycles)
    return {'IA': np.where(k < 252 + 24 * at, 5000., 7000.) * np.cos(2 * np.pi * k / 24)}, 1200., 50., 252, k.size


def test_one_change_of_fault_level_in_a_long_fault_is_ignored():
    assert detect_saturation(*stepped(14)).detected is False


def test_the_same_change_in_a_short_fault_still_counts():
    assert detect_saturation(*stepped(4, at=2)).detected is True


def test_unexplained_distortion_is_still_kept_out_of_locations():
    sat = detect_saturation(currents(150., .1), 1200., 50., 252, 600, prefault_end=238)
    assert sat.detected is None and sat.suspect
