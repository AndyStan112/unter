#!/usr/bin/env python3
"""Rider report (rider-discount-plan.md, step 6) on a running fake-mode stack, through the gateway.

Checks the per-kind settings, a manual rider report run and what it stores, its report.ready event and
email delivery, that it has no proposals to decide, the dashboard's Discounts page and its policy and
budget reads and saves through the gateway, and that a zone slot and a rider slot due at the same minute
both run. Restores both schedules afterwards (a saved policy stays as a new, identical version).
"""
import asyncio
import os
import sys
from pathlib import Path
import httpx
from dotenv import load_dotenv
# The same checks the agent runs, to recompute the warnings (services/python isn't installed as a package).
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services' / 'python'))
from unter.analytics import rider_checks  # noqa: E402
load_dotenv()
SCHEDULE_FIELDS = ('cron', 'timezone', 'enabled', 'window_hours', 'window_days', 'recipients')


async def wait_for(check, what, tries=30):
    for _ in range(tries):
        if result := await check():
            return result
        await asyncio.sleep(2)
    raise AssertionError(what)


async def main():
    async with httpx.AsyncClient(base_url=os.getenv('UNTER_URL', 'http://localhost:5180'),
                                 auth=(os.environ['ADMIN_USERNAME'], os.environ['ADMIN_PASSWORD']),
                                 headers={'X-Unter-Request': '1'}, timeout=120) as client:
        zones = (await client.get('/api/schedule')).json()
        riders = (await client.get('/api/schedule', params={'kind': 'riders'})).json()
        assert zones['mode'] == 'fake', 'this check requires fake mode to avoid API spending'
        assert zones['kind'] == 'zones' and riders['kind'] == 'riders'
        try:
            await settings(client, zones)
            await manual_run(client)
            await discounts_page(client)
            await both_slots(client)
        finally:
            for kind, previous in (('zones', zones), ('riders', riders)):
                await client.put('/api/schedule', params={'kind': kind}, json={k: previous[k] for k in SCHEDULE_FIELDS})
    print('PASS: per-kind schedule and settings, rider report run (rider_snapshot, warnings recomputed, numbers from core), '
          'report.ready with kind riders, email delivery, no decisions, Discounts page policy and budget through the '
          'gateway, zone and rider slots due together both run')


async def settings(client, zones):
    riders = (await client.get('/api/schedule', params={'kind': 'riders'})).json()
    defaults = {'cron': '0 8 * * 1', 'timezone': 'Europe/Bucharest', 'enabled': False, 'window_days': 7, 'recipients': []}
    assert {k: riders[k] for k in defaults} == defaults, 'the riders row starts disabled, Mondays 08:00, 7 days, no recipients'
    for params, body in (({'kind': 'drivers'}, {}), ({'kind': 'riders'}, {'window_days': 94}),
                         ({'kind': 'riders'}, {'window_days': 0})):
        bad = await client.put('/api/schedule', params=params, json={'cron': '0 8 * * 1', 'timezone': 'UTC', **body})
        assert bad.status_code == 422, (params, body, bad.status_code)
    assert (await client.get('/api/schedule', params={'kind': 'drivers'})).status_code == 422
    saved = await client.put('/api/schedule', params={'kind': 'riders'}, json={
        'cron': '0 9 * * 1', 'timezone': 'Europe/Bucharest', 'enabled': False, 'window_days': 30,
        'recipients': ['Ops@Example.com']})
    assert saved.status_code == 200 and saved.json()['window_days'] == 30 and saved.json()['cron'] == '0 9 * * 1'
    assert saved.json()['recipients'] == ['ops@example.com']
    after = (await client.get('/api/schedule')).json()
    assert {k: after[k] for k in SCHEDULE_FIELDS} == {k: zones[k] for k in SCHEDULE_FIELDS}, 'the zone row was changed'


