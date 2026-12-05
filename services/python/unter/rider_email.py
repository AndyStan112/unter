"""Renders a rider report (report.ready with kind 'riders') as plain text and HTML, every value escaped.

Standard library only. The content comes from the report: summary, warnings with their numbers, rider
groups, spend by month, discount activity in the window, the budget and the policy version. Nothing in
a rider report waits for approval: core applies discounts on its own, within the policy and the budget.
"""
from datetime import date
from html import escape
from .analytics.rider_checks import TITLES
from .report_email import when

NOTE = 'Nothing to approve: core applies rider discounts within the policy and the monthly budget. Change the policy on the Discounts page of the Unter dashboard.'
GROUPS = [('Total', 'total'), ('New (30 days)', 'new_30d'), ('Never rode', 'never_rode'), ('Active', 'active'),
          ('At risk', 'at_risk'), ('Win-back eligible', 'lapsed_winback_eligible'),
          ('Lapsed, too few trips', 'lapsed_too_few_trips'), ('Gone', 'gone')]
MONTH = [('Rode', 'rode'), ('Below Tier 1', 'below_tier1'), ('Near Tier 1', 'near_tier1'), ('Tier 1', 'tier1'),
         ('Near Tier 2', 'near_tier2'), ('Tier 2', 'tier2'), ('Spend', 'total_spend'), ('Median spend', 'median_spend')]
TRIPS = [('Discounted trips', 'discounted_trips'), ('Fares', 'fare_total'), ('Discounts', 'discount_total'),
         ('Average discount', 'avg_discount'), ('Share of fares', 'discount_share'), ('Cap hits', 'cap_hits'),
         ('Cap hit rate', 'cap_hit_rate')]
BUDGET = [('Budget', 'budget'), ('Reserved', 'reserved'), ('Spent', 'spent'), ('Remaining', 'remaining'),
          ('Projected', 'projected_spend')]
# Plain words for the numbers in warnings (rider_checks); any other key is shown with spaces for underscores.
LABELS = {'month': 'month', 'budget': 'budget', 'reserved': 'reserved', 'reserved_share': 'reserved share',
          'spent': 'spent', 'projected_spend': 'projected spend', 'projected_share': 'projected share',
          'ran_at': 'run at', 'winback_blocked': 'win-back riders blocked', 'loyalty_blocked': 'loyalty riders blocked',
          'remaining': 'remaining', 'rode': 'riders', 'tier1': 'Tier 1', 'tier2': 'Tier 2', 'tiered_share': 'tiered share',
          'median_spend': 'median spend', 'tier1_spend_ron': 'Tier 1 from', 'tier2_spend_ron': 'Tier 2 from',
          'ended': 'ended', 'used': 'used', 'used_share': 'used share', 'kind': 'kind',
          'discounted_trips': 'discounted trips', 'cap_hits': 'cap hits', 'cap_hit_rate': 'cap hit rate',
          'avg_discount': 'average discount', 'projected_share_of_reserved': 'projected share of reserved',
          'policy_id': 'policy version', 'winback_eligible': 'win-back eligible riders',
          'last_month_tier1': 'Tier 1 riders last month', 'last_month_tier2': 'Tier 2 riders last month'}
KINDS = {'winback': 'Win-back', 'loyalty': 'Loyalty'}
MONEY = {'total_spend', 'median_spend', 'fare_total', 'discount_total', 'avg_discount', 'budget', 'reserved', 'spent',
         'remaining', 'projected_spend', 'tier1_spend_ron', 'tier2_spend_ron'}


def show(key: str, value) -> str:
    """One value: shares and rates as percentages, money in RON, missing as a dash."""
    if value is None:
        return '—'
    if key == 'month':
        return date.fromisoformat(value).strftime('%b %Y')
    if key == 'kind':
        return KINDS.get(value, value)
    if key == 'ran_at':
        return when(value)
    if isinstance(value, bool):
        return 'yes' if value else 'no'
    if key.endswith(('_share', '_rate')) and isinstance(value, (int, float)):
        return f'{value:.0%}'
    if key in MONEY and isinstance(value, (int, float)):
        return f'{value:,.2f} RON'
    return str(value)


def metrics(values: dict) -> str:
    return ', '.join(f"{LABELS.get(key, key.replace('_', ' '))} {show(key, value)}" for key, value in values.items())


def title(warning: dict) -> str:
    text = TITLES.get(warning['id'], warning['id'])
    return text[:1].upper() + text[1:]


def warning_line(warning: dict) -> str:
    return f"{title(warning)}: {metrics(warning['metrics'])}"


def subject(data: dict) -> str:
    count = len(data['warnings'])
    text = f"Unter rider report, {when(data['window']['to'])}: "
    text += f'{count} warning(s)' if count else 'no warnings'
    return text + (' [manual run]' if data.get('source') == 'manual' else '')


