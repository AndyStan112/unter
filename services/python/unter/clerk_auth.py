"""Clerk session verification and the public ride API's ownership rules."""
import base64
import json
import os
import re
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import HTTPException, Request
from starlette.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .auth import basic_header

PUBLISHABLE_KEY = os.getenv('CLERK_PUBLISHABLE_KEY', '')
ORIGINS = frozenset(os.getenv('CLERK_ALLOWED_ORIGINS', '').split())
if PUBLISHABLE_KEY:
    encoded = PUBLISHABLE_KEY.split('_', 2)[2]
    domain = base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)).decode()
    if not re.fullmatch(r'[A-Za-z0-9.-]+\.[A-Za-z]+\$', domain) or not ORIGINS:
        raise RuntimeError('Configure the Clerk publishable key and allowed origins')
    ISSUER = 'https://' + domain[:-1]
    KEYS = jwt.PyJWKClient(ISSUER + '/.well-known/jwks.json', timeout=5)


def verify(token: str) -> dict:
    claims = jwt.decode(token, KEYS.get_signing_key_from_jwt(token).key, algorithms=['RS256'],
                        issuer=ISSUER, options={'require': ['exp', 'iat', 'nbf', 'iss', 'sub', 'sid', 'azp'],
                                                'verify_aud': False}, leeway=5)
    if claims['azp'] not in ORIGINS or claims.get('sts', 'active') != 'active':
        raise jwt.InvalidTokenError('Invalid session')
    return claims


class ClerkAuth:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        headers = Request(scope).headers
        token = headers.get('authorization', '').removeprefix('Bearer ')
        try:
            if not headers.get('authorization', '').startswith('Bearer ') or len(token) > 8192:
                raise jwt.InvalidTokenError()
            claims = await run_in_threadpool(verify, token)
        except jwt.PyJWKClientConnectionError:
            return await JSONResponse({'detail': 'Clerk temporarily unavailable'}, 503)(scope, receive, send)
        except jwt.PyJWTError:
            return await JSONResponse({'detail': 'Authentication required'}, 401)(scope, receive, send)
        email = claims.get('email')
        scope.setdefault('state', {}).update(
            subject=claims['sub'], email=email.strip().lower() if isinstance(email, str) else '')

        async def secured_send(message):
            if message['type'] == 'http.response.start':
                message.setdefault('headers', []).append((b'cache-control', b'no-store'))
            await send(message)

        await self.app(scope, receive, secured_send)


def listed_roles(email: str) -> set[str]:
    """Roles granted by configuration: the bootstrap admins and drivers, by verified email.

    Clerk puts no email in session tokens by default: the instance's session token must
    add `"email": "{{user.primary_email_address}}"`. Clerk only lets a verified address
    be primary. Without the claim, only approved role requests grant roles.
    """
    return {role for role, setting in [('driver', 'CLERK_DRIVER_EMAILS'), ('admin', 'CLERK_ADMIN_EMAILS')]
            if email and email in os.getenv(setting, '').lower().split()}


def core_url() -> str:
    return os.getenv('CORE_URL', 'http://core:8080')


async def core(client: httpx.AsyncClient, method: str, path: str, **kwargs):
    response = await client.request(method, core_url() + path,
                                    headers={'Authorization': basic_header(), **kwargs.pop('headers', {})}, **kwargs)
    if not response.is_success:
        raise HTTPException(response.status_code if response.status_code < 500 else 502,
                            'Ride service rejected the request')
    return response.json()


async def account(client: httpx.AsyncClient, state) -> dict:
    """The signed-in account's roles and ride profiles, looked up once per request."""
    cached = getattr(state, 'account', None)
    if cached is None:
        found = await core(client, 'GET', '/internal/accounts', headers={'X-Unter-Clerk-Subject': state.subject})
        granted = listed_roles(getattr(state, 'email', '')) | set(found['roles'])
        allowed = ['passenger', *(role for role in ('driver', 'admin') if role in granted)]
        cached = state.account = {'roles': allowed, 'profiles': {
            role: entry for role, entry in found['profiles'].items() if role in allowed}}
    return cached


