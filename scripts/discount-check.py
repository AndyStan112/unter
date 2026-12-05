#!/usr/bin/env python3
"""Check core's rider discount job (docs/rider-discount-plan.md, step 2) against the running stack.

The core API can't create old trips, so this check prepares riders' history with SQL in the core
database, then runs the job through POST /discounts/run and checks the grants it made: win-back and
loyalty boundaries, the cooldown, the active-grant rule, idempotent and concurrent runs, the budget
(never exceeded, a smaller grant still fits, a blocked rider is granted later) and a disabled policy.
It changes the discount policy while it runs and restores its values at the end.

Writes test rows straight into core. Run it only on a disposable test stack, never on a shared one.
"""
import os
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from decimal import Decimal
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
        off = run()[0]
        assert not off['enabled'] and off['runs'] == [] and grants(late)[late] == []
        assert sql('SELECT count(*) FROM discount_runs') == runs_before
        call('PUT', '/discount-policy', policy)
        run()
        assert len(grants(late)[late]) == 1
        print('PASS: a disabled policy grants nothing; enabling it again grants')
    finally:
        restored = call('PUT', '/discount-policy', original)
        assert {k: v for k, v in restored.items() if k not in ('id', 'created_at')} == \
               {k: v for k, v in original.items() if k not in ('id', 'created_at')}


if __name__ == '__main__':
    main()
