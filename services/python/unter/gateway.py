import asyncio
from contextlib import asynccontextmanager
import json
import os
import re
from pathlib import Path
import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response, JSONResponse
from .auth import BasicAuth, basic_header
from .frontend import FrontendFiles
from .places import router as places_router
from .clerk_auth import ClerkAuth, PUBLISHABLE_KEY, core, profiles, require, ride_access, roles
from .checkout import start_checkout, webhook

async def reconcile_approvals():
    while True:
        await asyncio.sleep(15)
        try:
            async with httpx.AsyncClient(timeout=10, headers={'Authorization': basic_header()}) as client:
                response = await client.get(os.getenv('AGENT_URL', 'http://agent:8000') + '/pending-decisions')
                response.raise_for_status()
                pending = response.json()
            for row in pending:
                await apply_decision(str(row['report_id']), row['proposal_id'], 'approved')
        except asyncio.CancelledError:
            raise
        except Exception:
            pass  # Durable intents survive restarts. No credentials or report data in logs.


@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(reconcile_approvals())
    yield
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
# Static assets contain no private data; only /ride/ is an installable offline shell.



@app.get('/healthz')
def health():
    return {'status': 'ok'}

api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
if PUBLISHABLE_KEY:
    api.add_middleware(ClerkAuth)
else:
    api.add_middleware(BasicAuth, kind='ADMIN', csrf=True)


@app.get('/api/auth-config')
def auth_config():
    return JSONResponse({'publishable_key': PUBLISHABLE_KEY}, headers={'Cache-Control': 'no-store'})


@app.post('/api/stripe/webhook')
async def stripe_webhook(request: Request):
    try:
        return await webhook(request)
    except httpx.HTTPError:
        raise HTTPException(503, 'Payment service temporarily unavailable') from None


@api.get('/me')
async def me(request: Request):
    if not PUBLISHABLE_KEY:
        raise HTTPException(404)
    subject = request.state.subject
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            return {'id': subject, 'roles': roles(subject), 'profiles': await profiles(client, subject)}
    except httpx.HTTPError:
        raise HTTPException(503, 'Ride service temporarily unavailable') from None


@api.post('/trips/{trip_id}/checkout')
async def checkout(trip_id: str, request: Request):
    if not PUBLISHABLE_KEY or not UUID_TEXT.fullmatch(trip_id):
        raise HTTPException(404)
    try:
        return await start_checkout(trip_id, request)
    except httpx.HTTPError:
        raise HTTPException(503, 'Payment service temporarily unavailable') from None


@api.get('/trips/{trip_id}/driver')
async def assigned_driver(trip_id: str, request: Request):
    if not UUID_TEXT.fullmatch(trip_id):
        raise HTTPException(404)
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            trip = await core(client, 'GET', '/trips/' + trip_id)
            if PUBLISHABLE_KEY:
                entries = await profiles(client, request.state.subject)
                require(entries.get('passenger', {}).get('id') == trip['rider_id'])
            if not trip['driver_id'] or trip['status'] not in ('ASSIGNED', 'PICKED_UP'):
                raise HTTPException(404)
            driver = await core(client, 'GET', '/drivers/' + trip['driver_id'])
            return {key: value for key, value in driver.items() if key != 'current_trip_id'}
    except httpx.HTTPError:
        raise HTTPException(503, 'Ride service temporarily unavailable') from None

api.include_router(places_router)

# Worker and agent routes are listed one by one. Every other /api path belongs to core, which
# authenticates and validates each request itself.
ROUTES = {
    'push-key': ('WORKER_URL', 'http://worker:8000', '/push-key', {'GET'}),
    'push-subscriptions': ('WORKER_URL', 'http://worker:8000', '/push-subscriptions', {'POST'}),
    'push-unsubscribe': ('WORKER_URL', 'http://worker:8000', '/push-unsubscribe', {'POST'}),
    'activity': ('WORKER_URL', 'http://worker:8000', '/activity', {'GET'}),
    'schedule': ('AGENT_URL', 'http://agent:8000', '/schedule', {'GET', 'PUT'}),
    'runs': ('AGENT_URL', 'http://agent:8000', '/runs', {'GET'}),
    'reports': ('AGENT_URL', 'http://agent:8000', '/reports', {'GET'}),
    'run': ('AGENT_URL', 'http://agent:8000', '/run', {'POST'}),
    'openapi': ('CORE_URL', 'http://core:8080', '/v3/api-docs', {'GET'}),
}
SEGMENT = re.compile(r'[A-Za-z0-9_-]+')
UUID_TEXT = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
MAX_REASON = 1000


def core_reason(proposal: dict, report_id: str) -> str:
    """The report's reason, with where it came from, within core's 1000-character limit."""
    suffix = f" (Unter report {report_id[:8]}, {proposal['id']})"
    return proposal['reason'][:MAX_REASON - len(suffix)] + suffix


def detail(response: httpx.Response, fallback: str) -> str:
    try:
        body = response.json()
        return str(body.get('detail') or body.get('message') or fallback)
    except ValueError:
        return fallback


@api.post('/reports/{report_id}/decisions')
async def decide(report_id: str, request: Request):
    """Approve or reject one proposal of a stored report, as the logged-in operator.

    The browser names the proposal; its zone and numbers come from the stored report via the agent,
    so they can't be changed on the way. Approving creates and approves the proposal in core with
    the gateway's login, which is what creates the surge rule or incentive. The agent never does.
    """
    if PUBLISHABLE_KEY:
        require("admin" in roles(request.state.subject))
    if not UUID_TEXT.fullmatch(report_id):
        return JSONResponse({'detail': 'Not found'}, 404)
    raw = await request.body()
    if len(raw) > 16384:
        return JSONResponse({'detail': 'Request too large'}, 413)
    try:
        body = json.loads(raw)
        proposal_id, decision = body['proposal_id'], body['decision']
        assert isinstance(proposal_id, str) and decision in ('approved', 'rejected')
    except (ValueError, KeyError, TypeError, AssertionError):
        return JSONResponse({'detail': 'Send proposal_id and decision (approved or rejected)'}, 422)
    return await apply_decision(report_id, proposal_id, decision)