def policy_line(policy: dict) -> str:
    state = 'on' if policy['enabled'] else 'OFF'
    return (f"Policy version {policy['id']} ({state}): budget {show('budget', policy['monthly_budget_ron'])} a month; "
            f"win-back {policy['winback_percent']:g}% up to {show('budget', policy['winback_max_ron'])} per trip; "
            f"Tier 1 {policy['tier1_percent']:g}% up to {show('budget', policy['tier1_max_ron'])}; "
            f"Tier 2 {policy['tier2_percent']:g}% up to {show('budget', policy['tier2_max_ron'])}.")


def tables(data: dict) -> list[tuple[str, list[str], list[list[str]]]]:
    """(title, headings, rows) for every table of the email, values already formatted."""
    cohorts, discounts, budget = data['cohorts'], data['discounts'], data['budget']
    months = [m for m in (cohorts['last_month'], cohorts['this_month']) if m]
    granted = discounts['granted']
    outcome = discounts['winback_outcome']
    return [
        ('Riders', [h for h, _ in GROUPS], [[show(k, cohorts['riders'][k]) for _, k in GROUPS]]),
        ('Spend by month (before discounts)', ['Month'] + [h for h, _ in MONTH],
         [[show('month', m['month'])] + [show(k, m[k]) for _, k in MONTH] for m in months]),
        ('Discounts granted in the window', ['Win-back', 'Loyalty Tier 1', 'Loyalty Tier 2'],
         [[str(granted['winback']), str(granted['loyalty_tier1']), str(granted['loyalty_tier2'])]]),
        ('Discounted trips in the window', ['Kind'] + [h for h, _ in TRIPS],
         [[KINDS[kind]] + [show(k, (discounts['trips'].get(kind) or {}).get(k)) for _, k in TRIPS] for kind in KINDS]),
        ('Win-back grants that ended in the window', ['Ended', 'Used', 'Used fully', 'Unused', 'Followed up', 'Rode again (30 days)'],
         [[str(outcome[k]) for k in ('ended', 'used', 'used_fully', 'unused', 'followed_up', 'rode_again_30d')]]),
        ('Budget', ['Month'] + [h for h, _ in BUDGET],
         [[show('month', m['month'])] + [show(k, m.get(k)) for _, k in BUDGET] for m in (budget['this_month'], budget['last_month'])]),
    ]


def text_body(data: dict) -> str:
    window = data['window']
    lines = [f"Window: {when(window['from'])} to {when(window['to'])} ({window['days']:g} days)", '', data['summary'], '']
    lines.append('WARNINGS' if data['warnings'] else 'No warnings.')
    lines += [f'  - {warning_line(w)}' for w in data['warnings']]
    for name, headings, rows in tables(data):
        lines += ['', name.upper()]
        grid = [headings] + rows
        widths = [max(len(row[i]) for row in grid) for i in range(len(headings))]
        lines += ['  ' + '  '.join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in grid]
    lines += ['', policy_line(data['policy']), '', NOTE, f"Report {data['report_id']}"
              + (f", text by {data['model']}" if data.get('explained_by') == 'model' else ', template text')]
    return '\n'.join(lines) + '\n'


def html_body(data: dict) -> str:
    e = lambda item: escape(str(item))
    window = data['window']
    th = 'style="text-align:left;padding:4px 8px;border-bottom:1px solid #ccc"'
    td = 'style="padding:4px 8px;border-bottom:1px solid #eee"'
    parts = ['<div style="font-family:system-ui,sans-serif;font-size:14px;color:#222;max-width:900px">',
             '<h2 style="margin:0 0 4px">Rider report</h2>',
             f'<p style="color:#666;margin:0 0 16px">{e(when(window["from"]))} to {e(when(window["to"]))} '
             f'({e(format(window["days"], "g"))} days)</p>',
             f'<p>{e(data["summary"])}</p>', '<h3>Warnings</h3>']
    if data['warnings']:
        parts.append('<ul>' + ''.join(f'<li><strong>{e(title(w))}</strong>: {e(metrics(w["metrics"]))}</li>'
                                      for w in data['warnings']) + '</ul>')
    else:
        parts.append('<p>No warnings.</p>')
    for name, headings, rows in tables(data):
        parts.append(f'<h3>{e(name)}</h3><table style="border-collapse:collapse"><tr>'
                     + ''.join(f'<th {th}>{e(h)}</th>' for h in headings) + '</tr>')
        parts += ['<tr>' + ''.join(f'<td {td}>{e(c)}</td>' for c in row) + '</tr>' for row in rows]
        parts.append('</table>')
    parts += [f'<p style="margin-top:16px">{e(policy_line(data["policy"]))}</p>', f'<p><strong>{e(NOTE)}</strong></p>',
              f'<p style="color:#888;font-size:12px">Report {e(data["report_id"])}</p></div>']
    return '\n'.join(parts)
