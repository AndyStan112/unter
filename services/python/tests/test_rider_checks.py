import copy
import pytest
from unter.analytics import rider_checks


def kind_trips(trips=0, hits=0):
    return {'discounted_trips': trips, 'fare_total': 20.0 * trips, 'discount_total': 2.0 * trips,
            'avg_discount': 2.0 if trips else None, 'discount_share': 0.1 if trips else None,
            'cap_hits': hits, 'cap_hit_rate': hits / trips if trips else None}


def kind_run(kind, blocked=0):
    return {'kind': kind, 'qualified': 5 + blocked, 'granted': 5, 'blocked_by_budget': blocked,
            'skipped_active': 0, 'skipped_cooldown': 0}


# A quiet month: every check stays below its limit.
QUIET = {
    'window': {'from': '2026-11-28T12:00:00Z', 'to': '2026-12-05T12:00:00Z', 'days': 7.0},
    'riders': {
        'as_of': '2026-12-05T12:00:00Z', 'policy_id': 3,
        'thresholds': {'at_risk_days': 21, 'inactive_days': 30, 'max_days': 90, 'min_trips': 3,
                       'tier1_spend_ron': 150.0, 'tier2_spend_ron': 300.0},
        'riders': {'total': 200, 'new_30d': 20, 'never_rode': 30, 'active': 100, 'at_risk': 20,
                   'lapsed_winback_eligible': 15, 'lapsed_too_few_trips': 10, 'gone': 25},
        'last_month': {'month': '2026-11-01', 'rode': 100, 'below_tier1': 70, 'near_tier1': 10, 'tier1': 20,
                       'near_tier2': 4, 'tier2': 10, 'total_spend': 12000.0, 'median_spend': 90.0},
        'this_month': {'month': '2026-12-01', 'rode': 40, 'below_tier1': 40, 'near_tier1': 0, 'tier1': 0,
                       'near_tier2': 0, 'tier2': 0, 'total_spend': 1500.0, 'median_spend': 30.0},
        'tier_retention': {'last_month_tiered': 30, 'riding_this_month': 20, 'requalified_so_far': 0}},
    'discounts': {
        'from': '2026-11-28T12:00:00Z', 'to': '2026-12-05T12:00:00Z', 'policy': {'id': 3, 'changed_in_window': False},
        'granted': {'winback': 6, 'loyalty_tier1': 20, 'loyalty_tier2': 10},
        'latest_run': {'ran_at': '2026-12-05T11:50:00Z', 'winback': kind_run('winback'), 'loyalty': kind_run('loyalty')},
        'max_blocked_by_budget': {'winback': 0, 'loyalty': 0},
        'trips': {'winback': kind_trips(10, 2), 'loyalty': kind_trips(40, 10)},
        'winback_outcome': {'ended': 25, 'used': 10, 'used_fully': 4, 'unused': 15, 'followed_up': 3, 'rode_again_30d': 2}},
    'budget': {
        'this_month': {'month': '2026-12-01', 'budget': 5000.0, 'reserved': 1500.0, 'spent': 300.0, 'remaining': 3500.0,
                       'projected_spend': 1860.0},
        'last_month': {'month': '2026-11-01', 'budget': 5000.0, 'reserved': 1200.0, 'spent': 1200.0, 'remaining': 3800.0,
                       'projected_spend': None}},
    'policy': {'id': 3, 'enabled': True, 'monthly_budget_ron': 5000.0, 'winback_percent': 15.0, 'winback_max_ron': 10.0,
               'tier1_percent': 5.0, 'tier1_max_ron': 3.0, 'tier2_percent': 10.0, 'tier2_max_ron': 10.0},
}


def snapshot(**paths):
    """QUIET with values replaced: snapshot(**{'budget.this_month.reserved': 4000})."""
    value = copy.deepcopy(QUIET)
    for path, new in paths.items():
        *parents, last = path.split('.')
        target = value
        for key in parents:
            target = target[key]
        target[last] = new
    return value


def ids(value):
    return [w['id'] for w in rider_checks.warnings(value)]


def test_a_quiet_month_has_no_warnings():
    assert rider_checks.warnings(QUIET) == []


