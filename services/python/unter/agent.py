"""Report runner with a durable, dashboard-controlled cron schedule per report kind.

Two kinds: 'zones' (surge and incentive proposals, report.py) and 'riders' (rider groups and the
automatic discounts, rider_report.py). Each run reads core through the MCP server only (read-only),
never writes to core, and stores its report in its own `agent` database. Both kinds share one run at a
time, the daily run limit and the gap between runs.
"""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone, timedelta
import json
import os
import re
import uuid
from zoneinfo import ZoneInfo
from croniter import croniter
from fastapi import FastAPI, HTTPException
from typing import Literal
from pydantic import BaseModel, Field, field_validator, model_validator
from agno.utils.log import agent_logger

# Provider error text can contain request details. The dashboard records safe codes.
agent_logger.disabled = True
from .auth import BasicAuth
from .common import connect
from .migrate import upgrade_database
from . import outbox, report, rider_report

UTC = timezone.utc
MODEL = os.getenv('OPENAI_MODEL', 'gpt-5-nano')
MODE = os.getenv('AGENT_MODE', 'live')
MAX_DAILY_RUNS = int(os.getenv('MAX_DAILY_RUNS', '30'))
RUN_TIMEOUT = 100
MAX_RECIPIENTS = 20
# Deliberately strict: no spaces, commas, quotes or angle brackets, so an address can't add mail headers.
EMAIL = re.compile(r'[^@\s,;<>"]+@[^@\s,;<>"]+\.[^@\s,;<>"]+')
Kind = Literal['zones', 'riders']
# id and the first cron of each kind's schedule row (the cron is the dashboard's to change).
KINDS = {'zones': (1, '0 * * * *'), 'riders': (2, '0 8 * * 1')}


class Schedule(BaseModel):
    cron: str = Field(default='0 * * * *', max_length=80)
    timezone: str = Field(default='Europe/Bucharest', max_length=80)
    enabled: bool = False
    # Report settings. Left out (None) keeps the stored value, so older clients don't erase them.
    window_hours: int | None = Field(default=None, ge=1, le=168)  # zone report
    window_days: int | None = Field(default=None, ge=1, le=93)    # rider report
    recipients: list[str] | None = Field(default=None, max_length=MAX_RECIPIENTS)

    @field_validator('recipients')
    @classmethod
    def validate_recipients(cls, values):
        if values is None:
            return None
        cleaned = []
        for value in values:
            value = value.strip().lower()
            if len(value) > 254 or not EMAIL.fullmatch(value):
                raise ValueError('Recipients must be plain email addresses')
            if value not in cleaned:
                cleaned.append(value)
        return cleaned

    @model_validator(mode='after')
    def validate_schedule(self):
        try:
            if len(self.cron.split()) != 5:
                raise ValueError()
            zone = ZoneInfo(self.timezone)
            next_time(self.cron, self.timezone)
            if not croniter.is_valid(self.cron):
                raise ValueError()
        except Exception:
            raise ValueError('Use a valid five-field cron and IANA timezone') from None
        return self


def next_time(cron, zone, now=None):
    base = (now or datetime.now(UTC)).astimezone(ZoneInfo(zone))
    return croniter(cron, base).get_next(datetime).astimezone(UTC)


def initialize():
    upgrade_database('agent')
    with connect() as db:
        for kind, (row_id, cron) in KINDS.items():
            db.execute("INSERT INTO schedule (id, kind, cron, timezone, enabled, next_at) VALUES (%s,%s,%s,'Europe/Bucharest',false,%s) "
                       'ON CONFLICT DO NOTHING', (row_id, kind, cron, next_time(cron, 'Europe/Bucharest')))
        # A killed process cannot complete its in-flight run; do not retry paid calls.
        db.execute("UPDATE runs SET status='interrupted', finished_at=now(), error='Run interrupted; not retried' WHERE status='running' AND started_at < now() - interval '3 minutes'")


