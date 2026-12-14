#!/usr/bin/env node
import fs from 'fs';
import path from 'path';

const args = process.argv.slice(2);

let project = process.env.TRAE_BRIDGE_PROJECT || '';
let useStdin = false;
let positionalPrompt = '';

for (let i = 0; i < args.length; i++) {
  if (args[i] === '--project' && i + 1 < args.length) {
    project = args[++i];
  } else if (args[i] === '--prompt-stdin') {
    useStdin = true;
  } else if (!args[i].startsWith('--') && !positionalPrompt) {
    positionalPrompt = args[i];
  }
}

let prompt = positionalPrompt;
if (useStdin) {
  prompt = fs.readFileSync(0, 'utf8');
}
prompt = (prompt || '').trim();
if (!prompt) {
  console.log(JSON.stringify({ ok: false, error: 'empty prompt' }));
  process.exit(1);
}

const port = process.env.TRAE_CDP_PORT || '9335';
let targets = [];
try {
  targets = await (await fetch('http://127.0.0.1:' + port + '/json/list')).json();
} catch (e) {
  console.log(JSON.stringify({ ok: false, error: 'cdp_unreachable: ' + String(e) }));
  process.exit(1);
}

const pages = targets.filter((x) => x.type === 'page' && x.webSocketDebuggerUrl);
let target = null;
if (project) {
  const low = project.toLowerCase();
  target = pages.find((x) => (x.title || '').toLowerCase().includes(low));
}
if (!target) {
  target = pages.find((x) => x.title && x.title.startsWith('Agent')) || pages[0];
}
if (!target) {
  console.log(JSON.stringify({ ok: false, error: 'no Trae CN CDP page target found' }));
  process.exit(1);
}

const ws = new WebSocket(target.webSocketDebuggerUrl);
let id = 1;
const q = new Map();
ws.addEventListener('message', (e) => {
  const m = JSON.parse(e.data);
  if (m.id && q.has(m.id)) {
    q.get(m.id)(m);
    q.delete(m.id);
  }
});
await new Promise((r, j) => {
  ws.addEventListener('open', r);
  ws.addEventListener('error', j);
});

const cdp = (m, pa = {}) =>
  new Promise((r) => {
    const i = id++;
    q.set(i, r);
    ws.send(JSON.stringify({ id: i, method: m, params: pa }));
  });
const ev = async (ex) =>
  (await cdp('Runtime.evaluate', { expression: ex, awaitPromise: true, returnByValue: true })).result?.result?.value;

const clickAt = async (x, y) => {
  await cdp('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', clickCount: 1 });
  await cdp('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1 });
};

// Click New Task if available so each API request gets a clean conversation
const newTaskCoord = await ev(`(() => {
  const btn = [...document.querySelectorAll('button, [role="button"], div, span')]
    .find(e => e.offsetParent !== null && /^(新任务|New Task)$/i.test((e.innerText || '').trim()));
  if (!btn) return null;
  const r = btn.getBoundingClientRect();
  return r.width > 0 ? { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) } : null;
})()`);
if (newTaskCoord) {
  await clickAt(newTaskCoord.x, newTaskCoord.y);
  await new Promise((r) => setTimeout(r, 400));
}

const box = await ev(`(() => {
  const e = document.querySelector('.chat-input-v2-input-box-editable')
    || [...document.querySelectorAll('[contenteditable=true]')].find(x => x.offsetParent !== null);
  if (!e) return null;
  const r = e.getBoundingClientRect();
  return r.width > 0 ? { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) } : null;
})()`);

if (!box) {
  console.log(JSON.stringify({
    ok: false,
    error: 'no_editor_in_trae_ui (please open the AI chat panel in Trae CN and log in)',
    text: '',
    session: '',
    target: target.title || '',
    typed: 'no editor',
  }));
  ws.close();
  process.exit(0);
}

const baselineCount = await ev(`document.querySelectorAll('.turn__agent-row--response .turn__agent-message').length`) || 0;

await clickAt(box.x, box.y);
await new Promise((r) => setTimeout(r, 150));
await cdp('Input.insertText', { text: prompt });
await new Promise((r) => setTimeout(r, 250));
await cdp('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13 });
await cdp('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13 });

let answer = '';
let lastSeen = '';
let stableHits = 0;

for (let i = 0; i < 60; i++) {
  await new Promise((r) => setTimeout(r, 1200));
  const snap = await ev(`(() => {
    const rows = [...document.querySelectorAll('.turn__agent-row--response .turn__agent-message')];
    if (rows.length <= ${baselineCount}) return { text: '', generating: true, hasFinish: false };
    const latest = rows[rows.length - 1];
    const finishSum = latest.querySelector('.core-finish-card__summary .markdown-renderer');
    const md = latest.querySelectorAll('.markdown-renderer');
    const text = (finishSum ? finishSum.innerText : (md.length ? md[md.length - 1].innerText : latest.innerText) || '').trim();
    const stopBtn = document.querySelector('[class*="stop-btn"], [aria-label*="Stop"], [aria-label*="停止"]');
    const runningBadge = [...document.querySelectorAll('[class*="status"]')].some(e => /进行中|generating|running/i.test(e.innerText || ''));
    return { text, generating: Boolean(stopBtn || runningBadge), hasFinish: Boolean(finishSum) };
  })()`);

  if (!snap || !snap.text) continue;
  if (snap.hasFinish) {
    answer = snap.text;
    break;
  }
  if (!snap.generating && snap.text === lastSeen) {
    stableHits++;
    if (stableHits >= 2) {
      answer = snap.text;
      break;
    }
  } else {
    lastSeen = snap.text;
    stableHits = 0;
  }
}

let queueHint = '';
if (!answer) {
  queueHint = await ev(`(() => {
    const t = document.body.innerText || '';
    const m = t.match(/排队提醒[\\s\\S]{0,120}/);
    return m ? m[0].replace(/\\s+/g, ' ').trim() : '';
  })()`) || '';
}

console.log(JSON.stringify({
  ok: Boolean(answer),
  text: answer,
  error: !answer && queueHint ? queueHint : '',
  session: 'cdp-dom',
  target: target.title || '',
  typed: 'typed',
}));
ws.close();