@pytest.mark.parametrize('paths, expected', [
    # budget_pace: reserved >= 80 %, or projected >= 100 %
    ({'budget.this_month.reserved': 3999.99}, []),
    ({'budget.this_month.reserved': 4000.0}, ['budget_pace']),
    ({'budget.this_month.projected_spend': 4999.99}, []),
    ({'budget.this_month.projected_spend': 5000.0}, ['budget_pace']),
    ({'budget.this_month.projected_spend': None}, []),
    ({'budget.this_month.budget': 0.0, 'budget.this_month.reserved': 0.0}, []),
    # budget_blocking: the latest run blocked anyone
    ({'discounts.latest_run.loyalty': kind_run('loyalty', blocked=1)}, ['budget_blocking']),
    ({'discounts.latest_run': None}, []),
    ({'discounts.max_blocked_by_budget': {'winback': 4, 'loyalty': 0}}, []),  # earlier runs only
    # loose_thresholds: over 40 % of last month's riders tiered, with at least 20 riders
    ({'riders.last_month.tier1': 25, 'riders.last_month.tier2': 15}, []),
    ({'riders.last_month.tier1': 26, 'riders.last_month.tier2': 15}, ['loose_thresholds']),
    ({'riders.last_month.rode': 19, 'riders.last_month.tier1': 19, 'riders.last_month.tier2': 0}, []),
    ({'riders.last_month.rode': 20, 'riders.last_month.tier1': 9, 'riders.last_month.tier2': 0}, ['loose_thresholds']),
    # winback_unused: at least 20 ended and under 10 % used
    ({'discounts.winback_outcome.ended': 20, 'discounts.winback_outcome.used': 1}, ['winback_unused']),
    ({'discounts.winback_outcome.ended': 20, 'discounts.winback_outcome.used': 2}, []),
    ({'discounts.winback_outcome.ended': 19, 'discounts.winback_outcome.used': 0}, []),
    # cap_binding: over half the trips of a kind hit the cap, with at least 20 trips
    ({'discounts.trips.loyalty': kind_trips(40, 20)}, []),
    ({'discounts.trips.loyalty': kind_trips(40, 21)}, ['cap_binding']),
    ({'discounts.trips.winback': kind_trips(19, 19)}, []),
    ({'discounts.trips.winback': kind_trips(20, 11), 'discounts.trips.loyalty': kind_trips(40, 40)},
     ['cap_binding', 'cap_binding']),
    # reservation_slack: projected under 25 % of reserved while reserved >= 50 % of the budget
    ({'budget.this_month.reserved': 2500.0, 'budget.this_month.projected_spend': 624.99}, ['reservation_slack']),
    ({'budget.this_month.reserved': 2500.0, 'budget.this_month.projected_spend': 625.0}, []),
    ({'budget.this_month.reserved': 2499.99, 'budget.this_month.projected_spend': 0.0}, []),
    ({'budget.this_month.reserved': 2500.0, 'budget.this_month.projected_spend': None}, []),
    # policy_off: disabled while riders qualify
    ({'policy.enabled': False}, ['policy_off']),
    ({'policy.enabled': False, 'riders.riders.lapsed_winback_eligible': 0, 'riders.last_month.tier1': 0,
      'riders.last_month.tier2': 0}, []),
])
def test_each_check_and_its_boundary(paths, expected):
    assert ids(snapshot(**paths)) == expected


def test_warnings_carry_the_numbers_that_triggered_them():
    value = snapshot(**{'budget.this_month.reserved': 4500.0, 'discounts.latest_run.winback': kind_run('winback', 3),
                        'discounts.trips.loyalty': kind_trips(40, 30), 'policy.enabled': False})
    found = {w['id']: w['metrics'] for w in rider_checks.warnings(value)}
    assert found['budget_pace'] == {'month': '2026-12-01', 'budget': 5000.0, 'reserved': 4500.0, 'reserved_share': 0.9,
                                    'spent': 300.0, 'projected_spend': 1860.0, 'projected_share': 0.372}
    assert found['budget_blocking'] == {'ran_at': '2026-12-05T11:50:00Z', 'winback_blocked': 3, 'loyalty_blocked': 0,
                                        'remaining': 3500.0}
    assert found['cap_binding'] == {'kind': 'loyalty', 'discounted_trips': 40, 'cap_hits': 30, 'cap_hit_rate': 0.75,
                                    'avg_discount': 2.0}
    assert found['policy_off'] == {'policy_id': 3, 'winback_eligible': 15, 'last_month_tier1': 20, 'last_month_tier2': 10}
    assert list(found) == ['budget_pace', 'budget_blocking', 'cap_binding', 'policy_off'], 'a fixed order'


def test_limits_are_tunable_in_one_place():
    loose = rider_checks.Limits(loose_tiered_share=0.2)
    assert [w['id'] for w in rider_checks.warnings(QUIET, loose)] == ['loose_thresholds']


def test_every_warning_has_a_title():
    assert {check.__name__ for check in rider_checks.CHECKS} == set(rider_checks.TITLES)
