// Selbsttest der gebauten HTML-Datei in einer echten Browser-Umgebung (headless Chromium).
// Prüft: Laden per file://, Bahnhofssuche, Abfrage über Range-Requests, Ergebnisvergleich.
//
// Ausführen:  node webapp/standalone/selftest.mjs
// Voraussetzung: verspaetungen_browser.html wurde vorher gebaut (build.py) und
// chromium ist im PATH (bzw. CHROME_BIN gesetzt).
import { spawn } from 'node:child_process'
import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const HTML = new URL('./verspaetungen_browser.html', import.meta.url).pathname
const profile = mkdtempSync(join(tmpdir(), 'chromeprof_'))
const port = 9333
const chrome = spawn(process.env.CHROME_BIN || 'chromium', [
  '--headless=new', '--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
  `--user-data-dir=${profile}`, `--remote-debugging-port=${port}`,
  '--allow-file-access-from-files', 'about:blank',
], { stdio: 'ignore' })

const sleep = (ms) => new Promise(r => setTimeout(r, ms))

async function wsUrl() {
  for (let i = 0; i < 60; i++) {
    try {
      const r = await fetch(`http://127.0.0.1:${port}/json/list`)
      const list = await r.json()
      const page = list.find(t => t.type === 'page')
      if (page) return page.webSocketDebuggerUrl
    } catch {}
    await sleep(250)
  }
  throw new Error('Chromium DevTools nicht erreichbar')
}

const ws = new WebSocket(await wsUrl())
await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej })
let id = 0
const pending = new Map()
ws.onmessage = (ev) => {
  const msg = JSON.parse(ev.data)
  if (msg.id && pending.has(msg.id)) { pending.get(msg.id)(msg); pending.delete(msg.id) }
}
function send(method, params = {}) {
  const mid = ++id
  return new Promise((res) => { pending.set(mid, res); ws.send(JSON.stringify({ id: mid, method, params })) })
}
async function evalJs(expression, awaitPromise = true) {
  const r = await send('Runtime.evaluate', { expression, awaitPromise, returnByValue: true })
  if (r.result?.exceptionDetails) throw new Error(JSON.stringify(r.result.exceptionDetails))
  return r.result?.result?.value
}

await send('Page.enable')
await send('Runtime.enable')
await send('Console.enable')
const consoleLines = []
ws.addEventListener('message', (ev) => {
  const m = JSON.parse(ev.data)
  if (m.method === 'Runtime.consoleAPICalled') {
    consoleLines.push(m.params.args.map(a => a.value ?? a.description ?? '').join(' '))
  }
})

console.log('lade Datei per file:// …')
await send('Page.navigate', { url: 'file://' + HTML })
await sleep(1500)

const ready = await evalJs(`new Promise(res => {
  const t0 = Date.now();
  const iv = setInterval(() => {
    const hint = document.getElementById('metaHint')?.textContent || '';
    if (!hint.startsWith('Lade') || Date.now() - t0 > 30000) { clearInterval(iv); res(hint) }
  }, 200)
})`)
console.log('meta hint:', ready)

const n = await evalJs(`window.__STATIONS__.length`)
console.log('stations:', n)

// Bahnhofssuche prüfen
const found = await evalJs(`(() => {
  const inp = document.getElementById('from'); inp.value = 'Frankfurt (Main) Hbf';
  inp.dispatchEvent(new Event('input')); inp.dispatchEvent(new Event('focus'));
  return new Promise(r => setTimeout(() => {
    const items = [...document.querySelectorAll('#fromList .suggest-item')].map(e => e.firstChild.textContent);
    r(items.slice(0,3));
  }, 300));
})()`)
console.log('suggestions:', JSON.stringify(found))

// Abfrage
console.log('starte Abfrage 2.–4.11.2026 …')
const t0 = Date.now()
const res = await evalJs(`(async () => {
  document.getElementById('from').value = 'Frankfurt (Main) Hbf';
  document.getElementById('to').value = 'Berlin Hauptbahnhof';
  document.getElementById('start').value = '2026-11-02';
  document.getElementById('end').value = '2026-11-04';
  document.getElementById('mindelay').value = '1';
  document.getElementById('run').click();
  const t0 = Date.now();
  while (Date.now() - t0 < 600000) {
    await new Promise(r => setTimeout(r, 500));
    const sum = document.getElementById('summary');
    const msg = document.getElementById('messages').textContent;
    if (sum.style.display !== 'none') break;
    if (msg.includes('Fehler')) break;
  }
  const cards = [...document.querySelectorAll('#stats .stat')].map(e => e.textContent.trim());
  const rows = [...document.querySelectorAll('#tbl tbody tr')].slice(0, 3).map(tr =>
      [...tr.children].slice(0, 9).map(td => td.textContent.trim()));
  return { cards, rows, note: document.getElementById('tableNote').textContent,
           errors: document.getElementById('messages').textContent };
})()`)
console.log('elapsed', ((Date.now()-t0)/1000).toFixed(1), 's')
console.log('cards:', JSON.stringify(res.cards))
console.log('rows:', JSON.stringify(res.rows))
console.log('note:', res.note)
if (res.errors) console.log('messages:', res.errors)
if (consoleLines.length) console.log('console:', consoleLines.slice(0,10))

const shot = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true })
if (shot.result?.data) {
  const { writeFileSync } = await import('node:fs')
  writeFileSync('/tmp/standalone_shot.png', Buffer.from(shot.result.data, 'base64'))
  console.log('screenshot: /tmp/standalone_shot.png')
}
chrome.kill('SIGKILL')
process.exit(0)
