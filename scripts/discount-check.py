#!/usr/bin/env python3
"""Check core's rider discount job (docs/rider-discount-plan.md, step 2) against the running stack.

The core API can't create old trips, so this check prepares riders' history with SQL in the core
database, then runs the job through POST /discounts/run and checks the grants it made: win-back and
loyalty boundaries, the cooldown, the active-grant rule, idempotent and concurrent runs, the budget
(never exceeded, a smaller grant still fits, a blocked rider is granted later) and a disabled policy.
Then it books real rides through the API (step 3): the fare estimate, the price fixed on acceptance,
the driver paid the whole fare, a cancelled ride giving its use back, the last use, the larger of two
discounts and the per-trip cap. Last, it checks GET /stats/riders and GET /stats/discounts (step 4) by
the change a known scenario makes to them, so other riders on the stack don't matter, and that the MCP
rider tools (step 5) return the same numbers from inside the MCP container, and that the worker turns a
grant into a push for that rider only (step 8). It changes the discount
policy while it runs and restores it at the end.

Writes test rows straight into core. Run it only on a disposable test stack, never on a shared one.
"""
import os
import random
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
import json
import statistics
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT/'.env')
BASE = os.getenv('UNTER_URL', 'http://localhost:5180').rstrip('/') + '/api'
TZ = "'Europe/Bucharest'"
MONTH = f"date_trunc('month', now() AT TIME ZONE {TZ})"
MONTH_START = f"({MONTH} AT TIME ZONE {TZ})"
LAST_MONTH_MID = f"({MONTH_START} - interval '15 days')"  # every month has at least 28 days
TAG = uuid.uuid4().hex[:8]

MCP_CHECK = """
import asyncio, json
from fastmcp import Client
from unter.mcp_server import mcp

async def main():
    async with Client(mcp) as client:
        async def call(tool, **args):
            return json.loads((await client.call_tool(tool, args)).content[0].text)
        too_long = await client.call_tool('rider_snapshot', {'start': '2020-01-01T00:00:00Z'}, raise_on_error=False)
        assert too_long.is_error and '93 days' in too_long.content[0].text
        print(json.dumps({'snapshot': await call('rider_snapshot', start=START), 'budget': await call('discount_budget'),
                          'activity': await call('discount_activity', start=START), 'cohorts': await call('rider_cohorts'),
                          'policy': await call('discount_policy')}))

asyncio.run(main())
"""

# Inside the worker: the grant events core published, and the push each one queues. The subscriptions
# are added in a transaction that is rolled back, so the sender never tries to deliver them.
PUSH_CHECK = """
import json, time, uuid
from unter import push
from unter.common import connect

riders = RIDERS
with connect() as db:
    for _ in range(60):
        rows = db.execute(\"\"\"SELECT id, kind, payload FROM activity WHERE kind = 'rider.discount_granted'
            AND payload->'discount'->>'rider_id' = ANY(%s)\"\"\", (list(riders.values()),)).fetchall()
        if len(rows) == len(riders):
            break
        db.rollback()
        time.sleep(0.5)
    out = {}
    for row in rows:
        rider = row['payload']['discount']['rider_id']
        for role, profile in (('passenger', rider), ('driver', rider), ('passenger', str(uuid.uuid4()))):
            db.execute('INSERT INTO push_subscriptions(id,endpoint,subscription,role,profile_id) VALUES (%s,%s,%s::jsonb,%s,%s)',
                       (uuid.uuid4(), 'https://fcm.googleapis.com/check-' + uuid.uuid4().hex, '{}', role, profile))
        push.enqueue(db, {'id': row['id'], 'kind': row['kind'], 'data': row['payload']})
        sent = db.execute(\"\"\"SELECT s.role, s.profile_id::text AS profile, d.payload, d.expires_at - now() AS left
            FROM push_deliveries d JOIN push_subscriptions s ON s.id = d.subscription_id WHERE d.event_id = %s\"\"\",
            (row['id'],)).fetchall()
        out[rider] = [{'role': x['role'], 'profile': x['profile'], 'payload': x['payload'],
                       'hours': x['left'].total_seconds() / 3600} for x in sent]
    db.rollback()
print(json.dumps(out))
"""

api = httpx.Client(base_url=BASE, timeout=30, auth=(os.environ['ADMIN_USERNAME'], os.environ['ADMIN_PASSWORD']),
                   headers={'X-Unter-Request': '1'})