def store_report(db, run_id, source, built, recipients):
    """The report and its report.ready event, in the caller's transaction: never one without the other."""
    report_id = uuid.uuid4()
    db.execute('INSERT INTO reports (id, run_id, window_from, window_to, report, kind) VALUES (%s,%s,%s,%s,%s::jsonb,%s)',
               (report_id, run_id, built['window']['from'], built['window']['to'], json.dumps(built, default=str),
                built.get('kind', 'zones')))
    outbox.add(db, 'report.ready', report.ready_event(report_id, run_id, source, built, recipients))
    return report_id


def builder(kind, settings):
    """The report module of a kind, and its build() call with that kind's window."""
    if kind == 'riders':
        return rider_report, rider_report.build(MODE, MODEL, window_days=settings['window_days'])
    return report, report.build(MODE, MODEL, window_hours=settings['window_hours'])


async def execute(source, kind='zones', slot=False):
    """Session lock spans the paid call; every trigger and kind shares the same budget checks.

    slot: a scheduled run, which takes its slot (moves next_at on) only once the lock, the gap and an
    idle agent let it start. A slot that finds the agent busy stays due and runs as soon as it can, so
    two kinds due at once both run; a slot over the daily limit is used up and skipped.
    """
    db = connect()
    run_id = uuid.uuid4()
    try:
        locked = db.execute('SELECT pg_try_advisory_lock(83112) AS locked').fetchone()['locked']
        db.commit()
        if not locked:
            raise HTTPException(409, 'An agent run is already in progress')
        # No user-controlled prompt or model can bypass these limits.
        count = db.execute("SELECT count(*) AS n FROM runs WHERE started_at >= date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'").fetchone()['n']
        recent = db.execute("SELECT count(*) AS n FROM runs WHERE started_at > now() - interval '30 seconds'").fetchone()['n']
        active = db.execute("SELECT count(*) AS n FROM runs WHERE status='running' AND started_at > now() - interval '3 minutes'").fetchone()['n']
        if active:
            raise HTTPException(409, 'An agent run is already in progress')
        if recent:
            raise HTTPException(429, 'Wait 30 seconds between runs')
        if slot:
            row = db.execute('SELECT cron, timezone FROM schedule WHERE kind=%s AND enabled AND next_at <= now() FOR UPDATE',
                             (kind,)).fetchone()
            if row is None:
                db.commit()
                raise HTTPException(409, 'This slot was already taken')  # by another replica, or disabled meanwhile
            # Skip missed slots; never replay a backlog of paid calls.
            db.execute('UPDATE schedule SET next_at=%s WHERE kind=%s', (next_time(row['cron'], row['timezone']), kind))
        if count >= MAX_DAILY_RUNS:
            db.commit()  # a scheduled slot stays used up
            raise HTTPException(429, 'Daily run limit reached')
        db.execute("INSERT INTO runs(id,source,status,mode,model,kind) VALUES (%s,%s,'running',%s,%s,%s)",
                   (run_id, source, MODE, MODEL, kind))
        settings = db.execute('SELECT window_hours, window_days, recipients FROM report_settings WHERE kind=%s',
                              (kind,)).fetchone()
        db.commit()
        try:
            module, job = builder(kind, settings)
            built, calls = await asyncio.wait_for(job, RUN_TIMEOUT)
            report_id = store_report(db, run_id, source, built, settings['recipients'])
            db.execute("UPDATE runs SET status='completed',finished_at=now(),result=%s,tool_calls=%s::jsonb WHERE id=%s",
                       (module.run_result(report_id, built), json.dumps(calls), run_id))
        except asyncio.CancelledError:
            db.rollback()
            db.execute("UPDATE runs SET status='interrupted',finished_at=now(),error='Run interrupted; not retried' WHERE id=%s", (run_id,))
            db.commit()
            raise
        except Exception as error:
            # Provider exceptions can contain request details; persist only their class.
            code = getattr(error, 'status_code', None)
            safe = type(error).__name__ + (f' (HTTP {code})' if isinstance(code, int) else '')
            db.rollback()  # A failed report insert leaves the transaction aborted; nothing of it is kept.
            db.execute("UPDATE runs SET status='failed',finished_at=now(),error=%s WHERE id=%s", (safe, run_id))
        db.commit()
        return db.execute('SELECT * FROM runs WHERE id=%s', (run_id,)).fetchone()
    finally:
        db.close()  # Releases the advisory lock, including on failures.


