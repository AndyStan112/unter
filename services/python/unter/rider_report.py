"""The rider report: MCP rider_snapshot -> deterministic checks -> LLM summary.

Nothing here proposes or changes anything: core grants rider discounts on its own, within the policy
and the monthly budget. The report tells the team how riders and discounts are doing and which
checks fired. The numbers and warnings come from the snapshot and rider_checks; the model only writes
the summary, and its text is used only if it is non-blank and short enough. Otherwise, and in fake
mode, the summary comes from a template, so a model problem never blocks a report.
"""
import json
import os
from datetime import datetime, timedelta, timezone
from agno.agent import Agent
from agno.tools.mcp import MCPTools
from pydantic import BaseModel
from .analytics import rider_checks
from .analytics.rules import iso
from .auth import basic_header
from .model import CappedModel
from .report import ExplanationRejected, safe_error

WINDOW_DAYS = 7  # default; runs use report_settings.window_days
MAX_SUMMARY = 2000
INSTRUCTIONS = """You write the summary of a rider and discount report for the Unter operations team.
Unter grants rider discounts automatically, within a policy and one monthly budget in RON that the
platform pays; drivers always earn the full fare. Win-back discounts go to riders who stopped riding.
Loyalty discounts (Tier 1 and Tier 2) go to riders who spent enough last month.
You get totals: rider groups, last month's and this month's spend, the discounts granted and used in
the window, the budget, the policy, and the warnings that fixed checks raised, each with its numbers.
- Write one summary for the team, at most 1500 characters, in plain sentences: how riders are doing,
  what discounts were granted and used, where the budget stands, and what each warning means.
- Use only the numbers you were given. Never suggest new thresholds, percentages, caps or budgets;
  the team decides policy changes on the dashboard.
- Rates are fractions (0.25 = 25 %); money is in RON; months are calendar months in Bucharest.
- Write plain words, never field names like lapsed_winback_eligible or warning ids like budget_pace.
- If there are no warnings, say so in one sentence."""


class Summary(BaseModel):
    summary: str


async def read_snapshot(start: datetime, end: datetime) -> dict:
    """rider_snapshot through the MCP server, with the READER login (the only one the MCP server accepts)."""
    async with MCPTools(url=os.getenv('MCP_URL', 'http://mcp:8000/mcp'), transport='streamable-http',
                        header_provider=lambda: {'Authorization': basic_header('READER')},
                        include_tools=['rider_snapshot']) as tools:
        result = await tools.session.call_tool('rider_snapshot', {'start': iso(start), 'end': iso(end)})
    if result.isError:
        raise RuntimeError('rider_snapshot failed')
    return json.loads(result.content[0].text)


def ron(value) -> str:
    return f'{float(value or 0):,.2f} RON'


def template_summary(snapshot: dict, warnings: list[dict]) -> str:
    groups, last = snapshot['riders']['riders'], snapshot['riders']['last_month']
    granted, trips = snapshot['discounts']['granted'], snapshot['discounts']['trips']
    month = snapshot['budget']['this_month']
    discounted = sum((trips.get(k) or {}).get('discounted_trips', 0) for k in ('winback', 'loyalty'))
    cost = sum(float((trips.get(k) or {}).get('discount_total') or 0) for k in ('winback', 'loyalty'))
    text = (f"{groups['total']} riders: {groups['active']} active, {groups['at_risk']} at risk, "
            f"{groups['lapsed_winback_eligible']} eligible for a win-back discount, {groups['gone']} gone. "
            f"Last month {last['rode']} riders rode; {last['tier1']} reached Tier 1 and {last['tier2']} Tier 2. "
            f"In the last {snapshot['window']['days']:g} days: {granted['winback']} win-back and "
            f"{granted['loyalty_tier1'] + granted['loyalty_tier2']} loyalty discounts granted, {discounted} discounted "
            f"trips costing {ron(cost)}. This month's budget: {ron(month['spent'])} spent and {ron(month['reserved'])} "
            f"reserved of {ron(month['budget'])}, {ron(month['remaining'])} left.")
    if not snapshot['policy']['enabled']:
        text += ' Discounts are switched off.'
    if warnings:
        titles = list(dict.fromkeys(rider_checks.TITLES[w['id']] for w in warnings))
        text += ' Warnings: ' + '; '.join(titles) + '.'
    else:
        text += ' No warnings.'
    return text


def model_input(snapshot: dict, warnings: list[dict]) -> str:
    """Totals only: the snapshot holds no rider ids, names or single trips."""
    return json.dumps({'window': snapshot['window'], 'riders': snapshot['riders'], 'discounts': snapshot['discounts'],
                       'budget': snapshot['budget'], 'policy': snapshot['policy'], 'warnings': warnings}, default=str)


async def explain(snapshot: dict, warnings: list[dict], model: str) -> Summary:
    """One structured model call, no tools: the model can only write text."""
    agent = Agent(name='Unter rider report writer', telemetry=False, retries=0, output_schema=Summary,
                  instructions=INSTRUCTIONS,
                  model=CappedModel(id=model, max_completion_tokens=4000, reasoning_effort='minimal', timeout=60,
                                    max_retries=0, retries=0, store=False))
    response = await agent.arun(model_input(snapshot, warnings))
    if not isinstance(response.content, Summary):
        raise ExplanationRejected('the model returned no structured summary')
    return response.content


def checked_summary(answer: Summary) -> str:
    text = answer.summary.strip()
    if not text or len(text) > MAX_SUMMARY:
        raise ExplanationRejected(f'the summary must be non-blank and at most {MAX_SUMMARY} characters')
    return text


async def build(mode: str, model: str, now: datetime | None = None, window_days: int = WINDOW_DAYS) -> tuple[dict, list[str]]:
    """One rider report and the MCP tools it read. Raises if the data can't be read."""
    now = now or datetime.now(timezone.utc)
    snapshot = await read_snapshot(now - timedelta(days=window_days), now)
    warnings = rider_checks.warnings(snapshot)
    summary, explained_by, note = None, 'model', None
    if mode == 'fake':
        note = 'fake mode: no model call'
    else:
        try:
            summary = checked_summary(await explain(snapshot, warnings, model))
        except Exception as error:
            note = f'model text not used: {safe_error(error)}'
    if summary is None:
        summary, explained_by = template_summary(snapshot, warnings), 'template'
    report = {'kind': 'riders', 'generated_at': iso(now), 'window': snapshot['window'], 'summary': summary,
              'cohorts': snapshot['riders'], 'discounts': snapshot['discounts'], 'budget': snapshot['budget'],
              'policy': snapshot['policy'], 'warnings': warnings,
              'explained_by': explained_by, 'model': model if explained_by == 'model' else None, 'note': note}
    return report, ['rider_snapshot']


def run_result(report_id, built: dict) -> str:
    """The short text shown in the run history; the full report is in the reports table."""
    return (f"{built['summary']}\n\nRider report {report_id}: {len(built['warnings'])} warning(s), "
            f"text by {built['explained_by']}.")
