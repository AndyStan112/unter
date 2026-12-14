import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException, Request
import jwt
import pytest

from unter import checkout, clerk_auth

RIDER = '1c052566-e10a-42dc-ae6d-23aaca87214c'
TRIP = '92c381c3-728b-4373-84b4-67768a4bd022'


def request(method, query=b''):
    return Request({'type': 'http', 'method': method, 'path': '/api/trips',
                    'query_string': query, 'headers': [], 'state': {'subject': 'user_passenger', 'email': 'rider@example.com'}})


def test_clerk_verifies_signature_issuer_origin_and_session(monkeypatch):
    issuer = 'https://unter.clerk.accounts.dev'
    origin = 'http://localhost:5180'
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(clerk_auth, 'ISSUER', issuer, raising=False)
    monkeypatch.setattr(clerk_auth, 'ORIGINS', {origin})
    monkeypatch.setattr(clerk_auth, 'KEYS', SimpleNamespace(
        get_signing_key_from_jwt=lambda _: SimpleNamespace(key=key.public_key())
    ), raising=False)
    now = int(time.time())
    claims = {'iss': issuer, 'azp': origin, 'sub': 'user_passenger', 'sid': 'sess_1',
              'iat': now, 'nbf': now, 'exp': now + 60}
    assert clerk_auth.verify(jwt.encode(claims, key, algorithm='RS256'))['sub'] == 'user_passenger'
    for override in ({'iss': 'https://other.example'}, {'azp': 'https://other.example'},
                     {'sts': 'pending'}, {'exp': now - 60}):
        with pytest.raises(jwt.InvalidTokenError):
            clerk_auth.verify(jwt.encode(claims | override, key, algorithm='RS256'))


@pytest.mark.asyncio
async def test_passenger_cannot_broaden_trip_filter_or_open_dashboard(monkeypatch):
    import re
    monkeypatch.setattr(clerk_auth, 'account', AsyncMock(return_value={
        'roles': ['passenger'], 'profiles': {'passenger': {'id': RIDER}}}))
    pattern = re.compile(r'[0-9a-f-]{36}')
    valid = request('GET', f'riderId={RIDER}&driverId=other&limit=5'.encode())
    query, _, _ = await clerk_auth.ride_access(None, valid, ['trips'], b'', pattern)
    assert query == f'riderId={RIDER}&limit=5'
    invalid = request('GET', f'riderId={RIDER}&riderId=other'.encode())
    with pytest.raises(HTTPException, match='403'):
        await clerk_auth.ride_access(None, invalid, ['trips'], b'', pattern)
    for path in (['reports'], ['drivers'], ['drivers', TRIP, 'earnings']):
        with pytest.raises(HTTPException, match='403'):
            await clerk_auth.ride_access(None, valid, path, b'', pattern)


@pytest.mark.asyncio
async def test_checkout_enforces_trip_ownership_before_creating_attempt(monkeypatch):
    monkeypatch.setenv('STRIPE_SECRET_KEY', 'sk_test_fake')
    monkeypatch.setenv('STRIPE_WEBHOOK_SECRET', 'whsec_fake')
    monkeypatch.setattr(checkout, 'origin', lambda: 'http://localhost:5180')
    monkeypatch.setattr(checkout, 'profiles', AsyncMock(return_value={'passenger': {'id': RIDER}}))
    core = AsyncMock(return_value={'rider_id': TRIP, 'status': 'AWAITING_PAYMENT', 'paid': False})
    monkeypatch.setattr(checkout, 'core', core)
    with pytest.raises(HTTPException, match='403'):
        await checkout.start_checkout(TRIP, request('POST'))
    assert core.await_count == 1