async def roles(client: httpx.AsyncClient, state) -> list[str]:
    return (await account(client, state))['roles']


async def profiles(client: httpx.AsyncClient, state) -> dict:
    return (await account(client, state))['profiles']


def require(condition):
    if not condition:
        raise HTTPException(403, 'You do not have access to this resource')


def body_object(payload: bytes) -> dict:
    try:
        body = json.loads(payload)
        if isinstance(body, dict):
            return body
    except (ValueError, UnicodeError):
        pass
    raise HTTPException(422, 'Expected a JSON object')


async def ride_access(client, request, segments, payload, uuid_pattern):
    """Authorize the exact route and return a canonical query/body for the backend."""
    resource, *tail = segments
    method = request.method
    subject = request.state.subject
    allowed = await roles(client, request.state)
    query = request.url.query
    headers = {}

    if method == 'GET' and segments in (['zones'], ['push-key']):
        return query, payload, headers
    if method == 'POST' and not tail and resource in ('riders', 'drivers'):
        require(resource == 'riders' or 'driver' in allowed)
        return '', payload, {'X-Unter-Clerk-Subject': subject}
    if method == 'POST' and segments == ['trips']:
        headers['X-Unter-Require-Payment'] = 'true'
    if 'admin' in allowed:
        return query, payload, headers

    entries = await profiles(client, request.state)
    rider = entries.get('passenger', {}).get('id')
    driver = entries.get('driver', {}).get('id')
    path_id = tail[0] if tail else None
    action = tail[1:] if tail else []
    if method == 'POST' and segments == ['ride-plan']:
        body = body_object(payload)
        payload = json.dumps({**body, 'rider_id': rider}).encode()
    elif segments == ['trips'] and method == 'GET':
        filters = request.query_params
        keys = [key for key, owner in [('riderId', rider), ('driverId', driver)]
                if owner and filters.getlist(key) == [owner]]
        require(len(keys) == 1)
        key = keys[0]
        query = urlencode({key: filters[key], 'limit': filters.get('limit', '20')})
    elif method == 'POST' and segments == ['trips']:
        body = body_object(payload)
        require(rider and body.get('rider_id') == rider)
        payload = json.dumps({**body, 'rider_id': rider}).encode()
    elif resource == 'trips' and path_id and uuid_pattern.fullmatch(path_id):
        if method == 'GET' and not action:
            trip = await core(client, 'GET', '/trips/' + path_id)
            require((rider and trip['rider_id'] == rider) or (driver and trip['driver_id'] == driver))
        elif method == 'POST' and action in (['cancel'], ['pickup'], ['complete']):
            key, owner = ('rider_id', rider) if action == ['cancel'] else ('driver_id', driver)
            require(owner and body_object(payload).get(key) == owner)
            payload = json.dumps({key: owner}).encode()
        else:
            require(False)
    elif resource == 'offers' and method == 'POST' and action in (['accept'], ['reject']):
        require(driver and body_object(payload).get('driver_id') == driver)
        payload = json.dumps({'driver_id': driver}).encode()
    elif resource == 'riders' and method == 'GET' and action in ([], ['discounts']):
        require(rider and path_id == rider)
    elif resource == 'drivers' and (
        (method == 'GET' and action in ([], ['offer'], ['earnings'])) or
        (method == 'POST' and action in (['location'], ['online'], ['offline']))
    ):
        require(driver and path_id == driver)
    elif method == 'POST' and segments in (['push-subscriptions'], ['push-unsubscribe']):
        body = body_object(payload)
        role, profile_id = body.get('role'), body.get('profile_id')
        require(isinstance(role, str) and role in entries and profile_id == entries[role]['id'])
    else:
        require(False)
    return query, payload, headers