async def apply_decision(report_id: str, proposal_id: str, decision: str):
    agent = os.getenv('AGENT_URL', 'http://agent:8000')
    core = os.getenv('CORE_URL', 'http://core:8080')
    headers = {'Authorization': basic_header()}
    key = {'report_id': report_id, 'proposal_id': proposal_id}
    try:
        async with httpx.AsyncClient(timeout=30, headers=headers) as client:
            claim = await client.post(agent + '/decisions', json={**key, 'decision': decision})
            if claim.status_code != 200:
                return JSONResponse({'detail': detail(claim, 'Could not record the decision')}, claim.status_code)
            if decision == 'rejected':
                return JSONResponse({'status': 'rejected'})
            claimed = claim.json()
            if claimed['status'] == 'applied':
                return JSONResponse({'status': 'applied', 'core_proposal_id': claimed['core_proposal_id']})
            proposal = claimed['proposal']
            approved = await client.post(core + '/report-approvals', json={
                **key, 'existing_proposal_id': claimed.get('core_proposal_id'),
                'proposal': {'zone': proposal['zone'], 'type': proposal['type'], 'params': proposal['params'],
                             'reason': core_reason(proposal, report_id)}})
            if approved.status_code != 200:
                if 400 <= approved.status_code < 500:
                    await client.put(agent + '/decisions', json={**key, 'status': 'failed',
                        'error': detail(approved, 'Core refused this approval')[:500]})
                # Keep the durable intent: neither network failures nor 5xx responses prove
                # that core did not commit. Retrying always uses the same source key.
                return JSONResponse({'detail': detail(approved, 'Approval is pending. Retry to recover it.')},
                                    approved.status_code if approved.status_code < 500 else 502)
            core_id = approved.json()['id']
            recorded = await client.put(agent + '/decisions', json={**key, 'status': 'applied', 'core_proposal_id': core_id})
            if recorded.status_code != 200:
                return JSONResponse({'detail': 'Core approved the proposal. Retry to synchronize its report status.'}, 503)
            return JSONResponse({'status': 'applied', 'core_proposal_id': core_id})
    except httpx.HTTPError:
        return JSONResponse({'detail': 'Service temporarily unavailable'}, 503)


@api.api_route('/{path:path}', methods=['GET', 'POST', 'PUT', 'PATCH'])
async def forward(path: str, request: Request):
    segments = path.split('/')
    # Plain names and ids only: no '..', empty or encoded segments reach a backend.
    if segments[0] == "internal" or not all(SEGMENT.fullmatch(segment) for segment in segments):
        return JSONResponse({'detail': 'Not found'}, 404)
    if segments[0] in ROUTES:
        env, default, target, methods = ROUTES[segments[0]]
        if len(segments) > 1 or request.method not in methods:
            return JSONResponse({'detail': 'Not found'}, 404)
        base = os.getenv(env, default)
    else:
        base, target = os.getenv('CORE_URL', 'http://core:8080'), '/' + path
    query = request.url.query
    payload = await request.body()
    if len(payload) > 16384:
        return JSONResponse({'detail': 'Request too large'}, 413)
    try:
        async with httpx.AsyncClient(timeout=115) as client:
            extra_headers = {}
            if PUBLISHABLE_KEY:
                query, payload, extra_headers = await ride_access(client, request, segments, payload, UUID_TEXT)
            url = base + target + ('?' + query if query else '')
            response = await client.request(request.method, url, content=payload,
                headers={'Authorization': basic_header(), 'Content-Type': 'application/json', **extra_headers})
        # Backend responses are controlled JSON; never forward service auth challenges.
        return Response(response.content, status_code=response.status_code, media_type='application/json')
    except httpx.HTTPError:
        return JSONResponse({'detail': 'Service temporarily unavailable'}, 503)

app.mount('/api', api)
# The MCP server independently authenticates, including direct internal requests.
# Proxy with the MCP SDK HTTP transport semantics (streamable HTTP, stateless).


@app.api_route('/mcp', methods=['GET', 'POST', 'DELETE'])
async def mcp_proxy(request: Request):
    import hmac
    if not hmac.compare_digest(request.headers.get('authorization', '').encode(), basic_header('ADMIN').encode()):
        return JSONResponse({'detail': 'Authentication required'}, 401,
                            headers={'WWW-Authenticate': 'Basic realm="Unter"'})
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.request(request.method, os.getenv('MCP_URL', 'http://mcp:8000/mcp'),
                content=await request.body(), headers={
                    'Authorization': basic_header('READER'),
                    'Content-Type': request.headers.get('content-type', 'application/json'),
                    'Accept': request.headers.get('accept', 'application/json, text/event-stream'),
                    'MCP-Protocol-Version': request.headers.get('mcp-protocol-version', '2025-06-18'),
                })
        return Response(response.content, status_code=response.status_code,
                        headers={'content-type': response.headers.get('content-type', 'application/json'), 'cache-control': 'no-store'})
    except httpx.HTTPError:
        return JSONResponse({'detail': 'MCP unavailable'}, 503)

web = Path(os.getenv('WEB_ROOT', '/app/web'))
if not web.exists():
    web = Path(__file__).resolve().parents[3] / 'frontend' / 'dist'
app.mount('/', FrontendFiles(directory=web, html=True), name='web')
