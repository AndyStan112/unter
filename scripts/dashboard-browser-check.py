#!/usr/bin/env python3
"""Drive the dashboard's rider pages in a headless Chromium browser (rider-discount-plan.md, step 7).

Overview, Reports → Riders (no approve/reject), Schedule & runs per kind, and the Discounts page: a
limit named before saving, the confirmation with old and new values, and a saved policy version.
Screenshots go to .local/dashboard-*.png. Restores the policy values it changes (as a new version).

    BROWSER=chromium-browser UNTER_URL=http://localhost:5180 uv run --project services/python python scripts/dashboard-browser-check.py

Like ride-browser-check.py, it needs a browser and a fake-mode stack, and isn't run in CI.
"""
import asyncio
import base64
import json
import os
import subprocess
import tempfile
from pathlib import Path
import httpx
from dotenv import load_dotenv
from websockets.asyncio.client import connect
load_dotenv()
BASE = os.getenv('UNTER_URL', 'http://localhost:5180').rstrip('/')
PORT = 9352
OUT = Path('.local')
AUTH = 'Basic ' + base64.b64encode(f"{os.environ['ADMIN_USERNAME']}:{os.environ['ADMIN_PASSWORD']}".encode()).decode()


class Page:
    def __init__(self, ws):
        self.ws, self.seq, self.pending = ws, 0, {}
        self.task = asyncio.create_task(self.read())

    async def read(self):
        async for raw in self.ws:
            message = json.loads(raw)
            if 'id' in message:
                future = self.pending.pop(message['id'], None)
                if future and not future.done():
                    future.set_exception(RuntimeError(message['error'])) if 'error' in message else future.set_result(message.get('result', {}))
            elif message.get('method') == 'Fetch.requestPaused':
                p = message['params']; headers = p['request']['headers']
                if p['request']['url'].startswith(BASE + '/'):
                    headers['Authorization'] = AUTH
                self.seq += 1
                await self.ws.send(json.dumps({'id': self.seq, 'method': 'Fetch.continueRequest', 'params': {
                    'requestId': p['requestId'], 'headers': [{'name': k, 'value': str(v)} for k, v in headers.items()]}}))

    async def command(self, method, params=None):
        self.seq += 1; seq = self.seq
        future = asyncio.get_running_loop().create_future(); self.pending[seq] = future
        await self.ws.send(json.dumps({'id': seq, 'method': method, 'params': params or {}}))
        return await asyncio.wait_for(future, 30)

    async def evaluate(self, expression):
        result = await self.command('Runtime.evaluate', {'expression': expression, 'returnByValue': True, 'awaitPromise': True})
        assert 'exceptionDetails' not in result, result['exceptionDetails']
        return result.get('result', {}).get('value')

    async def wait_text(self, text):
        for _ in range(100):
            if await self.evaluate(f'document.body.innerText.toLowerCase().includes({json.dumps(text.lower())})'):
                return
            await asyncio.sleep(.2)
        print(await self.evaluate('document.body.innerText.slice(0, 3000)'))
        raise AssertionError('text not shown: ' + text)

    async def go(self, path, text):
        await self.command('Page.navigate', {'url': BASE + path})
        await self.wait_text(text)
        await asyncio.sleep(1.5)  # the loading animation and fonts

    async def shot(self, name):
        height = await self.evaluate('Math.min(document.documentElement.scrollHeight, 4000)')
        await self.command('Emulation.setDeviceMetricsOverride', {'width': 1400, 'height': height, 'deviceScaleFactor': 1, 'mobile': False})
        await asyncio.sleep(.5)
        data = (await self.command('Page.captureScreenshot', {'format': 'png'}))['data']
        (OUT / f'dashboard-{name}.png').write_bytes(base64.b64decode(data))
        await self.command('Emulation.setDeviceMetricsOverride', {'width': 1400, 'height': 1000, 'deviceScaleFactor': 1, 'mobile': False})

    async def click(self, label):
        found = await self.evaluate(f"""(()=>{{const b=[...document.querySelectorAll('button')].find(b=>b.textContent.trim()==={json.dumps(label)} && !b.disabled);
            if(!b) return false; b.scrollIntoView({{block:'center'}}); b.click(); return true}})()""")
        assert found, 'no enabled button ' + label

    async def fill(self, label, value):
        ok = await self.evaluate(f"""(()=>{{const l=[...document.querySelectorAll('label')].find(l=>l.textContent.replace('*','').trim()==={json.dumps(label)});
          if(!l) return false; const input=document.getElementById(l.htmlFor);
          Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,{json.dumps(value)});
          input.dispatchEvent(new Event('input',{{bubbles:true}})); return true}})()""")
        assert ok, 'no field ' + label


