#!/usr/bin/env python3
"""Servidor MCP falso (loopback) para as provas do modulo events.

Reutiliza o servidor HTTP e os utilitarios SSE de tests/mcp/testes/fake.py.
Simula events/stream (com replay por cursor), tools/call t3_thread_list e
tools/call t3_thread_read. Cada teste pode trocar list_fn/read_fn/stream_script.
"""
import json
import os
import sys
import threading
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.normpath(os.path.join(AQUI, "..", "..", "mcp", "testes")))
import fake as mf  # noqa: E402

STREAMS = ("thread.run_settled", "thread.needs_input", "thread.input_resolved")
CAB = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
# Ontem: a reconciliacao so noticia execucoes dos ultimos 7 dias, entao data fixa venceria.
DIA = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 86400))
TS = DIA + "T00:00:00.000Z"


def sse_active(cursor, truncated, heartbeat_ms):
    return mf.sse_data({"jsonrpc": "2.0", "method": "notifications/events/active",
                        "params": {"cursor": cursor, "truncated": truncated, "heartbeatMs": heartbeat_ms,
                                   "_meta": {"io.modelcontextprotocol/subscriptionId": 7}}})


def sse_heartbeat(cursor):
    return mf.sse_data({"jsonrpc": "2.0", "method": "notifications/events/heartbeat",
                        "params": {"cursor": cursor, "_meta": {"io.modelcontextprotocol/subscriptionId": 7}}})


def sse_event(name, data, cursor, event_id=None, timestamp=TS):
    if event_id is None:
        event_id = "evt_" + cursor
    return mf.sse_data({"jsonrpc": "2.0", "method": "notifications/events/event",
                        "params": {"eventId": event_id, "name": name, "timestamp": timestamp,
                                   "data": data, "cursor": cursor,
                                   "_meta": {"io.modelcontextprotocol/subscriptionId": 7}}})


def envelope(fid, typ, occurred=TS, thread=None, sub=False, project=None):
    return {"id": fid, "type": typ, "occurredAt": occurred, "projectId": project,
            "threadId": thread if thread is not None else "thread-alpha",
            "parentThreadId": None, "actor": {"type": "agent"}, "isSubagentChild": sub}


def run_data(fid, thread, run, outcome, occurred=TS, sub=False):
    d = envelope(fid, "thread.run_settled", occurred, thread, sub)
    d["runId"] = run
    d["outcome"] = outcome
    return d


def needs_data(fid, thread, request, kind="approval", occurred=TS, sub=False):
    d = envelope(fid, "thread.needs_input", occurred, thread, sub)
    d["requestId"] = request
    d["kind"] = kind
    if sub:
        d["parentThreadId"] = "thread-alpha"
    return d


def resolved_data(fid, thread, request, kind="approval", resolution="resolved", occurred=TS, sub=False):
    d = envelope(fid, "thread.input_resolved", occurred, thread, sub)
    d["requestId"] = request
    d["kind"] = kind
    d["resolution"] = resolution
    return d


def rpc_tool_result(rid, sc, is_error=False, error_text=None):
    if is_error:
        content = [{"type": "text", "text": error_text or json.dumps(sc)}]
        result = {"content": content, "isError": True}
    else:
        result = {"content": [{"type": "text", "text": json.dumps(sc)}],
                  "structuredContent": sc, "isError": False}
    return json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}).encode()


def parse_req(req):
    try:
        j = json.loads(req["body"].decode("utf-8", "replace"))
    except Exception:
        return {}, ""
    method = j.get("method", "")
    params = j.get("params") or {}
    if method == "tools/call":
        name = params.get("name", "")
        return j, name
    return j, method


