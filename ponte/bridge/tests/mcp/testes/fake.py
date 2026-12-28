#!/usr/bin/env python3
"""Servidor HTTP falso e utilidades de SSE para as provas do módulo mcp."""
import json
import socket
import threading
import time


def ler_requisicao(conn):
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
    method = parts[0] if len(parts) > 0 else ""
    path = parts[1] if len(parts) > 1 else ""
    headers = {}
    for line in lines[1:]:
        if b":" in line:
            k, v = line.split(b":", 1)
            headers[k.decode("latin1").lower().strip()] = v.decode("latin1").strip()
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


class ServidorFalso:
    def __init__(self, port, callback):
        self.port = port
        self.callback = callback
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # No Linux a porta cai na faixa das conexoes de saida e pode estar ocupada por instantes.
        fim = time.time() + 5.0
        while True:
            try:
                self.sock.bind(("127.0.0.1", port))
                break
            except OSError:
                if time.time() >= fim:
                    raise
                time.sleep(0.05)
        self.sock.listen(64)
        self.sock.settimeout(0.2)
        self.parar = False
        self.thread = threading.Thread(target=self._aceitar, daemon=True)
        self.thread.start()

    def _aceitar(self):
        while not self.parar:
            try:
                c, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._tratar, args=(c,), daemon=True).start()

    def _tratar(self, conn):
        try:
            req = ler_requisicao(conn)
            if req is None:
                conn.close()
                return
            self.callback(self, conn, req)
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def parar_servidor(self):
        self.parar = True
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(timeout=2)


def montar_resposta(status, body=b"", ctype="application/json", headers=None, reason="OK"):
    if isinstance(body, str):
        body = body.encode()
    hs = [f"HTTP/1.1 {status} {reason}", f"Content-Type: {ctype}", f"Content-Length: {len(body)}", "Connection: close"]
    for k, v in (headers or {}).items():
        hs.append(f"{k}: {v}")
    return ("\r\n".join(hs) + "\r\n\r\n").encode() + body


def enviar(conn, data):
    try:
        conn.sendall(data)
        return True
    except OSError:
        return False


def sse_data(obj):
    return ("data: " + json.dumps(obj) + "\n\n").encode()


def sse_ativo(cursor, truncated, heartbeat_ms):
    return sse_data({"jsonrpc": "2.0", "method": "notifications/events/active",
                     "params": {"cursor": cursor, "truncated": truncated, "heartbeatMs": heartbeat_ms,
                                "_meta": {"io.modelcontextprotocol/subscriptionId": 7}}})


def sse_heartbeat(cursor):
    return sse_data({"jsonrpc": "2.0", "method": "notifications/events/heartbeat",
                     "params": {"cursor": cursor, "_meta": {"io.modelcontextprotocol/subscriptionId": 7}}})


def evento_dados(nome, seq, thread=None):
    if thread is None:
        thread = f"thread-{seq}"
    if nome == "thread.run_settled":
        d = {"id": f"thread.run_settled:run:{seq}", "type": nome,
             "occurredAt": "2026-12-27T00:00:00.000Z", "projectId": None, "threadId": thread,
             "parentThreadId": None, "isSubagentChild": False, "runId": f"run-{seq}", "outcome": "completed"}
    elif nome == "thread.needs_input":
        d = {"id": f"thread.needs_input:req:{seq}", "type": nome,
             "occurredAt": "2026-12-27T00:00:00.000Z", "projectId": None, "threadId": thread,
             "parentThreadId": None, "isSubagentChild": False, "requestId": f"req-{seq}", "kind": "approval"}
    else:
        d = {"id": f"thread.input_resolved:req:{seq}", "type": nome,
             "occurredAt": "2026-12-27T00:00:00.000Z", "projectId": None, "threadId": thread,
             "parentThreadId": None, "isSubagentChild": False, "requestId": f"req-{seq}", "kind": "approval",
             "resolution": "resolved"}
    return d


def sse_evento(nome, seq, cursor):
    return sse_data({"jsonrpc": "2.0", "method": "notifications/events/event",
                     "params": {"eventId": f"evt_{seq}", "name": nome, "timestamp": "2026-12-27T00:00:00.000Z",
                                "data": evento_dados(nome, seq), "cursor": cursor,
                                "_meta": {"io.modelcontextprotocol/subscriptionId": 7}}})
