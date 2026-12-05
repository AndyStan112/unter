"""Deterministic checks on a rider_snapshot: warnings for the rider report.

No LLM here, and nothing is changed: core applies the discount policy on its own, and these warnings
only tell the team where the policy may need a look (docs/rider-discount-plan.md, section 9.2). Each
warning carries the numbers that triggered it. Limits are starting values, kept in Limits so the team
can tune them in one place.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Limits:
    pace_reserved_share: float = 0.80       # budget_pace: reserved >= 80 % of the budget ...
    pace_projected_share: float = 1.00      # ... or this month's spend projected to reach the budget
    loose_tiered_share: float = 0.40        # loose_thresholds: over 40 % of last month's riders reached a tier
    loose_min_riders: int = 20              # ... among at least this many riders
    unused_min_ended: int = 20              # winback_unused: at least 20 ended win-back grants ...
    unused_used_share: float = 0.10         # ... and fewer than 10 % used
    cap_hit_rate: float = 0.50              # cap_binding: over half the discounted trips hit the cap
    cap_min_trips: int = 20                 # ... among at least this many trips of that kind
    slack_spend_share: float = 0.25         # reservation_slack: projected spend under 25 % of reserved ...
    slack_reserved_share: float = 0.50      # ... while reserved is at least half the budget


DEFAULT = Limits()

# Plain titles for each warning id, for the template summary and the email.
TITLES = {
    'budget_pace': 'the monthly budget is filling up',
    'budget_blocking': 'the budget blocked riders in the latest discount run',
    'loose_thresholds': 'many riders reach a loyalty tier',
    'winback_unused': 'win-back discounts are rarely used',
    'cap_binding': 'the per-trip cap limits most discounts',
    'reservation_slack': 'the budget reservation is much larger than what is spent',
    'policy_off': 'discounts are switched off while riders qualify',
}


def share(part, whole) -> float | None:
    return round(part / whole, 3) if whole else None


def num(value) -> float:
    return float(value or 0)


def budget_pace(snapshot: dict, cfg: Limits) -> dict | None:
    month = snapshot['budget']['this_month']
    budget, reserved, projected = num(month['budget']), num(month['reserved']), month.get('projected_spend')
    if budget <= 0:
        return None
    if reserved >= cfg.pace_reserved_share * budget or (projected is not None and projected >= cfg.pace_projected_share * budget):
        return {'month': month['month'], 'budget': budget, 'reserved': reserved, 'reserved_share': share(reserved, budget),
                'spent': num(month['spent']), 'projected_spend': projected,
                'projected_share': None if projected is None else share(projected, budget)}
    return None


def budget_blocking(snapshot: dict, cfg: Limits) -> dict | None:
    run = snapshot['discounts'].get('latest_run')
    if not run:
        return None
    blocked = {kind: (run.get(kind) or {}).get('blocked_by_budget', 0) for kind in ('winback', 'loyalty')}
    if sum(blocked.values()) > 0:
        return {'ran_at': run['ran_at'], 'winback_blocked': blocked['winback'], 'loyalty_blocked': blocked['loyalty'],
                'remaining': num(snapshot['budget']['this_month']['remaining'])}
    return None


def loose_thresholds(snapshot: dict, cfg: Limits) -> dict | None:
    month = snapshot['riders']['last_month']
    rode, tiered = month['rode'], month['tier1'] + month['tier2']
    if rode >= cfg.loose_min_riders and tiered > cfg.loose_tiered_share * rode:
        thresholds = snapshot['riders']['thresholds']
        return {'month': month['month'], 'rode': rode, 'tier1': month['tier1'], 'tier2': month['tier2'],
                'tiered_share': share(tiered, rode), 'median_spend': month['median_spend'],
                'tier1_spend_ron': thresholds['tier1_spend_ron'], 'tier2_spend_ron': thresholds['tier2_spend_ron']}
    return None


def winback_unused(snapshot: dict, cfg: Limits) -> dict | None:
    outcome = snapshot['discounts']['winback_outcome']
    ended, used = outcome['ended'], outcome['used']
    if ended >= cfg.unused_min_ended and used < cfg.unused_used_share * ended:
        return {'ended': ended, 'used': used, 'used_share': share(used, ended)}
    return None


def cap_binding(snapshot: dict, cfg: Limits) -> list[dict]:
    found = []
    for kind in ('winback', 'loyalty'):
        trips = snapshot['discounts']['trips'].get(kind) or {}
        count, hits = trips.get('discounted_trips', 0), trips.get('cap_hits', 0)
        if count >= cfg.cap_min_trips and hits > cfg.cap_hit_rate * count:
            found.append({'kind': kind, 'discounted_trips': count, 'cap_hits': hits, 'cap_hit_rate': share(hits, count),
                          'avg_discount': trips.get('avg_discount')})
    return found


def reservation_slack(snapshot: dict, cfg: Limits) -> dict | None:
    month = snapshot['budget']['this_month']
    budget, reserved, projected = num(month['budget']), num(month['reserved']), month.get('projected_spend')
    # Ended grants keep only what they used, so this month's reservation is the one worth comparing.
    if projected is None or budget <= 0 or reserved < cfg.slack_reserved_share * budget:
        return None
    if projected < cfg.slack_spend_share * reserved:
        return {'month': month['month'], 'budget': budget, 'reserved': reserved, 'spent': num(month['spent']),
                'projected_spend': projected, 'projected_share_of_reserved': share(projected, reserved)}
    return None


def policy_off(snapshot: dict, cfg: Limits) -> dict | None:
    if snapshot['policy']['enabled']:
        return None
    winback = snapshot['riders']['riders']['lapsed_winback_eligible']
    month = snapshot['riders']['last_month']
    tiered = month['tier1'] + month['tier2']
    if winback + tiered > 0:
        return {'policy_id': snapshot['policy']['id'], 'winback_eligible': winback, 'last_month_tier1': month['tier1'],
                'last_month_tier2': month['tier2']}
    return None


CHECKS = [budget_pace, budget_blocking, loose_thresholds, winback_unused, cap_binding, reservation_slack, policy_off]


def warnings(snapshot: dict, cfg: Limits = DEFAULT) -> list[dict]:
    """[{id, metrics}] in a fixed order; cap_binding can appear once per discount kind."""
    found = []
    for check in CHECKS:
        result = check(snapshot, cfg)
        for metrics in (result if isinstance(result, list) else [result] if result else []):
            found.append({'id': check.__name__, 'metrics': metrics})
    return found
