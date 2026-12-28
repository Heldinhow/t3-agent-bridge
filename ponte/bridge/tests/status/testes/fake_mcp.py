#!/usr/bin/env python3
"""Servidor MCP falso local para as provas de status; nunca imprime o token."""
import json
import socket
import threading
import time


def _ler(conn):
    conn.settimeout(10.0)
    data = b""
    while b"\r\n\r\n" not in data:
        try:
            d = conn.recv(4096)
        except OSError:
            return None
        if not d:
            return None
        data += d
        if len(data) > 1_000_000:
            return None
    head, rest = data.split(b"\r\n\r\n", 1)
    lines = head.split(b"\r\n")
    parts = lines[0].decode("latin1").split(" ")
    method = parts[0] if parts else ""
    path = parts[1] if len(parts) > 1 else ""
    headers = {}
    for ln in lines[1:]:
        if b":" in ln:
            k, v = ln.split(b":", 1)
            headers[k.decode("latin1").strip().lower()] = v.decode("latin1").strip()
    cl = int(headers.get("content-length", "0") or "0")
    while len(rest) < cl:
        try:
            d = conn.recv(4096)
        except OSError:
            break
        if not d:
            break
        rest += d
    return {"method": method, "path": path, "headers": headers, "body": rest[:cl]}


def _resp(status, body, reason="OK", ctype="application/json"):
    if isinstance(body, str):
        body = body.encode()
    head = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"Content-Type: {ctype}\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode()
    return head + body


class FakeMcp:
    def __init__(self, token, threads, read_errors=None, read_fail=None, mode="ok"):
        self.token = token
        self.threads = threads
        self.read_errors = read_errors or {}
        self.read_fail = set(read_fail or [])
        self.mode = mode
        self.requests = []
        self.lock = threading.Lock()
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.sock.listen(64)
        self.sock.settimeout(0.2)
        self.parar = False
        self.thread = threading.Thread(target=self._aceitar, daemon=True)
        self.thread.start()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}"

    def parar_servidor(self):
        self.parar = True
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(timeout=2)

    def _aceitar(self):
        while not self.parar:
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._tratar, args=(conn,), daemon=True).start()

    def _tratar(self, conn):
        try:
            req = _ler(conn)
            if req is None:
                return
            if self.mode == "hang":
                time.sleep(4.0)
                return
            auth = req["headers"].get("authorization", "")
            ok_auth = auth == "Bearer " + self.token
            if self.mode == "auth401" or not ok_auth:
                with self.lock:
                    self.requests.append({"path": req["path"], "auth": ok_auth, "rejected": True})
                conn.sendall(_resp(401, '{"error":"invalid_mcp_credential"}', "Unauthorized"))
                return
            if self.mode == "malformed":
                with self.lock:
                    self.requests.append({"path": req["path"], "auth": True, "malformed": True})
                conn.sendall(_resp(200, b"isto-nao-e-json"))
                return
            try:
                body = json.loads(req["body"].decode("utf-8"))
            except Exception:
                conn.sendall(_resp(400, '{"error":"bad_json"}', "Bad Request"))
                return
            params = body.get("params", {}) if isinstance(body, dict) else {}
            nombre = params.get("name", "")
            args = params.get("arguments", {}) if isinstance(params, dict) else {}
            rec = {"name": nombre, "auth": True}
            if nombre == "t3_thread_list":
                rec["cursor"] = args.get("cursor", 0)
                rec["limit"] = args.get("limit", 10)
            elif nombre == "t3_thread_read":
                rec["thread_id"] = args.get("threadId", "")
            with self.lock:
                self.requests.append(rec)
            if nombre == "t3_thread_list":
                cur = int(args.get("cursor") or 0)
                limit = int(args.get("limit") or 10)
                if limit < 1:
                    limit = 1
                total = len(self.threads)
                page = self.threads[cur:cur + limit]
                nxt = cur + len(page)
                next_cursor = nxt if nxt < total else None
                payload = {
                    "isError": False,
                    "structuredContent": {
                        "threads": page,
                        "nextCursor": next_cursor,
                        "total": total,
                    },
                }
            elif nombre == "t3_thread_read":
                tid = args.get("threadId", "")
                if tid in self.read_fail:
                    payload = {
                        "isError": True,
                        "content": [{"type": "text", "text": json.dumps({"code": "thread_not_found"})}],
                    }
                else:
                    found = next((t for t in self.threads if t.get("threadId") == tid), None)
                    if found is None:
                        payload = {
                            "isError": True,
                            "content": [{"type": "text", "text": json.dumps({"code": "thread_not_found"})}],
                        }
                    else:
                        err = self.read_errors.get(tid)
                        payload = {
                            "isError": False,
                            "structuredContent": {
                                "thread": {
                                    "threadId": tid,
                                    "title": found.get("title", ""),
                                    "status": found.get("status", "idle"),
                                    "lastErrorClass": err,
                                },
                                "recentRuns": [],
                            },
                        }
            else:
                payload = {
                    "isError": True,
                    "content": [{"type": "text", "text": json.dumps({"code": "capability_denied"})}],
                }
            resp = {"jsonrpc": "2.0", "id": body.get("id", 1), "result": payload}
            conn.sendall(_resp(200, json.dumps(resp)))
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass
