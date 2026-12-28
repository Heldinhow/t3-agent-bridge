#!/usr/bin/env python3
"""Servidor WebSocket falso do T3 (protocolo de orquestracao v2) para provas locais."""
import base64
import hashlib
import json
import socket
import struct
import threading
import time

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _recv_exact(conn, n):
    buf = b""
    while len(buf) < n:
        d = conn.recv(n - len(buf))
        if not d:
            return None
        buf += d
    return buf


def ws_read_frame(conn):
    h = _recv_exact(conn, 2)
    if h is None:
        return None
    b0, b1 = h[0], h[1]
    fin = (b0 & 0x80) != 0
    opcode = b0 & 0x0F
    masked = (b1 & 0x80) != 0
    ln = b1 & 0x7F
    if ln == 126:
        raw = _recv_exact(conn, 2)
        if raw is None:
            return None
        ln = struct.unpack("!H", raw)[0]
    elif ln == 127:
        raw = _recv_exact(conn, 8)
        if raw is None:
            return None
        ln = struct.unpack("!Q", raw)[0]
    mask = b""
    if masked:
        mask = _recv_exact(conn, 4)
        if mask is None:
            return None
    payload = _recv_exact(conn, ln) if ln else b""
    if payload is None:
        return None
    if masked:
        payload = bytes(payload[i] ^ mask[i & 3] for i in range(len(payload)))
    return fin, opcode, payload


def ws_send_frame(conn, opcode, payload):
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    b0 = 0x80 | (opcode & 0x0F)
    n = len(payload)
    if n < 126:
        head = bytes([b0, n])
    elif n <= 0xFFFF:
        head = bytes([b0, 126]) + struct.pack("!H", n)
    else:
        head = bytes([b0, 127]) + struct.pack("!Q", n)
    conn.sendall(head + payload)


def ws_send_json(conn, obj):
    ws_send_frame(conn, 1, json.dumps(obj, ensure_ascii=False))


def read_http_head(conn):
    data = b""
    while b"\r\n\r\n" not in data:
        d = conn.recv(4096)
        if not d:
            return None
        data += d
        if len(data) > 65536:
            return None
    head, rest = data.split(b"\r\n\r\n", 1)
    lines = head.split(b"\r\n")
    parts = lines[0].decode("latin1").split(" ")
    method = parts[0] if parts else ""
    path = parts[1] if len(parts) > 1 else ""
    headers = {}
    for line in lines[1:]:
        if b":" in line:
            k, v = line.split(b":", 1)
            headers[k.decode("latin1").strip().lower()] = v.decode("latin1").strip()
    return method, path, headers, rest


class FakeT3:
    def __init__(self, port, handshake=None):
        self.port = port
        self.lock = threading.RLock()
        self.requests = {}
        self.threads = {}
        self.receipts = {}
        self.payload_by_cmd = {}
        self.sequence = 0
        self.applied = []          # (rid, decision_or_answers, command_id)
        self.applied_counts = {}
        self.anomalies = []
        self.method_calls = []     # (method, request_id, tag)
        self.dispatch_attempts = []  # (rid, command_id, command)
        self.projection_calls = 0
        self.shell_calls = 0
        self.connections = 0
        self.handshake_override = handshake
        self.hooks = {}
        self.parar_flag = False
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        fim = time.time() + 5.0
        while True:
            try:
                self.sock.bind(("127.0.0.1", port))
                break
            except OSError:
                if time.time() >= fim:
                    raise
                time.sleep(0.05)
        self.port = self.sock.getsockname()[1]
        self.sock.listen(128)
        self.sock.settimeout(0.2)
        self.thread = threading.Thread(target=self._accept, daemon=True)
        self.thread.start()

    def add_request(self, rid, thread_id=None, title="thread", provider_kind="command",
                    item=None, capability=None, status="pending", decision=None,
                    answers=None, kind=None):
        thread_id = thread_id or ("thread-" + rid)
        with self.lock:
            self.threads[thread_id] = title
            req = {
                "id": rid,
                "thread_id": thread_id,
                "title": title,
                "provider_kind": provider_kind,
                "kind": kind or ("user_input" if provider_kind == "user_input" else provider_kind),
                "status": status,
                "decision": decision,
                "answers": answers,
                "capability": capability or {"type": "live"},
                "item": item,
                "resolved_at": None,
            }
            self.requests[rid] = req
            return req

    def _accept(self):
        while not self.parar_flag:
            try:
                c, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self.lock:
                self.connections += 1
            threading.Thread(target=self._handle, args=(c,), daemon=True).start()

    def _send_exit(self, conn, req_id, exit_obj):
        ws_send_json(conn, {"_tag": "Exit", "requestId": req_id, "exit": exit_obj})

    def _send_failure(self, conn, req_id, message, tag="OrchestrationV2DispatchCommandError", auth=False):
        etag = "EnvironmentAuthorizationError" if auth else tag
        self._send_exit(conn, req_id, {"_tag": "Failure", "cause": [
            {"_tag": etag, "error": {"_tag": etag, "message": message}}
        ]})

    def _send_success(self, conn, req_id, value):
        self._send_exit(conn, req_id, {"_tag": "Success", "value": value})

    def _call_hook(self, name, *args):
        fn = self.hooks.get(name)
        if fn is None:
            return None
        return fn(*args)

    def _handle(self, conn):
        try:
            conn.settimeout(15.0)
            head = read_http_head(conn)
            if head is None:
                conn.close()
                return
            method, path, headers, _rest = head
            if self.handshake_override is not None:
                r = self.handshake_override(method, path, headers)
                if r is not None:
                    if isinstance(r, bytes):
                        conn.sendall(r)
                    conn.close()
                    return
            key = headers.get("sec-websocket-key", "")
            accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
            conn.sendall((
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode())
            while not self.parar_flag:
                fr = ws_read_frame(conn)
                if fr is None:
                    break
                fin, opcode, payload = fr
                if opcode == 8:
                    break
                if opcode == 9:
                    ws_send_frame(conn, 10, payload)
                    continue
                if opcode == 10:
                    continue
                if opcode != 1:
                    continue
                try:
                    msg = json.loads(payload.decode("utf-8"))
                except Exception:
                    break
                tag = msg.get("_tag")
                if tag == "Ack" or tag == "Interrupt":
                    with self.lock:
                        self.method_calls.append((tag, msg.get("requestId"), tag))
                    continue
                if tag != "Request":
                    continue
                rid_proto = str(msg.get("id", ""))
                mtag = msg.get("tag", "")
                pl = msg.get("payload") or {}
                with self.lock:
                    self.method_calls.append((mtag, rid_proto, mtag))
                if mtag == "orchestration.subscribeShell":
                    self._handle_shell(conn, rid_proto)
                elif mtag == "orchestration.getThreadProjection":
                    self._handle_projection(conn, rid_proto, pl)
                elif mtag == "orchestration.dispatchCommand":
                    self._handle_dispatch(conn, rid_proto, pl)
                else:
                    self._send_failure(conn, rid_proto, "unknown method " + str(mtag))
        except (OSError, ValueError):
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _handle_shell(self, conn, req_id):
        with self.lock:
            self.shell_calls += 1
            threads = []
            for tid, title in self.threads.items():
                pending = None
                for r in self.requests.values():
                    if r["thread_id"] == tid and r["status"] == "pending":
                        pending = {"id": r["id"], "kind": r["kind"]}
                        break
                threads.append({"id": tid, "title": title, "pendingRuntimeRequest": pending})
        item = {"kind": "snapshot", "snapshot": {"threads": threads}}
        ws_send_json(conn, {"_tag": "Chunk", "requestId": req_id, "values": [item]})

    def _projection_obj(self, req):
        runtime = [{
            "id": req["id"],
            "kind": req["kind"],
            "status": req["status"],
            "responseCapability": req["capability"],
            "resolvedAt": req["resolved_at"],
        }]
        if req.get("decision") is not None:
            runtime[0]["decision"] = req["decision"]
        if req.get("answers") is not None:
            runtime[0]["answers"] = req["answers"]
        items = []
        if req.get("item") is not None:
            item = dict(req["item"])
            if "requestId" not in item:
                item["requestId"] = req["id"]
            if req["status"] != "pending" and "status" not in item:
                item["status"] = "completed"
            items.append(item)
        return {
            "thread": {"id": req["thread_id"], "title": req["title"], "status": "running"},
            "runtimeRequests": runtime,
            "turnItems": items,
        }

    def _handle_projection(self, conn, req_id, pl):
        tid = pl.get("threadId", "")
        hook_res = None
        with self.lock:
            self.projection_calls += 1
            req = None
            for r in self.requests.values():
                if r["thread_id"] == tid or r["id"] == pl.get("requestId"):
                    req = r
                    break
            if req is None:
                for r in self.requests.values():
                    if r["thread_id"] == tid:
                        req = r
                        break
            if req is None:
                snapshot = None
            else:
                snapshot = self._projection_obj(req)
                norm = req
        if snapshot is None:
            self._send_failure(conn, req_id, "Thread not found")
            return
        with self.lock:
            hook_res = self._call_hook("projection", norm, snapshot)
        if hook_res == "drop":
            return
        if hook_res == "kill_before":
            self._call_hook("kill_now")
            return
        self._send_success(conn, req_id, snapshot)
        if hook_res == "kill_after":
            self._call_hook("kill_now")

    def _handle_dispatch(self, conn, req_id, command):
        cmd_id = str(command.get("commandId", ""))
        rid = str(command.get("requestId", ""))
        with self.lock:
            self.dispatch_attempts.append((rid, cmd_id, dict(command)))
            if cmd_id in self.receipts:
                rec = self.receipts[cmd_id]
                old = self.payload_by_cmd.get(cmd_id)
                if old is not None and old != command:
                    self.anomalies.append(("replay_payload_diff", rid, cmd_id, old, command))
                if rec["status"] == "rejected":
                    self._send_failure(conn, req_id,
                        f"Command {cmd_id} was previously rejected: {rec['error']}",
                        tag="OrchestratorCommandPreviouslyRejectedError")
                    return
                self._send_success(conn, req_id, {"sequence": rec["sequence"]})
                return
            req = self.requests.get(rid)
            if req is not None:
                pre = self._call_hook("pre_dispatch", req, command)
                if pre == "resolve_opp":
                    req["status"] = "resolved"
                    req["decision"] = "decline" if command.get("decision") == "accept" else "accept"
                    req["resolved_at"] = "2026-12-28T00:00:00.000Z"
                elif pre == "resolve_same":
                    req["status"] = "resolved"
                    req["decision"] = command.get("decision")
                    req["resolved_at"] = "2026-12-28T00:00:00.000Z"
                elif pre == "cancel":
                    req["status"] = "cancelled"
                elif pre == "expire":
                    req["status"] = "expired"
                elif pre == "remove":
                    self.requests.pop(rid, None)
                    req = None
                elif pre == "other_failure":
                    msg = "Custom failure"
                    self.receipts[cmd_id] = {"status": "rejected", "error": msg}
                    self.payload_by_cmd[cmd_id] = dict(command)
                    self._send_failure(conn, req_id, msg, tag="OtherFailure")
                    return
                elif pre == "drop_before_apply":
                    try: conn.close()
                    except OSError: pass
                    return
            if req is None:
                msg = f"Runtime request {rid} was not found."
                self.receipts[cmd_id] = {"status": "rejected", "error": msg}
                self.payload_by_cmd[cmd_id] = dict(command)
                self._send_failure(conn, req_id, msg)
                return
            if req["status"] != "pending":
                msg = f"Runtime request {rid} is {req['status']}."
                self.receipts[cmd_id] = {"status": "rejected", "error": msg}
                self.payload_by_cmd[cmd_id] = dict(command)
                self._send_failure(conn, req_id, msg)
                return
            if req["capability"].get("type") == "not_resumable":
                msg = req["capability"].get("reason", "not resumable")
                self.receipts[cmd_id] = {"status": "rejected", "error": msg}
                self.payload_by_cmd[cmd_id] = dict(command)
                self._send_failure(conn, req_id, msg)
                return
            h = self._call_hook("dispatch", req, command)
            if h == "drop_before_apply":
                try: conn.close()
                except OSError: pass
                return
            if h == "kill_before_apply":
                self._call_hook("kill_now")
                return
            if "decision" in command:
                req["decision"] = command["decision"]
            if "answers" in command:
                req["answers"] = command["answers"]
            req["status"] = "resolved"
            req["resolved_at"] = "2026-12-28T00:00:00.000Z"
            self.applied.append((rid, command.get("decision", command.get("answers")), cmd_id))
            self.applied_counts[rid] = self.applied_counts.get(rid, 0) + 1
            self.sequence += 1
            seq = self.sequence
            self.receipts[cmd_id] = {"status": "accepted", "sequence": seq}
            self.payload_by_cmd[cmd_id] = dict(command)
            if h == "drop_after_apply":
                try: conn.close()
                except OSError: pass
                return
            if h == "kill_after_apply":
                self._call_hook("kill_now")
                return
            self._send_success(conn, req_id, {"sequence": seq})

    def stop(self):
        self.parar_flag = True
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(timeout=2)