async def manual_run(client):
    await asyncio.sleep(31)  # the gap after earlier runs on this stack
    run = await client.post('/api/run', params={'kind': 'riders'})
    assert run.status_code == 200, f'Run HTTP status {run.status_code}: {run.text}'
    record = run.json()
    assert record['status'] == 'completed', f"rider run failed: {record.get('error')}"
    assert record['kind'] == 'riders' and record['tool_calls'] == ['rider_snapshot'] and record['source'] == 'manual'
    listed = (await client.get('/api/reports', params={'kind': 'riders'})).json()
    stored = [r for r in listed if r['run_id'] == record['id']]
    assert len(stored) == 1, 'a completed run stores exactly one report'
    assert all(r['run_id'] != record['id'] for r in (await client.get('/api/reports')).json()), \
        'the zone list (and the current dashboard) must not show rider reports'
    report, report_id = stored[0]['report'], stored[0]['id']
    assert report['kind'] == 'riders' and report['window']['days'] == 30 and 'proposals' not in report
    assert report['summary'] and report['summary'] in record['result'] and report['explained_by'] == 'template'
    # The numbers are core's; the warnings are exactly what the checks give for them.
    policy = (await client.get('/api/discount-policy')).json()
    cohorts = (await client.get('/api/stats/riders')).json()
    assert report['policy'] == policy and report['cohorts']['riders'] == cohorts['riders']
    assert report['budget']['this_month']['budget'] == policy['monthly_budget_ron']
    snapshot = {'window': report['window'], 'riders': report['cohorts'], 'discounts': report['discounts'],
                'budget': report['budget'], 'policy': report['policy']}
    assert report['warnings'] == rider_checks.warnings(snapshot)
    assert str(len(report['warnings'])) + ' warning(s)' in record['result']
    for key in ('rider_id', 'riderId', 'name', 'phone'):
        assert key not in str(report), f'a rider report holds totals only, found {key}'

    async def event():
        events = (await client.get('/api/activity')).json()
        return [e for e in events if e['kind'] == 'report.ready' and e['payload'].get('report_id') == report_id]
    ready, = await wait_for(event, 'report.ready did not reach the activity worker')
    payload = ready['payload']
    assert payload['kind'] == 'riders' and payload['recipients'] == ['ops@example.com'] and payload['source'] == 'manual'

    async def delivery():
        rows = (await client.get('/api/reports', params={'kind': 'riders'})).json()
        found = next(r for r in rows if r['id'] == report_id)
        return found if found['delivery'] else None
    async def delivered():
        row = await delivery()
        return row if row and row['delivery']['status'] in ('sent', 'not_configured') else None
    row = await wait_for(delivered, 'the mailer recorded no final outcome for the rider report')
    assert row['published'], row
    if row['delivery']['status'] == 'sent':  # with Mailpit (compose.dev.yaml)
        async with httpx.AsyncClient(timeout=5) as mailpit:
            found = (await mailpit.get('http://localhost:8025/api/v1/search', params={'query': 'to:ops@example.com'})).json()
        assert any(m['Subject'].startswith('Unter rider report') for m in found['messages']), 'rider email not in Mailpit'
    decided = await client.post(f'/api/reports/{report_id}/decisions', json={'proposal_id': 'Iosefin:surge', 'decision': 'approved'})
    assert decided.status_code == 404, 'a rider report has no proposals to decide'


async def discounts_page(client):
    """What the Discounts page does: read the policy and the budget, save a version, show core's refusals."""
    assert (await client.get('/discounts')).status_code == 200, 'the dashboard route is served'
    policy = (await client.get('/api/discount-policy')).json()
    stats = (await client.get('/api/stats/discounts')).json()
    assert {'budget', 'reserved', 'spent', 'remaining', 'projected_spend'} <= set(stats['budget']['this_month'])
    body = {k: v for k, v in policy.items() if k not in ('id', 'created_at')}
    bad = await client.put('/api/discount-policy', json=body | {'tier2_spend_ron': body['tier1_spend_ron']})
    assert bad.status_code == 400 and 'tier2_spend_ron' in bad.json()['message'], bad.text
    saved = await client.put('/api/discount-policy', json=body)
    assert saved.status_code == 200 and saved.json()['id'] > policy['id'], saved.text
    assert {k: v for k, v in saved.json().items() if k not in ('id', 'created_at')} == body
    assert (await client.get('/api/discount-policy')).json()['id'] == saved.json()['id']


async def both_slots(client):
    """Both kinds due every minute: the second waits out the 30-second gap instead of losing its slot."""
    baseline = {r['id'] for r in (await client.get('/api/runs')).json()}
    await asyncio.sleep(31)
    for kind in ('zones', 'riders'):
        current = (await client.get('/api/schedule', params={'kind': kind})).json()
        saved = await client.put('/api/schedule', params={'kind': kind},
                                 json={**{k: current[k] for k in SCHEDULE_FIELDS}, 'cron': '* * * * *', 'enabled': True})
        assert saved.status_code == 200

    async def runs():
        rows = [r for r in (await client.get('/api/runs')).json() if r['id'] not in baseline and r['source'] == 'schedule']
        done = {r['kind']: r for r in reversed(rows) if r['status'] != 'running'}
        return done if {'zones', 'riders'} <= set(done) else None
    done = await wait_for(runs, 'the scheduler did not run both kinds', tries=75)
    for kind, tool in (('zones', 'zone_snapshot'), ('riders', 'rider_snapshot')):
        assert done[kind]['status'] == 'completed', done[kind]['error']
        assert done[kind]['tool_calls'] == [tool]
    for kind in ('zones', 'riders'):
        current = (await client.get('/api/schedule', params={'kind': kind})).json()
        await client.put('/api/schedule', params={'kind': kind}, json={**{k: current[k] for k in SCHEDULE_FIELDS}, 'enabled': False})


asyncio.run(main())