async def scheduler():
    while True:
        try:
            with connect() as db:
                due = db.execute('SELECT kind FROM schedule WHERE enabled AND next_at <= now() ORDER BY next_at, id').fetchall()
            for row in due:
                try:
                    await execute('schedule', row['kind'], slot=True)
                except HTTPException:
                    pass  # Busy: the slot stays due and is tried again. Over the daily limit: skipped.
        except asyncio.CancelledError:
            raise
        except Exception:
            pass  # Transient DB outage: retry polling without logging secrets.
        await asyncio.sleep(5)


@asynccontextmanager
async def lifespan(app):
    initialize()
    tasks = [asyncio.create_task(scheduler()), asyncio.create_task(outbox.publisher())]
    yield
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)

app = FastAPI(lifespan=lifespan)
app.add_middleware(BasicAuth)


@app.get('/healthz')
def health():
    with connect() as db:
        db.execute('SELECT 1')
    return {'status': 'ok'}


# Each endpoint takes ?kind=, and leaving it out means 'zones', so older clients keep working.


@app.get('/schedule')
def get_schedule(kind: Kind = 'zones'):
    with connect() as db:
        row = db.execute('SELECT s.*, r.window_hours, r.window_days, r.recipients FROM schedule s '
                         'JOIN report_settings r USING (kind) WHERE s.kind=%s', (kind,)).fetchone()
        return {**row, 'model': MODEL, 'mode': MODE, 'max_daily_runs': MAX_DAILY_RUNS}


@app.put('/schedule')
def save_schedule(value: Schedule, kind: Kind = 'zones'):
    with connect() as db:
        db.execute('UPDATE schedule SET cron=%s, timezone=%s, enabled=%s, next_at=%s WHERE kind=%s',
                   (value.cron, value.timezone, value.enabled, next_time(value.cron, value.timezone), kind))
        db.execute('UPDATE report_settings SET window_hours=coalesce(%s, window_hours), window_days=coalesce(%s, window_days), '
                   'recipients=coalesce(%s, recipients) WHERE kind=%s',
                   (value.window_hours, value.window_days, value.recipients, kind))
    return get_schedule(kind)


@app.get('/runs')
def runs():
    """The 50 newest runs of every kind; each says its kind."""
    with connect() as db:
        return db.execute('SELECT * FROM runs ORDER BY started_at DESC LIMIT 50').fetchall()


@app.get('/reports')
def reports(kind: Kind = 'zones'):
    """The 20 newest reports of a kind: whether report.ready reached RabbitMQ (published) and the email delivery state."""
    with connect() as db:
        return db.execute('SELECT r.id, r.run_id, r.created_at, r.window_from, r.window_to, r.report, '
                          "coalesce((SELECT bool_and(o.sent) FROM agent_outbox o WHERE o.payload->>'report_id' = r.id::text), false) AS published, "
                          "CASE WHEN d.report_id IS NOT NULL THEN json_build_object('status', d.status, 'attempts', d.attempts, "
                          "'last_error', d.last_error, 'updated_at', d.updated_at, 'sent_at', d.sent_at) END AS delivery, "
                          "coalesce((SELECT json_object_agg(x.proposal_id, json_build_object('status', x.status, "
                          "'core_proposal_id', x.core_proposal_id, 'error', x.error, 'decided_at', x.decided_at)) "
                          "FROM report_decisions x WHERE x.report_id = r.id), '{}'::json) AS decisions "
                          'FROM reports r LEFT JOIN report_deliveries d ON d.report_id = r.id WHERE r.kind = %s '
                          'ORDER BY r.created_at DESC LIMIT 20', (kind,)).fetchall()


