"""Pairing through the application: proposed, confirmed by a person, reversible."""
from __future__ import annotations

import json

import pytest

pytest.importorskip('fastapi')
from test_application import environment, payload  # noqa: F401 - fixture

from dranalyser.application.worker import Worker


def upload(client, source, end, **metadata):
    meta = {'line_id': 'SYNTHETIC-DEMO', 'auto_analyse': True,
            'assignments': {f'{end}/event.cfg': {'end': end, 'role': 'primary'}}, **metadata}
    r = client.post('/api/intake', files=payload(source, end), data={'name': f'End {end}', 'metadata': json.dumps(meta)})
    assert r.status_code == 202, r.text
    return r.json()['incident_id']


@pytest.fixture
def pair(environment):  # noqa: F811
    client, app, source, registry = environment
    worker = Worker(app.state.store, registry)
    ids = [upload(client, source, end) for end in 'SR']
    while worker.once():
        pass
    return client, worker, ids


def confirm(client, a, b, **over):
    return client.post(f'/api/incidents/{a}/pairing',
                       json={'revision': 1, 'other_id': b, 'other_revision': 1, **over})


def test_separate_deliveries_are_proposed_paired_and_located_two_ended(pair):
    client, worker, (s, r) = pair
    before = client.get('/api/incidents').json()['coverage']
    assert before == {'analysed': 2, 'two_ended': 0}
    got = client.get(f'/api/incidents/{s}/pairing').json()
    assert got['status'] == 'unique', got
    assert [c['incident_id'] for c in got['candidates']] == [r]
    assert client.get(f'/api/incidents/{s}').json()['number'] == 1, 'a proposal must change nothing'

    assert confirm(client, s, r).status_code == 202
    assert worker.once()
    row = client.get(f'/api/incidents/{s}').json()
    assert row['state'] == 'needs_review'
    far = f'paired-{r[:8]}/R/event.cfg'
    assert row['metadata']['assignments'][far] == {'end': 'R', 'role': 'primary'}
    done = client.post(f'/api/incidents/{s}/review', json={
        'revision': 2, 'line_id': 'SYNTHETIC-DEMO', 'assignments': row['metadata']['assignments']})
    assert done.status_code == 202, done.text
    assert worker.once()
    row = client.get(f'/api/incidents/{s}').json()
    assert set(row['result']['used']) == {'S', 'R'} and 'E5' in row['result']['location_text']
    assert abs(float(row['result']['location_text'].split(' km')[0]) - 42) < .5
    assert client.get('/api/incidents').json()['coverage'] == {'analysed': 1, 'two_ended': 1}

    other = client.get(f'/api/incidents/{r}/pairing').json()
    assert other['merged_into'] == s
    assert client.post(f'/api/incidents/{r}/reanalyse?revision=1').status_code == 409
    assert confirm(client, s, r, revision=2).status_code == 400


def test_separating_restores_both_incidents(pair):
    client, worker, (s, r) = pair
    confirm(client, s, r)
    worker.once()
    out = client.delete(f'/api/incidents/{s}/pairing/{r}?revision=2')
    assert out.status_code == 202, out.text
    assert worker.once()
    row = client.get(f'/api/incidents/{s}').json()
    assert {f['name'] for f in row['files']} == {'S/event.cfg', 'S/event.dat'}
    assert set(row['metadata']['assignments']) == {'S/event.cfg'}
    assert client.get(f'/api/incidents/{r}/pairing').json()['merged_into'] is None
    assert client.get(f'/api/incidents/{s}/pairing').json()['status'] == 'unique'


def test_stale_and_unsupported_pairs_are_refused(pair):
    client, worker, (s, r) = pair
    assert confirm(client, s, r, revision=2).status_code == 409
    assert confirm(client, s, r, other_revision=9).status_code == 409
    assert confirm(client, s, 'f' * 32).status_code == 400
    assert confirm(client, s, s).status_code == 400
    assert client.get(f'/api/incidents/{s}').json()['number'] == 1


def test_a_record_declared_at_the_wrong_end_is_not_proposed(environment):  # noqa: F811
    client, app, source, registry = environment
    worker = Worker(app.state.store, registry)
    a = upload(client, source, 'S')
    upload(client, source, 'R', assignments={'R/event.cfg': {'end': 'S', 'role': 'primary'}})
    while worker.once():
        pass
    got = client.get(f'/api/incidents/{a}/pairing').json()
    assert (got['status'], got['candidates'], got['rejected']) == ('none', [], 1)
