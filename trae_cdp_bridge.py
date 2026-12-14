"""trae_cdp_bridge.py —— 零硬编码本机 Trae CN CDP + ahaIpc 双级桥接器 (v1.12.4)

Track 1（降级 / Kuka-T 独占 / 显式保真通道）：
  Level 1: 通过本机真实身份 (trae_fingerprint.read_local_trae_identity) 构造
           JSON-RPC 2.0 信封，经 window.vscode.ahaIpc.connect("ai-agent")
           创建绑定工作区（如 demo）的真实会话并发送消息，账单原生归属项目与模型。
  Level 2: 若 ahaIpc 因客户端升级协议变动返回非 0，自动降级到 CDP DOM 点击输入
           与 .turn__agent-row--response 文本收割，同时识别官方排队横幅。

全程纯 Python 标准库（RFC6455 WebSocket），不启动外部 node.exe，token 不落盘。
"""
import base64
import json
import os
import socket
import struct
import time
import urllib.parse
import urllib.request
import uuid

import trae_fingerprint as fp


class _SimpleWS:
    def __init__(self, url: str, timeout: float = 15.0):
        u = urllib.parse.urlparse(url)
        host = u.hostname or "127.0.0.1"
        port = u.port or 80
        path = u.path + ("?" + u.query if u.query else "")
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("CDP WebSocket handshake closed")
            buf += chunk
        if b"101" not in buf.split(b"\r\n", 1)[0]:
            raise RuntimeError("CDP WebSocket handshake failed")
        self.buf = buf.split(b"\r\n\r\n", 1)[1]

    def _recv_exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("CDP WebSocket EOF")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send_text(self, text: str):
        data = text.encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        length = len(data)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(bytes(header) + masked)

    def recv_text(self) -> str:
        while True:
            b1, b2 = self._recv_exact(2)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else b""
            payload = self._recv_exact(length)
            if masked:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 1:
                return payload.decode("utf-8", "replace")
            if opcode == 8:
                raise RuntimeError("CDP WebSocket closed by peer")
            if opcode == 9:
                self.sock.sendall(bytes([0x8A, 0x80]) + os.urandom(4))

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


class _CDPSession:
    def __init__(self, ws_url: str, timeout: float = 20.0):
        self.ws = _SimpleWS(ws_url, timeout=timeout)
        self._id = 0

    def call(self, method: str, params: dict = None) -> dict:
        self._id += 1
        req_id = self._id
        self.ws.send_text(json.dumps({
            "id": req_id,
            "method": method,
            "params": params or {},
        }))
        while True:
            msg = json.loads(self.ws.recv_text())
            if msg.get("id") == req_id:
                return msg

    def eval(self, expression: str):
        res = self.call("Runtime.evaluate", {
            "expression": expression,
            "awaitPromise": True,
            "returnByValue": True,
        })
        return res.get("result", {}).get("result", {}).get("value")

    def click(self, x: int, y: int):
        self.call("Input.dispatchMouseEvent", {
            "type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1,
        })
        self.call("Input.dispatchMouseEvent", {
            "type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1,
        })

    def close(self):
        self.ws.close()


def _pick_target(port: int, project: str = ""):
    raw = urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=3).read()
    targets = json.loads(raw.decode("utf-8", "replace"))
    pages = [x for x in targets if x.get("type") == "page" and x.get("webSocketDebuggerUrl")]
    if project:
        low = project.lower()
        for p in pages:
            if low in str(p.get("title") or "").lower():
                return p
    for p in pages:
        if str(p.get("title") or "").startswith("Agent"):
            return p
    return pages[0] if pages else None


def _send_aha(cdp: _CDPSession, identity: dict, method: str, data: dict,
              session_id: str = None, wait_ms: int = 1200):
    env = fp.build_aha_envelope(identity, "lite", method, data, session_id=session_id)
    expr = (
        '(async()=>{'
        'const tr=await window.vscode.ahaIpc.connect("ai-agent");'
        'const out=[];'
        'tr.on("message",m=>out.push(String(m)));'
        f'tr.send({json.dumps(json.dumps(env))});'
        f'await new Promise(r=>setTimeout(r,{int(wait_ms)}));'
        'return out;'
        '})()'
    )
    raw_list = cdp.eval(expr) or []
    parsed = []
    for item in raw_list:
        try:
            obj = json.loads(item)
            params = (obj.get("result") or {}).get("params")
            if isinstance(params, dict):
                parsed.append(params)
        except Exception:
            continue
    return parsed[0] if parsed else None


