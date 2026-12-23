"""Line-data workbook import. Every row here is invented."""
import json

import pytest

from dranalyser.cli import main
from dranalyser.registry.catalogue import FIELDS, build_catalogue
from dranalyser.registry.workbook import consistency, split_feeder, workbook_snapshot

openpyxl = pytest.importorskip('openpyxl')


def row(station, feeder, km=20., z1='2 +j 8 = 8.25', z0='6 +j 24 = 24.74', kv='132'):
    data = dict(station=station, feeder=feeder, bus_id=None, bus_number='7', date='03/04/24', reference='SYN',
                kv=kv, length_km=km, z1=z1, z0=z0, ct_ratio='600 /1 A', vt_ratio='132000 /110 V', relay='Example/T')
    return [data[k] for k in FIELDS]


def book(path, rows, title='Demo TL'):
    b = openpyxl.Workbook()
    b.active.title = title
    for values in [list(FIELDS.values()), *rows]:
        b.active.append(values)
    b.create_sheet('Demo PTR').append(['Bus ID'])
    b.save(path)
    return path


def check(tmp_path, rows):
    return consistency(build_catalogue(workbook_snapshot(book(tmp_path/'l.xlsx', rows))))


@pytest.mark.parametrize('text, expected', [
    ('ALPHA -', ('ALPHA', set())), ('ALPHA - 1&2', ('ALPHA', {'1', '2'})),
    ('ALPHA(NEW) - 2', ('ALPHANEW', {'2'})), ('POOLING STN-1 - 1&2', ('POOLINGSTN1', {'1', '2'}))])
def test_feeder_name_and_circuits_are_separated(text, expected):
    assert split_feeder(text) == expected


def test_disagreeing_ends_are_reported_and_not_averaged(tmp_path):
    out = check(tmp_path, [row('A', 'B - 1&2', 20.), row('B', 'A - 1&2', 31.), row('C', 'D -'), row('D', 'C -')])
    assert out['pairs_agreeing'] == 1
    assert out['pairs_conflicting'][0]['differences'] == {'length_km': [20., 31.]}


def test_different_circuit_or_voltage_is_not_the_same_line(tmp_path):
    out = check(tmp_path, [row('A', 'B - 1'), row('B', 'A - 2'), row('C', 'D -'), row('D', 'C -', kv='220')])
    assert out['pairs_agreeing'] == 0 and not out['pairs_conflicting']
    assert len(out['rows_without_other_end']) == 4


def test_impossible_impedance_per_km_is_listed(tmp_path):
    out = check(tmp_path, [row('A', 'B -', km=.5), row('C', 'D -', z0='2 +j 1 = 2.24')])
    assert [len(x['why']) for x in out['implausible']] == [1, 1]


def test_cli_imports_and_checks_a_workbook(tmp_path, capsys):
    source = book(tmp_path/'lines.xlsx', [row('A', 'B -'), row('B', 'A -')])
    assert main(['catalogue', 'import', str(source), '--out', str(tmp_path/'c.json')]) == 0
    assert main(['catalogue', 'check', str(tmp_path/'c.json'), '--out', str(tmp_path/'r.json')]) == 0
    assert json.loads((tmp_path/'r.json').read_text())['pairs_agreeing'] == 1
    first = json.loads((tmp_path/'c.json').read_text())['catalogue']['rows'][0]
    assert first['url'] == 'lines.xlsx [Demo TL] row 2'


def test_damaged_workbook_is_refused_in_words(tmp_path, capsys):
    (tmp_path/'bad.xlsx').write_bytes(b'not a workbook')
    assert main(['catalogue', 'import', str(tmp_path/'bad.xlsx'), '--out', str(tmp_path/'c.json')]) == 2
    assert 'refused' in capsys.readouterr().out
