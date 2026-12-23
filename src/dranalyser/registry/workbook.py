"""Line-data workbook (.xlsx) -> source snapshot, and a two-ended consistency report.

The workbook lists every line twice, once from each station. That redundancy is
the only check available on the numbers, so disagreements are reported and never
averaged. Nothing here approves a line model.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import math
import re
from collections import defaultdict
from pathlib import Path

from .catalogue import identity, text

SCHEMA = 'dranalyser.workbook-snapshot.v1'
# Per-km positive-sequence reactance of any overhead line. Outside this the
# length or the impedance is wrong, or part of the route is cable.
X1_PER_KM = (0.20, 0.55)
_CIRCUIT = re.compile(r'\s*-\s*(\d+(?:\s*[&,]\s*\d+)*)?\s*$')


def _cell(value):
    if isinstance(value, (dt.datetime, dt.date)):
        return value.strftime('%d/%m/%y')
    return value


def workbook_snapshot(path):
    try:
        import openpyxl
    except ImportError as exc:
        raise ValueError('Reading .xlsx needs openpyxl: pip install "dranalyser[xlsx]"') from exc
    raw = Path(path).read_bytes()
    try:
        book = openpyxl.load_workbook(path, data_only=True, read_only=False)
    except Exception as exc:        # openpyxl raises many types on a damaged file
        raise ValueError('Not a readable .xlsx workbook: '+str(exc)) from exc
    sha = hashlib.sha256(raw).hexdigest()
    sheets = []
    for index, sheet in enumerate(book.worksheets):
        rows = [[_cell(v) for v in row] for row in sheet.iter_rows(values_only=True)]
        sheets.append({'properties': {'sheetId': index, 'title': sheet.title}, 'values': rows})
    return {'schema': SCHEMA, 'source': {'spreadsheet_id': 'xlsx-'+sha[:32], 'file': Path(path).name,
                                         'sha256': sha}, 'sheets': sheets}


def split_feeder(value):
    """'NAME - 1&2' -> ('NAME', {'1', '2'}). No circuit number -> an empty set."""
    raw = text(value)
    match = _CIRCUIT.search(raw)
    if not match:
        return identity(raw), frozenset()
    return identity(raw[:match.start()]), frozenset(re.findall(r'\d+', match.group(1) or ''))


def _differences(a, b):
    out = {}
    for key in ('length_km', 'z1', 'z0'):
        x, y = a[key], b[key]
        if x is None or y is None:
            continue
        if key == 'length_km':
            if abs(x-y) > .005:
                out[key] = [x, y]
        elif max(abs(x[c]-y[c]) for c in 'rx') > .015:
            out[key] = [[x['r'], x['x']], [y['r'], y['x']]]
    return out


def consistency(catalogue):
    """Compare the two listings of each line. Candidates only, never approval."""
    rows = [r for r in catalogue['rows'] if r['station'] and r['feeder'] and r['kv']]
    index = defaultdict(list)
    for row in rows:
        index[(identity(row['station']), row['kv'])].append(row)
    conflicts, unpaired, agreed, seen = [], [], 0, set()
    for row in rows:
        far, circuits = split_feeder(row['feeder'])
        matches = []
        for other in index[(far, row['kv'])]:
            name, theirs = split_feeder(other['feeder'])
            if other is not row and name == identity(row['station']) and (circuits == theirs or circuits & theirs):
                matches.append(other)
        if not matches:
            unpaired.append(row['id'])
        for other in matches:
            pair = tuple(sorted((row['id'], other['id'])))
            if pair in seen:
                continue
            seen.add(pair)
            different = _differences(row, other)
            if different:
                conflicts.append({'rows': [row['id'], other['id']], 'kv': row['kv'],
                                  'line': [row['station'], row['feeder']], 'differences': different})
            else:
                agreed += 1
    implausible = []
    for row in rows:
        z1, z0, km = row['z1'], row['z0'], row['length_km']
        if not z1 or not km or km <= 0:
            continue
        why = []
        if not X1_PER_KM[0] <= z1['x']/km <= X1_PER_KM[1]:
            why.append(f"X1 is {z1['x']/km:.3f} ohm/km")
        if z0 and math.hypot(z0['r'], z0['x']) <= math.hypot(z1['r'], z1['x']):
            why.append('Z0 is not larger than Z1')
        if why:
            implausible.append({'row': row['id'], 'line': [row['station'], row['feeder']], 'kv': row['kv'],
                                'length_km': km, 'why': why})
    return {'pairs_agreeing': agreed, 'pairs_conflicting': conflicts, 'rows_without_other_end': unpaired,
            'implausible': implausible}
