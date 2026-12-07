"""Server-created Stripe Checkout sessions and authenticated payment events."""
from decimal import Decimal
import hashlib
import hmac
import json
import logging
import os
import time

import httpx
from fastapi import HTTPException, Request

from .clerk_auth import ORIGINS, core, profiles, require

log = logging.getLogger(__name__)

STRIPE = 'https://api.stripe.com/v1/checkout/sessions'


def stripe_key():
    key = os.getenv('STRIPE_SECRET_KEY', '')
    if os.getenv('STRIPE_TEST_ONLY') == 'true' and not key.startswith(('sk_test_', 'rk_test_')):
        raise HTTPException(503, 'Stripe Checkout requires a sandbox API key')
    return key



def origin():
    value = os.getenv('UNTER_PUBLIC_ORIGIN', '').rstrip('/')
    if value not in ORIGINS:
        raise HTTPException(503, 'Payment return origin is not configured')
    return value


async def record(client, trip_id, session, state):
    return await core(client, 'PUT', '/internal/payments/' + trip_id, json={
        'attempt_id': session['metadata']['attempt_id'],
        'session_id': session['id'],
        'amount': session['amount_total'],
        'state': state,
    })


def stripe_error(response: httpx.Response) -> str:
    """Stripe's error type, parameter and message: never request data or keys."""
    try:
        error = response.json().get('error') or {}
        return f"{error.get('type')} {error.get('param') or ''}: {str(error.get('message'))[:300]}"
    except (ValueError, AttributeError):
        return 'unreadable response'


async def start_checkout(trip_id, request: Request):
    key = stripe_key()
    if not key or not os.getenv('STRIPE_WEBHOOK_SECRET'):
        raise HTTPException(503, 'Stripe Checkout and its webhook must be configured')
    return_origin = origin()
    async with httpx.AsyncClient(timeout=12) as client:
        accounts = await profiles(client, request.state)
        trip = await core(client, 'GET', '/trips/' + trip_id)
        require(accounts.get('passenger', {}).get('id') == trip['rider_id'])
        if trip['status'] != 'COMPLETED' or trip['paid']:
            raise HTTPException(409, 'This trip does not have an outstanding fare')
        amount = int(Decimal(str(trip['price'])) * 100)
        headers = {'Authorization': f'Bearer {key}'}
        for _ in range(2):
            attempt = await core(client, 'POST', '/internal/payments/' + trip_id)
            if attempt['session_id']:
                response = await client.get(STRIPE + '/' + attempt['session_id'], headers=headers)
            else:
                # The attempt and its parameters outlive gateway restarts. Never reuse
                # an unconfirmed key after Stripe could have removed its idempotency record.
                if attempt['expires_at'] - time.time() < 1860:
                    raise HTTPException(409, 'Waiting for Stripe to close the previous Checkout attempt')
                response = await client.post(STRIPE, headers={**headers, 'Idempotency-Key': attempt['attempt_id']}, data={
                    'mode': 'payment',
                    'expires_at': attempt['expires_at'],
                    # payment_method_types was removed from Checkout Sessions in Stripe API 2026-09-30.
                    'allowed_payment_method_types[0]': 'card',
                    'line_items[0][price_data][currency]': 'ron',
                    'line_items[0][price_data][unit_amount]': amount,
                    'line_items[0][price_data][product_data][name]': 'Unter ride',
                    'line_items[0][quantity]': 1,
                    'metadata[trip_id]': trip_id,
                    'metadata[attempt_id]': attempt['attempt_id'],
                    'success_url': return_origin + '/ride/passenger?checkout=success',
                    'cancel_url': return_origin + '/ride/passenger?checkout=cancelled',
                })
            if not response.is_success:
                log.warning('Stripe Checkout refused (%s): %s', response.status_code, stripe_error(response))
                raise HTTPException(503, 'Stripe could not open Checkout. Please retry.')
            session = response.json()
            if session['status'] == 'expired':
                await record(client, trip_id, session, 'expired')
                continue
            if session['status'] != 'open':
                raise HTTPException(409, 'Stripe is confirming this payment')
            await record(client, trip_id, session, 'open')
            return {'url': session['url']}
        raise HTTPException(409, 'Please retry to open a new Checkout session')


def verified_event(raw: bytes, signature: str, secret: str):
    try:
        fields = [part.split('=', 1) for part in signature.split(',')]
        stamp = next(value for name, value in fields if name == 't')
        digest = hmac.new(secret.encode(), stamp.encode() + b'.' + raw, hashlib.sha256).hexdigest()
        if abs(time.time() - int(stamp)) > 300 or not any(
            name == 'v1' and hmac.compare_digest(digest.encode(), value.encode()) for name, value in fields
        ):
            raise ValueError()
        return json.loads(raw)
    except (ValueError, StopIteration, UnicodeError):
        raise HTTPException(400, 'Invalid Stripe webhook') from None


async def webhook(request: Request):
    secret = os.getenv('STRIPE_WEBHOOK_SECRET')
    if not secret:
        raise HTTPException(503, 'Stripe webhook not configured')
    chunks = bytearray()
    async for chunk in request.stream():
        chunks.extend(chunk)
        if len(chunks) > 256000:
            raise HTTPException(413, 'Stripe event too large')
    event = verified_event(bytes(chunks), request.headers.get('stripe-signature', ''), secret)
    if os.getenv('STRIPE_TEST_ONLY') == 'true' and event.get('livemode') is not False:
        raise HTTPException(400, 'Expected a Stripe sandbox event')
    state = {'checkout.session.completed': 'paid', 'checkout.session.async_payment_succeeded': 'paid',
             'checkout.session.expired': 'expired'}.get(event['type'])
    if state:
        session = event['data']['object']
        trip_id = session.get('metadata', {}).get('trip_id')
        from uuid import UUID
        try:
            if not trip_id or str(UUID(trip_id)) != trip_id or not session['metadata'].get('attempt_id'):
                return {'received': True}
        except ValueError:
            return {'received': True}
        if session['currency'] == 'ron' and session['mode'] == 'payment' and (
            state == 'expired' or session['payment_status'] == 'paid'
        ):
            async with httpx.AsyncClient(timeout=10) as client:
                try:
                    await record(client, trip_id, session, state)
                except HTTPException as error:
                    if state != 'expired' or error.status_code != 409:
                        raise
    return {'received': True}