@pytest.mark.asyncio
async def test_stripe_webhook_rejects_bad_signatures_and_records_only_paid(monkeypatch):
    secret = 'whsec_fake'
    monkeypatch.setenv('STRIPE_WEBHOOK_SECRET', secret)
    record = AsyncMock()
    monkeypatch.setattr(checkout, 'record', record)

    async def deliver(status, valid=True, age=0):
        session = {'currency': 'ron', 'mode': 'payment', 'payment_status': status,
                   'metadata': {'trip_id': TRIP, 'attempt_id': RIDER}, 'id': 'cs_test_valid',
                   'amount_total': 5000}
        raw = json.dumps({'type': 'checkout.session.completed', 'data': {'object': session}}).encode()
        timestamp = str(int(time.time()) - age)
        signed = hmac.new(secret.encode(), timestamp.encode() + b'.' + raw, hashlib.sha256).hexdigest()
        signature = f't={timestamp},v1={signed if valid else "wrong"}'

        async def receive():
            return {'type': 'http.request', 'body': raw}

        incoming = Request({'type': 'http', 'headers': [(b'stripe-signature', signature.encode())]}, receive)
        return await checkout.webhook(incoming)

    with pytest.raises(HTTPException, match='400'):
        await deliver('paid', valid=False)
    with pytest.raises(HTTPException, match='400'):
        await deliver('paid', age=600)
    await deliver('unpaid')
    record.assert_not_awaited()
    assert await deliver('paid') == {'received': True}
    assert record.await_args.args[1] == TRIP
    assert record.await_args.args[3] == 'paid'


@pytest.mark.asyncio
async def test_checkout_uses_locked_fare_and_reuses_attempt(monkeypatch):
    monkeypatch.setenv('STRIPE_SECRET_KEY', 'sk_test_fake')
    monkeypatch.setenv('STRIPE_WEBHOOK_SECRET', 'whsec_fake')
    monkeypatch.setattr(checkout, 'origin', lambda: 'http://localhost:5180')
    monkeypatch.setattr(checkout, 'profiles', AsyncMock(return_value={'passenger': {'id': RIDER}}))
    attempt = {'attempt_id': RIDER, 'session_id': None, 'expires_at': int(time.time()) + 80000}
    trip = {'rider_id': RIDER, 'status': 'AWAITING_PAYMENT', 'paid': False, 'price': '50.25'}
    monkeypatch.setattr(checkout, 'core', AsyncMock(side_effect=[trip, attempt, trip, attempt]))
    writer = AsyncMock()
    monkeypatch.setattr(checkout, 'record', writer)
    session = {'status': 'open', 'url': 'https://checkout.stripe.com/c/pay/cs_test_fake'}
    post = AsyncMock(return_value=SimpleNamespace(is_success=True, json=lambda: session))

    class StripeClient:
        def __init__(self, timeout):
            self.post = post

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

    monkeypatch.setattr(checkout.httpx, 'AsyncClient', StripeClient)
    for _ in range(2):
        assert await checkout.start_checkout(TRIP, request('POST')) == {'url': session['url']}
    first, second = [call.kwargs for call in post.await_args_list]
    assert first == second
    assert first['headers']['Idempotency-Key'] == RIDER
    assert first['data']['line_items[0][price_data][unit_amount]'] == 5025
    # Stripe API 2026-09-30 rejects payment_method_types on Checkout Sessions.
    assert first['data']['allowed_payment_method_types[0]'] == 'card'
    assert not any(key.startswith('payment_method_types') for key in first['data'])
    assert writer.await_count == 2


@pytest.mark.asyncio
async def test_checkout_requires_awaiting_payment_status(monkeypatch):
    monkeypatch.setenv('STRIPE_SECRET_KEY', 'sk_test_fake')
    monkeypatch.setenv('STRIPE_WEBHOOK_SECRET', 'whsec_fake')
    monkeypatch.setattr(checkout, 'origin', lambda: 'http://localhost:5180')
    monkeypatch.setattr(checkout, 'profiles', AsyncMock(return_value={'passenger': {'id': RIDER}}))
    for status in ('REQUESTED', 'ASSIGNED', 'COMPLETED', 'CANCELLED'):
        monkeypatch.setattr(checkout, 'core', AsyncMock(return_value={
            'rider_id': RIDER, 'status': status, 'paid': False, 'price': '20.00'}))
        with pytest.raises(HTTPException, match='409'):
            await checkout.start_checkout(TRIP, request('POST'))