def _extract_assistant_text(last_msg: dict) -> str:
    content = last_msg.get("content")
    if isinstance(content, str):
        try:
            parsed = json.loads(content)
            if isinstance(parsed, dict):
                for item in parsed.get("messages") or []:
                    if isinstance(item, dict) and item.get("type") == "plan_item":
                        tc = (item.get("plan_item") or {}).get("tool_call_info") or {}
                        if tc.get("name") == "finish":
                            summary = (tc.get("params") or {}).get("summary") or ""
                            if summary:
                                return str(summary).strip()
                if isinstance(parsed.get("text"), str) and parsed["text"].strip():
                    return parsed["text"].strip()
        except Exception:
            return content.strip()
    return ""


def _run_via_aha_ipc(cdp: _CDPSession, identity: dict, prompt: str, model: str,
                     timeout_sec: int = 75) -> dict:
    sid = str(uuid.uuid4())
    ready = _send_aha(cdp, identity, "agent_ready", {}, session_id=sid, wait_ms=1000)
    if not ready or ready.get("code") != 0:
        return {"ok": False, "transport": "aha_ipc", "error": "aha_agent_not_ready"}

    created = _send_aha(cdp, identity, "create_chat_session", {
        "model_name": model,
        "workspace_id": identity.get("workspace_id") or "",
        "workspace_folder": identity.get("workspace_folder") or "",
    }, session_id=sid, wait_ms=1200)
    if not created or created.get("code") != 0:
        return {
            "ok": False,
            "transport": "aha_ipc",
            "error": "aha_create_session_failed: " + str((created or {}).get("message") or ""),
        }

    cdata = created.get("data") if isinstance(created.get("data"), dict) else {}
    inner = cdata.get("data") if isinstance(cdata.get("data"), dict) else cdata
    chat_sid = str(inner.get("chat_session_id") or inner.get("session_id") or "").strip()
    if not chat_sid:
        return {"ok": False, "transport": "aha_ipc", "error": "aha_missing_chat_session_id"}

    sent = _send_aha(cdp, identity, "send_message", {
        "chat_session_id": chat_sid,
        "session_id": chat_sid,
        "content": prompt,
        "text": prompt,
        "model_name": model,
    }, session_id=sid, wait_ms=1500)
    if not sent or sent.get("code") != 0:
        return {
            "ok": False,
            "transport": "aha_ipc",
            "error": "aha_send_message_failed: " + str((sent or {}).get("message") or ""),
        }

    deadline = time.time() + max(10, int(timeout_sec))
    while time.time() < deadline:
        time.sleep(1.5)
        msgs = _send_aha(cdp, identity, "get_messages", {
            "chat_session_id": chat_sid,
            "session_id": chat_sid,
        }, session_id=sid, wait_ms=1000)
        if not msgs or msgs.get("code") != 0:
            continue
        mdata = msgs.get("data") if isinstance(msgs.get("data"), dict) else {}
        minner = mdata.get("data") if isinstance(mdata.get("data"), dict) else mdata
        items = minner.get("items") or []
        if not items:
            continue
        last = items[-1]
        if isinstance(last, dict) and last.get("role") == "assistant" and last.get("status") == "completed":
            ans = _extract_assistant_text(last)
            if ans:
                return {"ok": True, "text": ans, "session": chat_sid, "transport": "aha_ipc"}

    return {"ok": False, "transport": "aha_ipc", "session": chat_sid, "error": "aha_poll_timeout"}


def _run_via_cdp_dom(cdp: _CDPSession, prompt: str, timeout_sec: int = 75) -> dict:
    new_btn = cdp.eval("""(() => {
      const btn = [...document.querySelectorAll('button, [role="button"], div, span')]
        .find(e => e.offsetParent !== null && /^(新任务|New Task)$/i.test((e.innerText || '').trim()));
      if (!btn) return null;
      const r = btn.getBoundingClientRect();
      return r.width > 0 ? { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) } : null;
    })()""")
    if isinstance(new_btn, dict) and new_btn.get("x"):
        cdp.click(int(new_btn["x"]), int(new_btn["y"]))
        time.sleep(0.4)

    box = cdp.eval("""(() => {
      const e = document.querySelector('.chat-input-v2-input-box-editable')
        || [...document.querySelectorAll('[contenteditable=true]')].find(x => x.offsetParent !== null);
      if (!e) return null;
      const r = e.getBoundingClientRect();
      return r.width > 0 ? { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) } : null;
    })()""")
    if not isinstance(box, dict) or not box.get("x"):
        return {
            "ok": False,
            "transport": "cdp_dom",
            "error": "no_editor_in_trae_ui (please open the AI chat panel in Trae CN and log in)",
        }

    baseline = cdp.eval("document.querySelectorAll('.turn__agent-row--response .turn__agent-message').length") or 0
    cdp.click(int(box["x"]), int(box["y"]))
    time.sleep(0.15)
    cdp.call("Input.insertText", {"text": prompt})
    time.sleep(0.25)
    cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
    cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})

    last_seen = ""
    stable = 0
    deadline = time.time() + max(10, int(timeout_sec))
    while time.time() < deadline:
        time.sleep(1.2)
        snap = cdp.eval(f"""(() => {{
          const rows = [...document.querySelectorAll('.turn__agent-row--response .turn__agent-message')];
          if (rows.length <= {int(baseline)}) return {{ text: '', generating: true, hasFinish: false }};
          const latest = rows[rows.length - 1];
          const finishSum = latest.querySelector('.core-finish-card__summary .markdown-renderer');
          const md = latest.querySelectorAll('.markdown-renderer');
          const text = (finishSum ? finishSum.innerText : (md.length ? md[md.length - 1].innerText : latest.innerText) || '').trim();
          const stopBtn = document.querySelector('[class*="stop-btn"], [aria-label*="Stop"], [aria-label*="停止"]');
          const runningBadge = [...document.querySelectorAll('[class*="status"]')].some(e => /进行中|generating|running/i.test(e.innerText || ''));
          return {{ text, generating: Boolean(stopBtn || runningBadge), hasFinish: Boolean(finishSum) }};
        }})()""")
        if not isinstance(snap, dict) or not snap.get("text"):
            continue
        if snap.get("hasFinish"):
            return {"ok": True, "text": snap["text"], "session": "cdp-dom", "transport": "cdp_dom"}
        if not snap.get("generating") and snap["text"] == last_seen:
            stable += 1
            if stable >= 2:
                return {"ok": True, "text": snap["text"], "session": "cdp-dom", "transport": "cdp_dom"}
        else:
            last_seen = snap["text"]
            stable = 0

    queue_hint = cdp.eval("""(() => {
      const t = document.body.innerText || '';
      const m = t.match(/排队提醒[\\s\\S]{0,120}/);
      return m ? m[0].replace(/\\s+/g, ' ').trim() : '';
    })()""") or ""
    return {
        "ok": False,
        "transport": "cdp_dom",
        "error": queue_hint or "cdp_dom_timeout",
    }


def invoke_trae_bridge(prompt: str, model: str = "Kuka-T", project: str = "demo",
                       workspace_path: str = "", port: int = 9335,
                       timeout_sec: int = 75, prefer_aha: bool = True) -> dict:
    """统一入口：Level 1 (ahaIpc 协议直连) -> 失败自动降级 Level 2 (cdp-dom)。"""
    target = _pick_target(port, project=project)
    if not target:
        return {"ok": False, "error": f"no Trae CN CDP page target on port {port}"}

    ws_path = workspace_path or os.environ.get("TRAE_BRIDGE_WORKSPACE") or ""
    if not ws_path and project:
        cand = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", project))
        if os.path.isdir(cand):
            ws_path = cand

    cdp = _CDPSession(target["webSocketDebuggerUrl"], timeout=20.0)
    try:
        if prefer_aha:
            ident = fp.read_local_trae_identity(workspace_path=ws_path)
            if ident.get("user_id") and ident.get("token"):
                res = _run_via_aha_ipc(cdp, ident, prompt, model=model, timeout_sec=timeout_sec)
                if res.get("ok"):
                    res["target"] = target.get("title") or ""
                    return res
        dom_res = _run_via_cdp_dom(cdp, prompt, timeout_sec=timeout_sec)
        dom_res["target"] = target.get("title") or ""
        return dom_res
    finally:
        cdp.close()