# Decisions on reported proposals. Called only by the gateway (not forwarded from the browser), which
# applies an approval in core under the operator's request. The agent itself never calls core.


class DecisionClaim(BaseModel):
    report_id: uuid.UUID
    proposal_id: str = Field(min_length=3, max_length=100)
    decision: Literal['approved', 'rejected']


class DecisionResult(BaseModel):
    report_id: uuid.UUID
    proposal_id: str = Field(min_length=3, max_length=100)
    status: Literal['applied', 'created', 'failed']
    core_proposal_id: uuid.UUID | None = None
    error: str | None = Field(default=None, max_length=500)


@app.post('/decisions')
def claim_decision(claim: DecisionClaim):
    """Persist the operator's intent. An approval intent is retriable, never changed to rejection.

    Core owns idempotent application; the agent only records bookkeeping and never calls core.
    """
    with connect() as db:
        # Serialize decisions for a report without a lease that can expire mid-request.
        row = db.execute('SELECT report FROM reports WHERE id=%s FOR UPDATE', (claim.report_id,)).fetchone()
        proposal = next((p for p in (row or {}).get('report', {}).get('proposals', []) if p['id'] == claim.proposal_id), None)
        if proposal is None:
            raise HTTPException(404, 'This report has no such proposal')
        previous = db.execute('SELECT * FROM report_decisions WHERE report_id=%s AND proposal_id=%s',
                              (claim.report_id, claim.proposal_id)).fetchone()
        if previous:
            if claim.decision == 'approved' and previous['status'] in ('applying', 'created', 'applied', 'failed'):
                if previous['status'] != 'applied':
                    db.execute("UPDATE report_decisions SET status='applying', decided_at=now(), error=NULL WHERE report_id=%s AND proposal_id=%s",
                               (claim.report_id, claim.proposal_id))
                return {'status': previous['status'], 'proposal': proposal,
                        'core_proposal_id': str(previous['core_proposal_id']) if previous['core_proposal_id'] else None}
            if claim.decision == 'rejected' and previous['status'] == 'rejected':
                return {'status': 'rejected', 'proposal': proposal}
            raise HTTPException(409, 'This proposal already has a different decision')
        if claim.decision == 'approved' and datetime.fromisoformat(proposal['params']['ends_at']) <= datetime.now(UTC):
            raise HTTPException(409, 'This proposal has expired: its time window is over')
        status = 'applying' if claim.decision == 'approved' else 'rejected'
        db.execute('INSERT INTO report_decisions(report_id,proposal_id,status) VALUES (%s,%s,%s)',
                   (claim.report_id, claim.proposal_id, status))
    return {'status': status, 'proposal': proposal}


@app.put('/decisions')
def complete_decision(result: DecisionResult):
    if result.status != 'failed' and result.core_proposal_id is None:
        raise HTTPException(422, 'A successful application needs a core proposal ID')
    with connect() as db:
        row = db.execute("""UPDATE report_decisions SET status=%s, core_proposal_id=coalesce(%s,core_proposal_id), error=%s, decided_at=now()
                            WHERE report_id=%s AND proposal_id=%s AND status IN ('applying','created','applied','failed')
                              AND (%s::uuid IS NULL OR core_proposal_id IS NULL OR core_proposal_id=%s)
                              AND (status != 'applied' OR %s = 'applied') RETURNING status""",
                         (result.status, result.core_proposal_id, result.error, result.report_id, result.proposal_id,
                          result.core_proposal_id, result.core_proposal_id, result.status)).fetchone()
    if row is None:
        raise HTTPException(409, 'No matching approval in progress for this proposal')
    return {'status': result.status, 'core_proposal_id': str(result.core_proposal_id) if result.core_proposal_id else None}


@app.get('/pending-decisions')
def pending_decisions():
    with connect() as db:
        return db.execute("SELECT report_id,proposal_id FROM report_decisions WHERE status IN ('applying','created') ORDER BY decided_at LIMIT 50").fetchall()


@app.post('/run')
async def run(kind: Kind = 'zones'):
    return await execute('manual', kind)