async def main():
    async with httpx.AsyncClient(base_url=BASE, headers={'Authorization': AUTH, 'X-Unter-Request': '1'}, timeout=120) as api:
        before = (await api.get('/api/discount-policy')).json()
        if not (await api.get('/api/reports', params={'kind': 'riders'})).json():
            run = await api.post('/api/run', params={'kind': 'riders'})
            assert run.status_code == 200, run.text
        profile = tempfile.mkdtemp(prefix='unter-edge-')
        OUT.mkdir(exist_ok=True)
        browser = subprocess.Popen([os.getenv('BROWSER', 'chromium-browser'), '--headless=new', '--no-sandbox', '--disable-gpu', '--hide-scrollbars', f'--remote-debugging-port={PORT}',
                                    f'--user-data-dir={profile}', 'about:blank'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            async with httpx.AsyncClient() as http:
                for _ in range(50):
                    try:
                        await http.get(f'http://localhost:{PORT}/json/version'); break
                    except httpx.HTTPError:
                        await asyncio.sleep(.2)
                target = (await http.put(f'http://localhost:{PORT}/json/new?about:blank')).json()
            async with connect(target['webSocketDebuggerUrl'], max_size=50_000_000) as ws:
                page = Page(ws)
                await page.command('Fetch.enable', {'patterns': [{'urlPattern': BASE + '/*'}]})
                await page.command('Emulation.setDeviceMetricsOverride', {'width': 1400, 'height': 1000, 'deviceScaleFactor': 1, 'mobile': False})
                await page.go('/', 'Riders and discounts'); await page.shot('overview')
                await page.go('/reports?kind=riders', 'How riders and discounts are doing'); await page.shot('reports-riders')
                assert not await page.evaluate("[...document.querySelectorAll('button')].some(b=>/^(Approve|Reject)$/.test(b.textContent.trim()))")
                await page.go('/schedule', 'Rider report'); await page.shot('schedule')
                await page.go('/discounts', 'Version ' + str(before['id'])); await page.shot('discounts')
                # A mistake is named before saving; a change is confirmed with old and new values.
                await page.fill('Tier 2 from', '100'); await page.click('Save policy')
                await page.wait_text('Tier 2 from must be above 150')
                await page.fill('Tier 2 from', '300'); await page.fill('Tier 1 cap per trip', '2.5'); await page.click('Save policy')
                await page.wait_text('Tier 1 cap per trip: 3.00 RON → 2.50 RON'); await page.shot('discounts-confirm')
                await page.click('Confirm')
                await page.wait_text('Discount policy saved.')
                after = (await api.get('/api/discount-policy')).json()
                assert after['id'] > before['id'] and after['tier1_max_ron'] == 2.5, after
                await page.wait_text('Version ' + str(after['id']))
                print('PASS: overview, rider reports (no approve/reject), schedule per kind, discounts page: '
                      'limit named before saving, confirmation with old and new values, new version saved')
        finally:
            browser.terminate()
            restored = {k: v for k, v in before.items() if k not in ('id', 'created_at')}
            assert (await api.put('/api/discount-policy', json=restored)).status_code == 200

asyncio.run(main())