class Hub:
    """Estado com streams replayaveis por cursor + respostas de lista/leitura."""

    def __init__(self, heartbeat_ms=1000):
        self.lock = threading.Lock()
        self.events = {n: [] for n in STREAMS}
        self.seq = {n: 0 for n in STREAMS}
        self.delay = 0.0
        self.stream_script = None
        self.list_fn = None
        self.read_fn = None
        self.list_calls = 0
        self.read_calls = 0
        self.stream_conns = {n: 0 for n in STREAMS}
        self.stream_opens = []          # (name, cursor)
        self.requests = []              # (kind, name_or_method, detail)
        self.titles = {}
        self.threads = {}               # thread_id -> info dict
        self.stop = False
        self.gen = 0

    def reset_streams(self):
        """Esvazia os streams para um novo cenario; conexoes antigas saem pela geracao."""
        with self.lock:
            self.gen += 1
            self.events = {n: [] for n in STREAMS}
            self.seq = {n: 0 for n in STREAMS}
            self.stream_conns = {n: 0 for n in STREAMS}
            self.stream_opens = []
            self.requests = []
            self.list_calls = 0
            self.read_calls = 0

    def add_event(self, name, data, cursor=None, event_id=None, timestamp=TS):
        with self.lock:
            self.seq[name] += 1
            if cursor is None:
                cursor = "c%d" % self.seq[name]
            ev = {"name": name, "data": data, "cursor": cursor, "event_id": event_id or ("evt_" + cursor),
                  "timestamp": timestamp}
            self.events[name].append(ev)
            return cursor

    def index_of_cursor(self, name, cur):
        if cur is None:
            return 0
        with self.lock:
            evs = list(self.events[name])
        for i, ev in enumerate(evs):
            if ev["cursor"] == cur:
                return i + 1
        return len(evs)

    def default_list(self, args):
        cursor = int(args.get("cursor") or 0)
        limit = int(args.get("limit") or 10)
        with self.lock:
            items = [dict({"threadId": tid}, **info) for tid, info in self.threads.items()]
        page = items[cursor:cursor + limit]
        nxt = cursor + limit if cursor + limit < len(items) else None
        return {"projectId": None, "currentThreadId": None, "threads": page,
                "nextCursor": nxt, "total": len(items)}

    def default_read(self, tid):
        with self.lock:
            info = self.threads.get(tid)
        if info is None:
            return None
        return {"thread": {"threadId": tid, "title": info.get("title", ""), "status": info.get("status", "idle"),
                           "latestRunId": info.get("latestRunId"), "relationshipToParent": info.get("relationshipToParent"),
                           "updatedAt": info.get("updatedAt", TS)},
                "recentRuns": info.get("recentRuns", []), "items": [], "nextPosition": None, "hasMore": False}

    def callback(self, srv, conn, req):
        j, name = parse_req(req)
        if name == "events/stream":
            self._stream(conn, j)
            return
        if name == "t3_thread_list":
            args = (j.get("params") or {}).get("arguments") or {}
            self.list_calls += 1
            self.requests.append(("list", name, args.get("cursor")))
            fn = self.list_fn or self.default_list
            res = fn(args)
            if isinstance(res, tuple):
                status, body = res
                mf.enviar(conn, mf.montar_resposta(status, body, ctype="application/json", reason="OK" if status == 200 else "Error"))
            else:
                mf.enviar(conn, mf.montar_resposta(200, rpc_tool_result(j.get("id", 1), res)))
            return
        if name == "t3_thread_read":
            args = (j.get("params") or {}).get("arguments") or {}
            tid = args.get("threadId", "")
            self.read_calls += 1
            self.requests.append(("read", name, tid))
            fn = self.read_fn or self.default_read
            res = fn(tid)
            if isinstance(res, tuple):
                status, body = res
                mf.enviar(conn, mf.montar_resposta(status, body, ctype="application/json", reason="OK" if status == 200 else "Error"))
            elif res is None:
                mf.enviar(conn, mf.montar_resposta(200, rpc_tool_result(j.get("id", 1), {"code": "thread_not_found"}, is_error=True, error_text=json.dumps({"code": "thread_not_found"}))))
            else:
                mf.enviar(conn, mf.montar_resposta(200, rpc_tool_result(j.get("id", 1), res)))
            return
        mf.enviar(conn, mf.montar_resposta(200, rpc_tool_result(j.get("id", 1), {"code": "unknown_tool"}, is_error=True)))

    def _stream(self, conn, j):
        params = j.get("params") or {}
        name = params.get("name", "")
        cur = params.get("cursor")
        hb = int(params.get("heartbeatMs") or 1000)
        with self.lock:
            my_gen = self.gen
            self.stream_conns[name] = self.stream_conns.get(name, 0) + 1
            self.stream_opens.append((name, cur))
            self.requests.append(("stream", name, cur))
        if self.stream_script is not None:
            self.stream_script(self, conn, name, cur, hb)
            return
        start = self.index_of_cursor(name, cur)
        try:
            conn.sendall(CAB + sse_active(cur, False, hb))
        except OSError:
            return
        sent = start
        last_cur = cur
        next_hb = time.time() + max(hb, 200) / 1000.0
        while not self.stop and self.gen == my_gen:
            with self.lock:
                evs = list(self.events.get(name, []))
            if sent < len(evs):
                ev = evs[sent]
                if self.delay > 0:
                    time.sleep(self.delay)
                try:
                    conn.sendall(sse_event(name, ev["data"], ev["cursor"], ev["event_id"], ev["timestamp"]))
                except OSError:
                    return
                sent += 1
                last_cur = ev["cursor"]
                with self.lock:
                    self.requests.append(("event_sent", name, ev["cursor"]))
            else:
                time.sleep(0.02)
                if time.time() >= next_hb:
                    try:
                        conn.sendall(sse_heartbeat(last_cur))
                    except OSError:
                        return
                    next_hb = time.time() + max(hb, 200) / 1000.0

    def start(self, port):
        self.srv = mf.ServidorFalso(port, self.callback)
        return self.srv

    def parar(self):
        self.stop = True
        try:
            self.srv.parar_servidor()
        except Exception:
            pass