@pytest.mark.asyncio
async def test_trip_creation_sets_require_payment_header_for_passenger_and_admin(monkeypatch):
    import re
    pattern = re.compile(r'[0-9a-f-]{36}')
    body = json.dumps({'rider_id': RIDER, 'pickup': {'lat': 45.75, 'lon': 21.22},
                       'dropoff': {'lat': 45.76, 'lon': 21.23}}).encode()
    for user_roles in (['passenger'], ['passenger', 'admin']):
        monkeypatch.setattr(clerk_auth, 'account', AsyncMock(return_value={
            'roles': user_roles, 'profiles': {'passenger': {'id': RIDER}}}))
        _, _, headers = await clerk_auth.ride_access(None, request('POST'), ['trips'], body, pattern)
        assert headers == {'X-Unter-Require-Payment': 'true'}


def test_stripe_errors_are_summarized_without_request_data():
    import httpx
    response = httpx.Response(400, json={'error': {
        'type': 'invalid_request_error', 'param': 'payment_method_types', 'message': 'no longer supported',
        'request_log_url': 'https://dashboard.stripe.com/x'}})
    summary = checkout.stripe_error(response)
    assert summary == 'invalid_request_error payment_method_types: no longer supported'
    assert checkout.stripe_error(httpx.Response(502, text='<html>')) == 'unreadable response'


def test_sandbox_only_mode_rejects_live_keys(monkeypatch):
    monkeypatch.setenv('STRIPE_TEST_ONLY', 'true')
    monkeypatch.setenv('STRIPE_SECRET_KEY', 'sk_live_fake')
    with pytest.raises(HTTPException, match='sandbox API key'):
        checkout.stripe_key()
    monkeypatch.setenv('STRIPE_SECRET_KEY', 'sk_test_fake')
    assert checkout.stripe_key() == 'sk_test_fake'


@pytest.mark.asyncio
async def test_roles_combine_configured_emails_and_approved_requests(monkeypatch):
    monkeypatch.setenv('CLERK_ADMIN_EMAILS', 'Boss@Example.com')
    monkeypatch.setenv('CLERK_DRIVER_EMAILS', 'boss@example.com driver@example.com')
    found = {'roles': [], 'profiles': {'passenger': {'id': RIDER}, 'driver': {'id': TRIP}}}
    monkeypatch.setattr(clerk_auth, 'core', AsyncMock(return_value=found))

    def state(email):
        return SimpleNamespace(subject='user_1', email=email)

    assert await clerk_auth.roles(None, state('boss@example.com')) == ['passenger', 'driver', 'admin']
    stranger = await clerk_auth.account(None, state('someone@example.com'))
    assert stranger == {'roles': ['passenger'], 'profiles': {'passenger': {'id': RIDER}}}
    assert await clerk_auth.roles(None, state('')) == ['passenger']
    found['roles'] = ['driver']
    assert await clerk_auth.roles(None, state('someone@example.com')) == ['passenger', 'driver']


@pytest.mark.asyncio
async def test_account_is_looked_up_once_per_request(monkeypatch):
    core = AsyncMock(return_value={'roles': ['admin'], 'profiles': {}})
    monkeypatch.setattr(clerk_auth, 'core', core)
    state = SimpleNamespace(subject='user_1', email='')
    assert await clerk_auth.roles(None, state) == ['passenger', 'admin']
    assert await clerk_auth.profiles(None, state) == {}
    assert core.await_count == 1


