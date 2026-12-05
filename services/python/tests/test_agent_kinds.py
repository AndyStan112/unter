"""The agent's two report kinds, without a database: endpoints pick rows by kind, runs build the right report."""
import os
os.environ.setdefault('SERVICE_USERNAME', 'test-service')
os.environ.setdefault('SERVICE_PASSWORD', 'test-password')
import json
import uuid
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from starlette.testclient import TestClient
from unter import agent, report, rider_report
from unter.agent import Schedule, store_report
from unter.auth import basic_header

AUTH = {'Authorization': basic_header()}
RIDER_REPORT = {'kind': 'riders', 'window': {'from': '2026-11-28T12:00:00Z', 'to': '2026-12-05T12:00:00Z', 'days': 7.0},
                'summary': 'All quiet.', 'warnings': [], 'explained_by': 'template', 'model': None}


class FakeDb:
    """Answers every SELECT with the given rows and records each statement."""
    def __init__(self, rows=()):
        self.rows, self.log = list(rows), []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=()):
        self.log.append((' '.join(sql.split()), params))
        rows = self.rows if sql.lstrip().startswith('SELECT') else []
        return type('Cursor', (), {'fetchall': lambda _: rows, 'fetchone': lambda _: rows[0] if rows else None})()

    def commit(self):
        pass


@pytest.fixture
def db(monkeypatch):
    fake = FakeDb([{'id': 2, 'kind': 'riders', 'cron': '0 8 * * 1', 'timezone': 'Europe/Bucharest', 'enabled': False,
                    'next_at': '2026-12-07T06:00:00Z', 'window_hours': 24, 'window_days': 7, 'recipients': []}])
    monkeypatch.setattr(agent, 'connect', lambda: fake)
    return fake


def test_schedule_endpoints_pick_the_row_of_the_kind(db):
    client = TestClient(agent.app)
    assert client.get('/schedule?kind=riders', headers=AUTH).json()['kind'] == 'riders'
    assert db.log[-1][1] == ('riders',)
    client.get('/schedule', headers=AUTH)
    assert db.log[-1][1] == ('zones',), 'no kind means zones, for older clients'
    body = {'cron': '0 8 * * 1', 'timezone': 'Europe/Bucharest', 'enabled': True, 'window_days': 30}
    assert client.put('/schedule?kind=riders', json=body, headers=AUTH).status_code == 200
    (schedule, s_params), (settings, r_params) = db.log[-3:-1]
    assert schedule.startswith('UPDATE schedule') and s_params[2] is True and s_params[-1] == 'riders'
    assert settings.startswith('UPDATE report_settings') and r_params == (None, 30, None, 'riders')


@pytest.mark.parametrize('method, path', [('GET', '/schedule?kind=drivers'), ('GET', '/reports?kind=x'),
                                          ('POST', '/run?kind=all'), ('PUT', '/schedule?kind=')])
def test_unknown_kinds_are_refused_before_the_database(db, method, path):
    response = TestClient(agent.app).request(method, path, headers=AUTH, json={'cron': '0 * * * *'})
    assert response.status_code == 422 and db.log == []


def test_reports_are_listed_by_kind(db):
    client = TestClient(agent.app)
    client.get('/reports?kind=riders', headers=AUTH)
    assert 'WHERE r.kind = %s' in db.log[-1][0] and db.log[-1][1] == ('riders',)
    client.get('/reports', headers=AUTH)
    assert db.log[-1][1] == ('zones',), 'the current dashboard sees zone reports only'


@pytest.mark.parametrize('days', [0, 94, -1])
def test_window_days_are_bounded(days):
    with pytest.raises(ValidationError):
        Schedule(window_days=days)
    assert Schedule(window_days=93).window_days == 93 and Schedule().window_days is None


async def test_each_kind_builds_its_own_report(monkeypatch):
    calls = []
    async def zones(mode, model, window_hours):
        calls.append(('zones', window_hours))
    async def riders(mode, model, window_days):
        calls.append(('riders', window_days))
    monkeypatch.setattr(report, 'build', zones)
    monkeypatch.setattr(rider_report, 'build', riders)
    settings = {'window_hours': 12, 'window_days': 30}
    for kind, module in (('zones', report), ('riders', rider_report)):
        found, job = agent.builder(kind, settings)
        await job
        assert found is module
    assert calls == [('zones', 12), ('riders', 30)], 'each kind reads its own window setting'


def test_a_rider_report_and_its_event_record_the_kind():
    db, run_id = FakeDb(), uuid.uuid4()
    report_id = store_report(db, run_id, 'manual', RIDER_REPORT, [])
    (insert_report, params), (insert_event, event_params) = db.log
    assert insert_report.startswith('INSERT INTO reports') and params[0] == report_id and params[-1] == 'riders'
    data = json.loads(event_params[2])
    assert event_params[1] == 'report.ready' and data['kind'] == 'riders' and data['warnings'] == []


def test_zone_events_say_zones_without_changing_the_report():
    data = report.ready_event('r', 'u', 'schedule', {'summary': 's', 'proposals': []}, [])
    assert data['kind'] == 'zones' and data['proposals'] == []


def test_a_rider_report_has_no_proposals_to_decide(monkeypatch):
    fake = FakeDb([{'report': RIDER_REPORT}])
    monkeypatch.setattr(agent, 'connect', lambda: fake)
    claim = agent.DecisionClaim(report_id=uuid.uuid4(), proposal_id='Iosefin:surge', decision='approved')
    with pytest.raises(HTTPException) as refused:
        agent.claim_decision(claim)
    assert refused.value.status_code == 404
    assert not any(sql.startswith('INSERT') for sql, _ in fake.log)