def call(method, path, body=None, expect=(200, 201)):
    response = api.request(method, path, json=body)
    assert response.status_code in expect, f'{method} {path}: {response.status_code} {response.text[:300]}'
    return response.json() if response.content else None


def sql(statement):
    result = subprocess.run(['docker', 'compose', 'exec', '-T', 'postgres', 'psql', '-At', '-U', 'unter', '-d', 'core',
                             '-v', 'ON_ERROR_STOP=1'], input=statement, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr[-500:]
    return result.stdout.strip()


def rider(name):
    return call('POST', '/riders', {'name': f'discount-check {TAG} {name}'})['id']


def usage(rider_id, trips, inactive):
    """Sets the rider's usage summary as if their last trip completed `inactive` ago (an SQL interval)."""
    sql(f"UPDATE riders SET completed_trips={trips}, last_completed_at=now()-interval '{inactive}' WHERE id='{rider_id}'")


def trip(rider_id, completed_at, price, fare_before=None, discount=0, discount_id=None, status='COMPLETED'):
    fare = 'NULL' if fare_before is None else fare_before
    grant = 'NULL' if discount_id is None else f"'{discount_id}'"
    sql(f"""INSERT INTO trips(id,rider_id,zone,pickup_lat,pickup_lon,dropoff_lat,dropoff_lon,status,price,
                              fare_before_discount,discount_amount,discount_id,requested_at,completed_at)
            VALUES (gen_random_uuid(),'{rider_id}','Centru',45.75,21.22,45.76,21.24,'{status}',{price},{fare},{discount},{grant},
                    {completed_at} - interval '20 minutes',{completed_at})""")


def old_grant(rider_id, kind, created_ago, ends_ago='1 day', period=None):
    """A grant made `created_ago` (an SQL interval) and ended `ends_ago`, or active when ends_ago is None."""
    grant_id = str(uuid.uuid4())
    ends = "now() + interval '10 days'" if ends_ago is None else f"now() - interval '{ends_ago}'"
    tier, period_sql = ('1', period) if kind == 'loyalty' else ('NULL', 'NULL')
    sql(f"""INSERT INTO rider_discounts(id,rider_id,kind,tier,percent,max_discount,max_trips,starts_at,ends_at,budget_month,
                                        period,policy_id,basis,created_at)
            VALUES ('{grant_id}','{rider_id}','{kind}',{tier},15,10,2,now()-interval '{created_ago}',{ends},
                    date_trunc('month', (now()-interval '{created_ago}') AT TIME ZONE {TZ})::date,{period_sql},(SELECT max(id) FROM discount_policy),'{{}}',
                    now()-interval '{created_ago}')""")
    return grant_id


def grants(*riders):
    """{rider_id: [grant, ...]} for these riders, made by the job (not the fixtures above)."""
    ids = ','.join(f"'{r}'" for r in riders)
    rows = sql(f"""SELECT rider_id, kind, coalesce(tier::text,''), percent, max_discount, max_trips,
                          extract(epoch FROM ends_at - starts_at)::bigint, coalesce(period::text,''), budget_month,
                          ends_at = ({MONTH} + interval '1 month') AT TIME ZONE {TZ}, basis->>'spend',
                          budget_month = {MONTH}::date
                   FROM rider_discounts WHERE rider_id IN ({ids}) AND basis <> '{{}}' ORDER BY created_at""")
    found = {r: [] for r in riders}
    for line in filter(None, rows.splitlines()):
        rid, kind, tier, percent, cap, trips, seconds, period, budget_month, ends_next_month, spend, this_month = line.split('|')
        found[rid].append({'kind': kind, 'tier': int(tier) if tier else None, 'percent': Decimal(percent), 'cap': Decimal(cap),
                           'trips': int(trips), 'seconds': int(seconds), 'period': period or None,
                           'ends_next_month': ends_next_month == 't', 'spend': spend, 'this_month': this_month == 't'})
    return found


def active_grant(rider_id, percent, cap, trips):
    """An active win-back grant with these terms, made directly (not by the job)."""
    grant_id = str(uuid.uuid4())
    sql(f"""INSERT INTO rider_discounts(id,rider_id,kind,percent,max_discount,max_trips,starts_at,ends_at,budget_month,policy_id,basis)
            VALUES ('{grant_id}','{rider_id}','winback',{percent},{cap},{trips},now()-interval '1 minute',now()+interval '1 day',
                    {MONTH}::date,(SELECT max(id) FROM discount_policy),'{{}}')""")
    return grant_id


def off(fare, percent, cap):
    fare = Decimal(str(fare))
    return min((fare * percent / 100).quantize(Decimal('0.01'), ROUND_HALF_UP), Decimal(cap), fare)


def ride(rider_id, driver_id, finish):
    """Books a ride from where the driver waits, accepts it and completes or cancels it. (accepted, final) trips."""
    pickup = {'lat': 45.75 + random.uniform(-0.004, 0.004), 'lon': 21.22 + random.uniform(-0.004, 0.004)}
    call('POST', f'/drivers/{driver_id}/location', pickup, expect=(204,))
    call('POST', f'/drivers/{driver_id}/online')
    trip = call('POST', '/trips', {'rider_id': rider_id, 'pickup': pickup, 'dropoff': {'lat': 45.758, 'lon': 21.24}})
    offer = None
    for _ in range(50):
        offer = call('GET', f'/drivers/{driver_id}/offer', expect=(200, 204))
        if offer:
            break
        time.sleep(.2)
    assert offer and offer['trip']['id'] == trip['id'], f'the driver got no offer for {trip["id"]}'
    accepted = call('POST', f"/offers/{offer['offer']['id']}/accept", {'driver_id': driver_id})['trip']
    if finish == 'cancel':
        return accepted, call('POST', f"/trips/{trip['id']}/cancel", {'rider_id': rider_id})
    call('POST', f"/trips/{trip['id']}/pickup", {'driver_id': driver_id})
    return accepted, call('POST', f"/trips/{trip['id']}/complete", {'driver_id': driver_id})


def left(rider_id):
    return [(d['id'], d['trips_left']) for d in call('GET', f'/riders/{rider_id}/discounts')]


def delta(after, before):
    """after - before for every number in two equal-shaped stats results (Decimal for money)."""
    if isinstance(after, dict):
        before = before or {}
        return {k: delta(after[k], before.get(k)) for k in after
                if isinstance(after[k], (dict, int, float)) and not isinstance(after[k], bool)}
    return Decimal(str(after)) - Decimal(str(before or 0))


def window_start():
    return (datetime.now(timezone.utc) - timedelta(days=90)).strftime('%Y-%m-%dT%H:%M:%SZ')


def run(times=1):
    with ThreadPoolExecutor(times) as pool:
        return list(pool.map(lambda _: call('POST', '/discounts/run'), range(times)))


def main():
    original = call('GET', '/discount-policy')
    try:
        # --- The policy endpoint refuses bad values and versions good ones.
        for bad in ({'tier2_spend_ron': original['tier1_spend_ron']}, {'winback_percent': 60}, {'tier1_max_ron': 1.005},
                    {'winback_max_days': original['winback_inactive_days']}, {'loyalty_trips': 0}, {'enabled': None}):
            call('PUT', '/discount-policy', original | bad, expect=(400,))
        policy = call('PUT', '/discount-policy', original | {'monthly_budget_ron': 1000000})
        assert policy['id'] > original['id'] and call('GET', '/discount-policy') == policy
        defaults = (policy['winback_percent'], policy['winback_max_ron'], policy['tier1_max_ron'], policy['tier2_max_ron'])
        assert [Decimal(str(v)) for v in defaults] == [15, 10, 3, 10], f'unexpected default policy {policy}'
        print('PASS: discount policy validation and versioning')

        # --- Win-back boundaries, cooldown and the active-grant rule.
        r = {name: rider(name) for name in ('wb_ok', 'wb_29d', 'wb_89d', 'wb_91d', 'wb_2trips', 'wb_cooling', 'wb_cooled',
                                            'wb_active', 'ly_149', 'ly_150', 'ly_299', 'ly_300', 'ly_prediscount',
                                            'ly_edge_in', 'ly_edge_out', 'ly_cancelled')}
        usage(r['wb_ok'], 3, '30 days 1 hour')
        usage(r['wb_29d'], 3, '29 days 23 hours')
        usage(r['wb_89d'], 3, '89 days')
        usage(r['wb_91d'], 3, '91 days')
        usage(r['wb_2trips'], 2, '40 days')
        for name in ('wb_cooling', 'wb_cooled', 'wb_active'):
            usage(r[name], 5, '40 days')
        old_grant(r['wb_cooling'], 'winback', '10 days')
        old_grant(r['wb_cooled'], 'winback', '100 days')
        old_grant(r['wb_active'], 'loyalty', '1 day', ends_ago=None, period=f'{MONTH}::date')

        # --- Loyalty: last Bucharest month's spend before discounts.
        trip(r['ly_149'], LAST_MONTH_MID, 149.99)
        trip(r['ly_150'], LAST_MONTH_MID, 150)
        trip(r['ly_299'], LAST_MONTH_MID, 299.99)
        trip(r['ly_300'], LAST_MONTH_MID, 300)
        paid_by_platform = old_grant(r['ly_prediscount'], 'winback', '200 days')
        trip(r['ly_prediscount'], LAST_MONTH_MID, 140, fare_before=160, discount=20, discount_id=paid_by_platform)
        trip(r['ly_edge_in'], LAST_MONTH_MID, 100)
        trip(r['ly_edge_in'], f"{MONTH_START} - interval '1 second'", 60)
        trip(r['ly_edge_out'], LAST_MONTH_MID, 100)
        trip(r['ly_edge_out'], MONTH_START, 60)
        trip(r['ly_cancelled'], LAST_MONTH_MID, 400, status='CANCELLED')

        first = run()[0]
        assert first['enabled'] and {k['kind'] for k in first['runs']} == {'winback', 'loyalty'}, first
        made = grants(*r.values())
        expect = {'wb_ok': 'winback', 'wb_89d': 'winback', 'wb_cooled': 'winback',
                  'ly_150': 1, 'ly_299': 1, 'ly_300': 2, 'ly_prediscount': 1, 'ly_edge_in': 1}
        for name, rid in r.items():
            got = made[rid]
            if name not in expect:
                assert got == [], f'{name} should get nothing, got {got}'
                continue
            assert len(got) == 1, f'{name}: {got}'
            g = got[0]
            assert g['this_month'], f'{name} must count against this month: {g}'
            if expect[name] == 'winback':
                assert (g['kind'], g['percent'], g['cap'], g['trips'], g['seconds']) == ('winback', 15, 10, 2, 14*86400), f'{name}: {g}'
            else:
                assert g['kind'] == 'loyalty' and g['tier'] == expect[name] and g['ends_next_month'] and g['trips'] == 10, f'{name}: {g}'
                assert (g['percent'], g['cap']) == ((5, 3) if expect[name] == 1 else (10, 10)), f'{name}: {g}'
        assert Decimal(made[r['ly_prediscount']][0]['spend']) == 160, 'spend must be counted before discounts'
        print('PASS: win-back boundaries (30/90 days, 3 trips), cooldown, active grant; loyalty tiers at 150/300 RON, '
              'spend before discounts, Bucharest month edges, cancelled trips ignored')

        # --- Step 8: each grant reaches the worker and queues a push for its rider only.
        checked = {'wb_ok': r['wb_ok'], 'ly_300': r['ly_300']}
        result = subprocess.run(['docker', 'compose', 'exec', '-T', 'worker', 'python', '-'], text=True, capture_output=True,
                                input=PUSH_CHECK.replace('RIDERS', repr(checked)))
        assert result.returncode == 0, result.stderr[-800:]
        pushed = json.loads(result.stdout.strip().splitlines()[-1])
        assert set(pushed) == set(checked.values()), f'grant events missing in the worker: {pushed}'
        for name, rid in checked.items():
            sent, = pushed[rid]
            assert (sent['role'], sent['profile']) == ('passenger', rid), f'{name}: {sent}'
            payload = sent['payload']
            assert payload['url'] == '/ride/passenger' and 0 < sent['hours'] <= 24.02, f'{name}: {sent}'
            assert name != 'wb_ok' or sent['hours'] > 23.9, f'a 14-day grant expires after a day: {sent}'
            title = 'You have 15% off your next 2 rides' if name == 'wb_ok' else 'Thanks for riding: 10% off this month'
            assert payload['title'] == title and 'Up to 10.00 RON off' in payload['body'], f'{name}: {payload}'
        print('PASS: grant events reach the worker and queue a 24-hour push for the rider only')

        # --- Runs are idempotent, also concurrently, and every grant has exactly one event.
        run(3)
        assert grants(*r.values()) == made, 'a repeated run must not make new grants'
        ids = ','.join(f"'{x}'" for x in r.values())
        events = sql(f"SELECT count(*) FROM outbox WHERE kind='rider.discount_granted' AND payload->'discount'->>'rider_id' IN ({ids})")
        assert int(events) == len(expect), f'{events} events for {len(expect)} grants'
        tiers = sql(f"""SELECT payload->'discount'->>'kind', coalesce(payload->'discount'->>'tier', 'null') FROM outbox
                        WHERE kind='rider.discount_granted' AND payload->'discount'->>'rider_id' IN ({ids})""")
        assert {tuple(line.split('|')) for line in tiers.splitlines()} == {('winback', 'null'), ('loyalty', '1'), ('loyalty', '2')}, tiers
        log = sql("SELECT bool_and(qualified = granted + blocked_by_budget + skipped_active + skipped_cooldown) FROM discount_runs")
        assert log == 't'
        print('PASS: repeated and concurrent runs grant nothing twice; one rider.discount_granted event per grant')

        # --- Budget: never exceeded, a smaller grant still fits, a blocked rider is granted later.
        reserved = Decimal(str(run()[0]['budget']['reserved']))
        call('PUT', '/discount-policy', policy | {'monthly_budget_ron': str(reserved + 250)})
        b = {name: rider(name) for name in ('t2_500', 't2_400', 't2_350', 't1_200')}
        for name, spend in (('t2_500', 500), ('t2_400', 400), ('t2_350', 350), ('t1_200', 200)):
            trip(b[name], LAST_MONTH_MID, spend)
        results = run(4)
        made = grants(*b.values())
        assert [len(made[b[n]]) for n in ('t2_500', 't2_400', 't2_350', 't1_200')] == [1, 1, 0, 1], made
        final = run()[0]
        assert Decimal(str(final['budget']['remaining'])) == 20, final['budget']
        assert Decimal(str(final['budget']['reserved'])) <= Decimal(str(final['budget']['budget']))
        assert next(k for k in final['runs'] if k['kind'] == 'loyalty')['blocked_by_budget'] >= 1, final
        assert all(Decimal(str(x['budget']['reserved'])) <= Decimal(str(x['budget']['budget'])) for x in results)
        call('PUT', '/discount-policy', policy)
        run()
        assert len(grants(b['t2_350'])[b['t2_350']]) == 1, 'a rider blocked by the budget is granted once it fits'
        print('PASS: the budget is never exceeded (4 concurrent runs), smaller grants still fit, blocked riders are granted later')

        # --- A disabled policy grants nothing and logs nothing.
        late = rider('disabled')
        usage(late, 4, '45 days')
        call('PUT', '/discount-policy', policy | {'enabled': False})
        runs_before = sql('SELECT count(*) FROM discount_runs')
        disabled = run()[0]
        assert not disabled['enabled'] and disabled['runs'] == [] and grants(late)[late] == []
        assert sql('SELECT count(*) FROM discount_runs') == runs_before
        call('PUT', '/discount-policy', policy)
        run()
        assert len(grants(late)[late]) == 1
        print('PASS: a disabled policy grants nothing; enabling it again grants')

        # --- Step 3: discounts on real rides.
        rider_id, driver_id = rider('rides'), call('POST', '/drivers', {'name': f'discount-check {TAG} driver'})['id']
        usage(rider_id, 3, '40 days')
        run()
        [(grant_id, trips_left)] = left(rider_id)
        assert trips_left == 2
        journey = {'pickup': {'lat': 45.75, 'lon': 21.22}, 'dropoff': {'lat': 45.758, 'lon': 21.24}}
        plain = call('POST', '/ride-plan', journey)
        assert plain['discount'] is None and plain['fare'] == plain['fare_before_discount'] and Decimal(str(plain['discount_amount'])) == 0
        plan = call('POST', '/ride-plan', journey | {'rider_id': rider_id})
        expected = off(plan['fare_before_discount'], 15, 10)
        assert plan['discount']['id'] == grant_id and plan['discount']['kind'] == 'winback' and expected > 0, plan
        assert Decimal(str(plan['discount_amount'])) == expected
        assert Decimal(str(plan['fare'])) == Decimal(str(plan['fare_before_discount'])) - expected
        call('POST', '/ride-plan', journey | {'rider_id': str(uuid.uuid4())}, expect=(400,))
        call('GET', f'/riders/{uuid.uuid4()}/discounts', expect=(404,))

        fares = Decimal(str(call('GET', f'/drivers/{driver_id}/earnings')['fares']))
        accepted, done = ride(rider_id, driver_id, 'complete')
        before = Decimal(str(accepted['fare_before_discount']))
        assert accepted['discount_id'] == grant_id and Decimal(str(accepted['discount_amount'])) == off(before, 15, 10), accepted
        assert Decimal(str(accepted['price'])) == before - Decimal(str(accepted['discount_amount']))
        assert done['price'] == accepted['price'] and done['discount_id'] == grant_id
        earned = call('GET', f'/drivers/{driver_id}/earnings')
        net = Decimal(str(accepted['price']))
        commission = (net * Decimal('0.10')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        assert Decimal(str(earned['fares'])) == fares + net - commission
        assert left(rider_id) == [(grant_id, 1)]

        accepted, cancelled = ride(rider_id, driver_id, 'cancel')
        assert accepted['discount_id'] == grant_id and cancelled['status'] == 'CANCELLED'
        assert left(rider_id) == [(grant_id, 1)], 'a cancelled ride gives its use back'
        ride(rider_id, driver_id, 'complete')
        assert left(rider_id) == [], 'no uses left'
        accepted, _ = ride(rider_id, driver_id, 'complete')
        assert accepted['discount_id'] is None and Decimal(str(accepted['discount_amount'])) == 0
        assert accepted['price'] == accepted['fare_before_discount']

        # Two grants: 50 % capped at 1 RON loses to 10 % (more than 1 RON on these fares).
        other = rider('two grants')
        capped, better = active_grant(other, 50, 1, 5), active_grant(other, 10, 10, 5)
        accepted, _ = ride(other, driver_id, 'complete')
        fare = Decimal(str(accepted['fare_before_discount']))
        assert off(fare, 10, 10) > 1, f'fare {fare} too small for this case'
        assert accepted['discount_id'] == better and Decimal(str(accepted['discount_amount'])) == off(fare, 10, 10), accepted
        sql(f"UPDATE rider_discounts SET ends_at=now() WHERE id='{better}'")  # end the better one: the capped one is left
        accepted, _ = ride(other, driver_id, 'complete')
        assert accepted['discount_id'] == capped and Decimal(str(accepted['discount_amount'])) == 1, 'the cap limits the discount'
        call('POST', f'/drivers/{driver_id}/offline')
        print('PASS: ride plan with and without a rider, price fixed on acceptance, driver paid the whole fare, '
              'cancelled ride gives its use back, no discount after the last use, larger discount chosen, cap applied')

        # --- Step 4: GET /stats/riders, by the change a known scenario makes.
        current = call('GET', '/discount-policy')['id']  # every save made a new version
        before = call('GET', '/stats/riders')
        assert before['policy_id'] == current and before['thresholds']['at_risk_days'] == 21, before['thresholds']
        g = {name: rider(name) for name in ('never', 'active', 'at_risk', 'lapsed_ok', 'lapsed_few', 'gone')}
        usage(g['active'], 3, '5 days')
        usage(g['at_risk'], 3, '25 days')
        usage(g['lapsed_ok'], 3, '40 days')
        usage(g['lapsed_few'], 1, '40 days')
        usage(g['gone'], 5, '120 days')
        sp = {name: rider(name) for name in ('s100', 's130', 's200', 's250', 's400')}
        for name, amount in (('s100', 100), ('s130', 130), ('s200', 200), ('s250', 250), ('s400', 400)):
            trip(sp[name], LAST_MONTH_MID, amount)
        trip(sp['s200'], 'now()', 160)
        trip(sp['s400'], 'now()', 50)
        after = call('GET', '/stats/riders')
        d = delta(after, before)
        # The spend riders' trips were inserted directly, so their usage summary says they never rode.
        assert d['riders'] == {'total': 11, 'new_30d': 11, 'never_rode': 6, 'active': 1, 'at_risk': 1,
                               'lapsed_winback_eligible': 1, 'lapsed_too_few_trips': 1, 'gone': 1}, d['riders']
        assert sum(v for k, v in after['riders'].items() if k not in ('total', 'new_30d')) == after['riders']['total']
        assert d['last_month'] == {'rode': 5, 'below_tier1': 2, 'near_tier1': 1, 'tier1': 2, 'near_tier2': 1, 'tier2': 1,
                                   'total_spend': 1080, 'median_spend': d['last_month']['median_spend']}, d['last_month']
        assert d['this_month'] == {'rode': 2, 'below_tier1': 1, 'near_tier1': 0, 'tier1': 1, 'near_tier2': 0, 'tier2': 0,
                                   'total_spend': 210, 'median_spend': d['this_month']['median_spend']}, d['this_month']
        assert d['tier_retention'] == {'last_month_tiered': 3, 'riding_this_month': 2, 'requalified_so_far': 1}, d['tier_retention']
        spends = sql(f"""SELECT sum(coalesce(fare_before_discount, price)) FROM trips WHERE status='COMPLETED'
                         AND completed_at >= {MONTH_START} - interval '1 month' AND completed_at < {MONTH_START} GROUP BY rider_id""")
        median = statistics.median(Decimal(v) for v in spends.split())
        assert Decimal(str(after['last_month']['median_spend'])) == median.quantize(Decimal('0.01'), ROUND_HALF_UP), (after['last_month'], median)
        print('PASS: /stats/riders groups add up and move by the scenario; spend bands, near-tier counts, median and tier retention')

        # --- Step 4: GET /stats/discounts over the last 90 days, by the change a known scenario makes.
        path = f'/stats/discounts?from={window_start()}'
        before = call('GET', path)
        run()  # grants lapsed_ok (win-back), s200 and s250 (Tier 1), s400 (Tier 2)
        capped_rider = rider('capped')
        capped = active_grant(capped_rider, 50, 1, 5)
        capped_trip, _ = ride(capped_rider, driver_id, 'complete')
        loyal_trip, _ = ride(sp['s400'], driver_id, 'complete')
        call('POST', f'/drivers/{driver_id}/offline')
        assert loyal_trip['discount_id'] and Decimal(str(loyal_trip['discount_amount'])) == off(loyal_trip['fare_before_discount'], 10, 10)
        o = {name: rider(name) for name in ('came_back', 'never_used', 'used_up')}
        came_back = old_grant(o['came_back'], 'winback', '54 days', ends_ago='40 days')
        trip(o['came_back'], "now() - interval '45 days'", 17, fare_before=20, discount=3, discount_id=came_back)
        trip(o['came_back'], "now() - interval '35 days'", 20)
        old_grant(o['never_used'], 'winback', '54 days', ends_ago='40 days')
        used_up = old_grant(o['used_up'], 'winback', '15 days', ends_ago='1 day')
        for days in (10, 5):
            trip(o['used_up'], f"now() - interval '{days} days'", 17, fare_before=20, discount=3, discount_id=used_up)
        after = call('GET', path)
        d = delta(after, before)
        # The job's lapsed_ok grant, plus the four win-back fixtures made above (all inside the 90 days).
        assert d['granted'] == {'winback': 5, 'loyalty_tier1': 2, 'loyalty_tier2': 1}, d['granted']
        capped_fare, loyal_fare = Decimal(str(capped_trip['fare_before_discount'])), Decimal(str(loyal_trip['fare_before_discount']))
        loyal_off = Decimal(str(loyal_trip['discount_amount']))
        assert {k: d['trips']['winback'][k] for k in ('discounted_trips', 'fare_total', 'discount_total', 'cap_hits')} == \
               {'discounted_trips': 4, 'fare_total': capped_fare + 60, 'discount_total': 10, 'cap_hits': 1}, d['trips']['winback']
        assert {k: d['trips']['loyalty'][k] for k in ('discounted_trips', 'fare_total', 'discount_total', 'cap_hits')} == \
               {'discounted_trips': 1, 'fare_total': loyal_fare, 'discount_total': loyal_off, 'cap_hits': 0}, d['trips']['loyalty']
        w = after['trips']['winback']
        assert w['cap_hit_rate'] == round(w['cap_hits'] / w['discounted_trips'], 3)
        assert d['winback_outcome'] == {'ended': 3, 'used': 2, 'used_fully': 1, 'unused': 1, 'followed_up': 1, 'rode_again_30d': 1}, d['winback_outcome']
        # Spend counts against each grant's own budget month.
        months = dict(line.split('|') for line in sql(f"""SELECT id, budget_month FROM rider_discounts
                     WHERE id IN ('{came_back}','{used_up}','{capped}','{loyal_trip['discount_id']}')""").splitlines())
        spent = {'this_month': Decimal(0), 'last_month': Decimal(0)}
        for grant_id, amount in ((came_back, 3), (used_up, 6), (capped, 1), (loyal_trip['discount_id'], loyal_off)):
            for key in spent:
                if months[grant_id] == after['budget'][key]['month']:
                    spent[key] += Decimal(str(amount))
        assert {k: d['budget'][k]['spent'] for k in spent} == spent, (d['budget'], spent)
        now_budget = after['budget']['this_month']
        assert Decimal(str(now_budget['budget'])) == Decimal(str(policy['monthly_budget_ron']))
        assert Decimal(str(now_budget['remaining'])) == Decimal(str(now_budget['budget'])) - Decimal(str(now_budget['reserved']))
        assert Decimal(str(now_budget['reserved'])) == Decimal(str(run()[0]['budget']['reserved'])), 'same reservation as the job'
        assert now_budget['projected_spend'] is None or Decimal(str(now_budget['projected_spend'])) >= Decimal(str(now_budget['spent']))
        assert after['policy'] == {'id': current, 'changed_in_window': True}
        assert after['latest_run']['winback'] and after['latest_run']['loyalty'] and after['max_blocked_by_budget']['loyalty'] >= 1
        call('GET', f'/stats/discounts?from={(datetime.now(timezone.utc) - timedelta(days=100)).strftime("%Y-%m-%dT%H:%M:%SZ")}', expect=(400,))
        call('GET', '/stats/discounts?from=2030-01-01T00:00:00Z&to=2029-01-01T00:00:00Z', expect=(400,))
        # Totals only: no rider of this scenario appears in either result.
        text = json.dumps(after) + json.dumps(call('GET', '/stats/riders'))
        assert not [x for x in [*g.values(), *sp.values(), *o.values(), capped_rider] if x in text]
        print('PASS: /stats/discounts grants, discounted trips and cap hits by kind, win-back outcome and return rate, '
              'budget per grant month, policy, latest run; windows checked; totals only')

        # --- Step 5: the MCP rider tools, run inside the MCP container (READER login) against this core.
        start = window_start()
        result = subprocess.run(['docker', 'compose', 'exec', '-T', 'mcp', 'python', '-'], text=True, capture_output=True,
                                input=MCP_CHECK.replace('START', repr(start)))
        assert result.returncode == 0, result.stderr[-800:]
        mcp = json.loads(result.stdout.strip().splitlines()[-1])
        direct, riders, policy_now = call('GET', f'/stats/discounts?from={start}'), call('GET', '/stats/riders'), call('GET', '/discount-policy')
        snap = mcp['snapshot']
        assert snap['policy'] == mcp['policy'] == policy_now
        for got in (snap['riders'], mcp['cohorts']):
            assert {k: got[k] for k in ('riders', 'last_month', 'this_month', 'tier_retention')} ==                    {k: riders[k] for k in ('riders', 'last_month', 'this_month', 'tier_retention')}
        for got in (snap['discounts'], mcp['activity']):
            assert 'budget' not in got and got['from'] == direct['from']
            assert {k: got[k] for k in ('granted', 'trips', 'winback_outcome', 'max_blocked_by_budget')} ==                    {k: direct[k] for k in ('granted', 'trips', 'winback_outcome', 'max_blocked_by_budget')}
        assert snap['budget']['this_month']['reserved'] == mcp['budget']['this_month']['reserved'] == direct['budget']['this_month']['reserved']
        assert 89.9 < snap['window']['days'] <= 90
        print('PASS: MCP rider_snapshot, rider_cohorts, discount_activity, discount_budget and discount_policy match core; '
              'a window over 93 days is refused')
    finally:
        restored = call('PUT', '/discount-policy', original)
        assert {k: v for k, v in restored.items() if k not in ('id', 'created_at')} == \
               {k: v for k, v in original.items() if k not in ('id', 'created_at')}


if __name__ == '__main__':
    main()