@pytest.fixture
def clerk_gateway(monkeypatch):
    from fastapi.testclient import TestClient
    from unter import gateway

    monkeypatch.setattr(gateway, 'PUBLISHABLE_KEY', 'pk_test_x')
    monkeypatch.setenv('SERVICE_USERNAME', 'test-service')
    monkeypatch.setenv('SERVICE_PASSWORD', 'test-password')
    calls = []

    class Core:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def request(self, method, url, **kwargs):
            import httpx
            calls.append((method, url.split('8080', 1)[-1], kwargs.get('json'), kwargs.get('params')))
            return httpx.Response(201 if method == 'POST' else 200, json={'ok': True})

    monkeypatch.setattr(gateway.httpx, 'AsyncClient', Core)
    roles = {'value': ['passenger']}
    monkeypatch.setattr(gateway, 'roles', AsyncMock(side_effect=lambda *_: roles['value']))
    state = {'subject': 'user_1', 'email': 'asker@example.com'}

    class Session:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            scope.setdefault('state', {}).update(state)
            await self.app(scope, receive, send)

    original = list(gateway.api.user_middleware)
    gateway.api.user_middleware.clear()
    gateway.api.middleware_stack = None
    gateway.api.add_middleware(Session)
    yield TestClient(gateway.app), calls, roles, state
    gateway.api.user_middleware[:] = original
    gateway.api.middleware_stack = None


def test_role_request_uses_the_session_identity_not_the_body(clerk_gateway):
    client, calls, _, state = clerk_gateway
    response = client.post('/api/role-requests', json={
        'role': 'admin', 'note': 'ops', 'subject': 'user_evil', 'email': 'boss@example.com'})
    assert response.status_code == 201
    assert calls[-1][:3] == ('POST', '/internal/role-requests', {
        'subject': 'user_1', 'email': 'asker@example.com', 'role': 'admin', 'note': 'ops'})
    assert client.post('/api/role-requests', json={'role': 'owner'}).status_code == 422
    state['email'] = ''
    assert client.post('/api/role-requests', json={'role': 'driver'}).status_code == 409
    assert client.get('/api/role-requests/mine').status_code == 200
    assert calls[-1][3] == {'subject': 'user_1'}


def test_only_admins_list_and_decide_role_requests(clerk_gateway):
    client, calls, roles, _ = clerk_gateway
    path = f'/api/role-requests/{TRIP}/decision'
    assert client.get('/api/role-requests').status_code == 403
    assert client.post(path, json={'decision': 'approved'}).status_code == 403
    assert calls == []
    roles['value'] = ['passenger', 'admin']
    assert client.get('/api/role-requests?status=pending').status_code == 200
    assert client.post(path, json={'decision': 'maybe'}).status_code == 422
    assert client.post(path, json={'decision': 'approved'}).is_success
    assert calls[-1][:3] == ('POST', f'/internal/role-requests/{TRIP}/decision',
                             {'decision': 'approved', 'decided_by': 'asker@example.com'})


def test_only_admins_list_and_complete_refunds(clerk_gateway):
    client, calls, roles, _ = clerk_gateway
    assert client.get('/api/refunds').status_code == 403
    assert client.post(f'/api/refunds/{TRIP}/complete').status_code == 403
    assert calls == []
    roles['value'] = ['passenger', 'admin']
    assert client.get('/api/refunds?status=PENDING').status_code == 200
    assert calls[-1][1] == '/internal/payments/refunds'
    assert calls[-1][3] == {'status': 'PENDING'}
    assert client.get('/api/refunds?status=OTHER').status_code == 422
    assert client.post(f'/api/refunds/{TRIP}/complete').is_success
    assert calls[-1][:3] == ('POST', f'/internal/payments/{TRIP}/refund', {'refunded_by': 'asker@example.com'})


def test_required_sign_in_fails_closed_without_basic_auth():
    import base64
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from unter.gateway import SignInRequired

    inner = FastAPI()
    inner.get('/trips')(lambda: {'leaked': True})
    inner.add_middleware(SignInRequired)
    client = TestClient(inner)
    admin = 'Basic ' + base64.b64encode(b'test-admin:test-admin-password').decode()
    for headers in ({}, {'Authorization': admin}):
        response = client.get('/trips', headers=headers)
        assert response.status_code == 503 and 'leaked' not in response.text
        assert 'www-authenticate' not in response.headers
