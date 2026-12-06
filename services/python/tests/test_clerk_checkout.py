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
                    'query_string': query, 'headers': [], 'state': {'subject': 'user_passenger'}})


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
    assert clerk_auth.verify(jwt.encode(claims, key, algorithm='RS256')) == 'user_passenger'
    for override in ({'iss': 'https://other.example'}, {'azp': 'https://other.example'},
                     {'sts': 'pending'}, {'exp': now - 60}):
        with pytest.raises(jwt.InvalidTokenError):
            clerk_auth.verify(jwt.encode(claims | override, key, algorithm='RS256'))


@pytest.mark.asyncio
async def test_passenger_cannot_broaden_trip_filter_or_open_dashboard(monkeypatch):
    import re
    monkeypatch.setattr(clerk_auth, 'profiles', AsyncMock(return_value={'passenger': {'id': RIDER}}))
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
    core = AsyncMock(return_value={'rider_id': TRIP, 'status': 'COMPLETED', 'paid': False})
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
    trip = {'rider_id': RIDER, 'status': 'COMPLETED', 'paid': False, 'price': '50.25'}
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
    assert writer.await_count == 2


def test_sandbox_only_mode_rejects_live_keys(monkeypatch):
    monkeypatch.setenv('STRIPE_TEST_ONLY', 'true')
    monkeypatch.setenv('STRIPE_SECRET_KEY', 'sk_live_fake')
    with pytest.raises(HTTPException, match='sandbox API key'):
        checkout.stripe_key()
    monkeypatch.setenv('STRIPE_SECRET_KEY', 'sk_test_fake')
    assert checkout.stripe_key() == 'sk_test_fake'
