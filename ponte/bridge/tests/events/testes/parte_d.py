#!/usr/bin/env python3
"""Parte D: falhas forcadas — truncated, EventRejected, eventos perdidos/repetidos,
ordem trocada entre streams, lista paginada mudando, incompleta e erro no meio.

As esperas sao no servidor falso (memoria); o banco so e lido depois que o processo
da ponte termina, para nao disputar o WAL com o escritor.
"""
import argparse
import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c
import fake_mcp as fm

TS = fm.TS
RUNS = 0


def base_url(port):
    return f"http://127.0.0.1:{port}"


def esperar(cond, timeout=6.0, step=0.02):
    fim = time.time() + timeout
    while time.time() < fim:
        try:
            if cond():
                return True
        except Exception:
            pass
        time.sleep(step)
    return False


def cenario(work, secrets, nome, port, channels=c.CHANNELS):
    root = os.path.join(work, nome)
    c.preparar_raiz(root)
    db = c.init_db(root, channels)
    tok = c.escrever_token(secrets, f"tok-{nome}.txt", f"tok-{nome}")
    hub = fm.Hub()
    return root, db, tok, hub


def facts_dict(db):
    s = c.snapshot(db)
    return dict(s["facts"]), s


def out_fato(snap, fato):
    return [r for r in snap["outbox"] if r["fato_id"] == fato]


def encerrar(p, hub):
    hub.parar()
    c.parar_bridge(p)


def run_cenario_a(a, cont):
    port = a.port_base
    root, db, tok, hub = cenario(a.work, a.secrets, "d1", port)
    hub.threads = {
        "thread-alpha": {"title": "Alpha real", "status": "running", "latestRunId": None, "updatedAt": TS, "recentRuns": []},
        "thread-sub": {"title": "Sub", "status": "running", "latestRunId": None, "updatedAt": TS, "recentRuns": []},
    }
    reads = {"thread-alpha": 0, "thread-beta": 0}
    orig_read = hub.default_read
    def read_count(tid):
        reads[tid] = reads.get(tid, 0) + 1
        return orig_read(tid)
    hub.read_fn = read_count
    hub.start(port)
    p = c.iniciar_bridge(c.args_run(root, base_url(port), tok, duration_ms=20000, reconcile_ms=60000), os.path.join(root, "bridge.out"))
    try:
        esperar(lambda: hub.list_calls >= 1, 4.0)
        time.sleep(0.25)
        hub.add_event("thread.run_settled", fm.run_data("thread.run_settled:run-1", "thread-alpha", "run-1", "completed", occurred=fm.DIA + "T00:00:01.000Z"))
        hub.add_event("thread.run_settled", fm.run_data("thread.run_settled:run-1", "thread-alpha", "run-1", "completed", occurred=fm.DIA + "T00:00:01.000Z"))
        hub.add_event("thread.run_settled", fm.run_data("thread.run_settled:run-sub", "thread-sub", "run-sub", "completed", sub=True))
        hub.add_event("thread.needs_input", fm.needs_data("thread.needs_input:req-1", "thread-alpha", "req-1", "user_input"))
        esperar(lambda: reads.get("thread-alpha", 0) >= 3, 4.0)
        time.sleep(0.25)
        hub.add_event("thread.input_resolved", fm.resolved_data("thread.input_resolved:req-1", "thread-alpha", "req-1", "user_input", "resolved"))
        hub.add_event("thread.input_resolved", fm.resolved_data("thread.input_resolved:req-ghost", "thread-alpha", "req-ghost", "approval", "cancelled"))
        esperar(lambda: len([r for r in hub.requests if r[0] == "event_sent" and r[1] == "thread.input_resolved"]) >= 2, 4.0)
        time.sleep(0.3)
        hub.add_event("thread.needs_input", fm.needs_data("thread.needs_input:req-2", "thread-beta", "req-2", "approval"))
        esperar(lambda: reads.get("thread-beta", 0) >= 1, 4.0)
        time.sleep(0.25)
        hub.add_event("thread.input_resolved", fm.resolved_data("thread.input_resolved:req-2", "thread-beta", "req-2", "approval", "cancelled"))
        esperar(lambda: len([r for r in hub.requests if r[0] == "event_sent" and r[1] == "thread.input_resolved"]) >= 3, 4.0)
        time.sleep(0.35)
    finally:
        encerrar(p, hub)
    f, snap = facts_dict(db)
    esperado = {
        "bridge.baseline": "bridge.baseline",
        "thread.run_settled:run-1": "run.completed",
        "thread.run_settled:run-sub": "run.settled",
        "thread.needs_input:req-1": "request.opened",
        "thread.input_resolved:req-1": "request.resolved",
        "thread.input_resolved:req-ghost": "request.resolved.silent",
        "thread.needs_input:req-2": "request.opened",
        "thread.input_resolved:req-2": "request.resolved",
    }
    cont.check("D1: fatos exatos (repetido deduplicado, subagente e fantasma silenciosos)", f == esperado, f"{f}")
    erros = c.checar_exatamente_uma_vez(snap)
    cont.check("D1: outbox exatamente 1 vez por canal elegivel", not erros, "; ".join(erros[:4]))
    cont.check("D1: subagente e pedido fantasma sem aviso", not out_fato(snap, "thread.run_settled:run-sub") and not out_fato(snap, "thread.input_resolved:req-ghost"), "")
    rows = out_fato(snap, "thread.run_settled:run-1")
    ok, why, obj = c.verificar_payload(rows[0]["payload"], "thread.run_settled:run-1", "run.completed") if rows else (False, "sem linha", None)
    cont.check("D1: payload de run.completed (titulo lido, occurred_at do evento)", ok and obj["thread"]["title"] == "Alpha real" and obj["text"] == '"Alpha real" concluído.' and obj["occurred_at"] == fm.DIA + "T00:00:01.000Z", why)
    rows = out_fato(snap, "thread.needs_input:req-1")
    ok1, why1, o1 = c.verificar_payload(rows[0]["payload"], "thread.needs_input:req-1", "request.opened", "question") if rows else (False, "sem linha", None)
    cont.check("D1: payload de request.opened (user_input->question)", ok1 and o1["text"] == '"Alpha real" tem uma pergunta para você.', why1)
    rows = out_fato(snap, "thread.input_resolved:req-1")
    ok2, why2, o2 = c.verificar_payload(rows[0]["payload"], "thread.input_resolved:req-1", "request.resolved", "question") if rows else (False, "sem linha", None)
    cont.check("D1: payload de request.resolved", ok2, why2)
    rows = out_fato(snap, "thread.needs_input:req-2")
    ok3, why3, o3 = c.verificar_payload(rows[0]["payload"], "thread.needs_input:req-2", "request.opened", "approval") if rows else (False, "sem linha", None)
    cont.check("D1: titulo vazio vira texto generico (thread inexistente)", ok3 and o3["thread"]["title"] is None and o3["text"] == "Uma thread espera sua aprovação.", why3)
    # ref/code por canal no request.opened real, refs gravadas e distintas; sintetico antigo
    rows1 = out_fato(snap, "thread.needs_input:req-1")
    refs_ok = len(rows1) == 3
    detalhe_refs = ""
    refs_set = set()
    codes_set = set()
    if len(rows1) == 3:
        import hashlib
        import datetime
        for rr in rows1:
            obj = json.loads(rr["payload"])
            req = obj["request"]
            refs_set.add(req["ref"])
            codes_set.add(req["code"])
            if req["ref"] != "r_" + hashlib.sha256(("ref:" + rr["canal"] + ":req-1").encode()).hexdigest()[:8]:
                refs_ok = False
                detalhe_refs += f"ref_formula:{rr['canal']} "
            exp_ms = int(datetime.datetime.strptime(req["expires_at"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=datetime.timezone.utc).timestamp() * 1000)
            achou = [x for x in snap["refs"] if x[0] == rr["canal"] and x[1] == hashlib.sha256(req["code"].encode()).hexdigest() and x[2] == "req-1" and x[3] == exp_ms and x[4] is None]
            if not achou:
                refs_ok = False
                detalhe_refs += f"ref_banco:{rr['canal']} "
        if len(refs_set) != 3 or len(codes_set) != 3:
            refs_ok = False
            detalhe_refs += f"distintos={len(refs_set)}/{len(codes_set)} "
    cont.check("D1: request.opened real tem ref/code/choices/expires_at por canal e refs gravadas com hash", refs_ok, detalhe_refs)
    reqs = {r["id"]: r for r in snap["requests"]}
    cont.check("D1: req-1 decidido externo; req-2 cancelado", reqs.get("req-1", {}).get("estado") == "ja_decidido" and reqs["req-1"]["decisao_final"] == "resolved" and reqs["req-1"]["origem_final"] == "external" and reqs.get("req-2", {}).get("estado") == "cancelado", f"{reqs}")
    cont.check("D1: cursores avancam na ordem dos eventos", snap["cursors"].get("thread.run_settled") == "c3" and snap["cursors"].get("thread.needs_input") == "c2" and snap["cursors"].get("thread.input_resolved") == "c3", f"{snap['cursors']}")
    print(f"d1_fatos={len(f)} d1_outbox={len(snap['outbox'])} d1_reqs={len(reqs)}", flush=True)


def run_cenario_b(a, cont):
    port = a.port_base + 1
    root, db, tok, hub = cenario(a.work, a.secrets, "d2", port)
    hub.threads = {"thread-alpha": {"title": "Alpha", "status": "running", "latestRunId": None, "updatedAt": TS, "recentRuns": []}}
    hub.start(port)
    p = c.iniciar_bridge(c.args_run(root, base_url(port), tok, duration_ms=20000, reconcile_ms=60000), os.path.join(root, "bridge.out"))
    try:
        esperar(lambda: hub.list_calls >= 1, 4.0)
        time.sleep(0.25)
        hub.add_event("thread.input_resolved", fm.resolved_data("thread.input_resolved:req-early", "thread-alpha", "req-early", "approval", "resolved"))
        esperar(lambda: any(r[0] == "event_sent" and r[1] == "thread.input_resolved" for r in hub.requests), 4.0)
        time.sleep(0.3)
        hub.add_event("thread.needs_input", fm.needs_data("thread.needs_input:req-early", "thread-alpha", "req-early", "approval"))
        esperar(lambda: any(r[0] == "event_sent" and r[1] == "thread.needs_input" for r in hub.requests), 4.0)
        time.sleep(0.3)
        hub.add_event("thread.input_resolved", fm.resolved_data("thread.input_resolved:req-early", "thread-alpha", "req-early", "approval", "resolved"))
        esperar(lambda: len([r for r in hub.requests if r[0] == "event_sent" and r[1] == "thread.input_resolved"]) >= 2, 4.0)
        time.sleep(0.3)
    finally:
        encerrar(p, hub)
    f, snap = facts_dict(db)
    cont.check("D2: resolucao antes da abertura fica silenciosa e nao abre pedido",
               f == {"bridge.baseline": "bridge.baseline", "thread.input_resolved:req-early": "request.resolved.silent", "thread.needs_input:req-early": "request.opened.silent"},
               f"{f}")
    cont.check("D2: nenhum aviso e nenhum pedido aberto para resolucao antecipada", snap["outbox"] == [] and snap["requests"] == [], f"outbox={len(snap['outbox'])} reqs={snap['requests']}")
    cont.check("D2: cursores avancam mesmo nos eventos silenciosos", snap["cursors"].get("thread.needs_input") == "c1" and snap["cursors"].get("thread.input_resolved") == "c2", f"{snap['cursors']}")
    print(f"d2_outbox={len(snap['outbox'])} d2_cursors={snap['cursors']}", flush=True)


def run_cenario_c(a, cont):
    port = a.port_base + 2
    root, db, tok, hub = cenario(a.work, a.secrets, "d3", port)
    hub.threads = {
        "thread-alpha": {"title": "Alpha Perdida", "status": "running", "latestRunId": None, "updatedAt": TS, "recentRuns": []},
        "thread-beta": {"title": "Beta Perdida", "status": "running", "latestRunId": None, "updatedAt": TS, "recentRuns": []},
    }
    fase = {"notice": False, "sent": 0}

    def script(h, conn, name, cur, hb):
        try:
            conn.sendall(fm.CAB + fm.sse_active(cur, False, hb))
        except OSError:
            return
        sent = False
        last_hb = time.time()
        hb_cur = cur
        while not h.stop:
            if fase["notice"] and not sent:
                sent = True
                try:
                    if name == "thread.run_settled":
                        conn.sendall(fm.sse_data({"jsonrpc": "2.0", "method": "notifications/events/active",
                                                  "params": {"cursor": cur, "truncated": True, "heartbeatMs": hb,
                                                             "_meta": {"io.modelcontextprotocol/subscriptionId": 7}}}))
                    elif name == "thread.needs_input":
                        ruim = {"jsonrpc": "2.0", "method": "notifications/events/event",
                                "params": {"eventId": "evt_cjunk", "name": name, "timestamp": TS,
                                           "data": {"type": name, "occurredAt": TS}, "cursor": "cjunk",
                                           "_meta": {"io.modelcontextprotocol/subscriptionId": 7}}}
                        conn.sendall(fm.mf.sse_data(ruim))
                        hb_cur = "cjunk"
                    fase["sent"] += 1
                except OSError:
                    return
            if time.time() - last_hb > 0.3:
                try:
                    conn.sendall(fm.sse_heartbeat(hb_cur))
                except OSError:
                    return
                last_hb = time.time()
            time.sleep(0.005)

    hub.stream_script = script
    hub.start(port)
    p = c.iniciar_bridge(c.args_run(root, base_url(port), tok, duration_ms=20000, reconcile_ms=10000, tick_ms=80), os.path.join(root, "bridge.out"))
    try:
        esperar(lambda: hub.list_calls >= 1 and hub.read_calls >= 2, 5.0)
        time.sleep(0.2)
        reads_antes = hub.read_calls
        hub.threads["thread-alpha"].update({"status": "completed", "latestRunId": "run-lost", "updatedAt": fm.DIA + "T00:00:10.000Z",
                                            "recentRuns": [{"runId": "run-lost", "ordinal": 1, "status": "completed", "startedAt": TS, "completedAt": fm.DIA + "T00:00:11.000Z"}]})
        hub.threads["thread-beta"].update({"status": "failed", "latestRunId": "run-2", "updatedAt": fm.DIA + "T00:00:12.000Z",
                                           "recentRuns": [{"runId": "run-2", "ordinal": 1, "status": "failed", "startedAt": TS, "completedAt": fm.DIA + "T00:00:12.500Z"}]})
        fase["notice"] = True
        esperar(lambda: fase["sent"] >= 2, 4.0)
        esperar(lambda: hub.list_calls >= 2 and hub.read_calls >= 2, 4.0)
        time.sleep(0.3)
    finally:
        encerrar(p, hub)
    f, snap = facts_dict(db)
    cont.check("D3: eventos perdidos recuperados pela reconciliacao imediata",
               f.get("thread.run_settled:run-lost") == "run.completed" and f.get("thread.run_settled:run-2") == "run.failed"
               and f.get("event.rejected:thread.needs_input:cjunk") == "event.rejected", f"{f}")
    cont.check("D3: truncated + EventRejected juntos viram UMA reconciliacao (2 listas: baseline + disparada)", hub.list_calls == 2, f"list_calls={hub.list_calls}")
    erros = c.checar_exatamente_uma_vez(snap)
    cont.check("D3: exactly-once no outbox", not erros, "; ".join(erros[:3]))
    rows = out_fato(snap, "thread.run_settled:run-lost")
    ok, why, o = c.verificar_payload(rows[0]["payload"], "thread.run_settled:run-lost", "run.completed") if rows else (False, "sem linha", None)
    cont.check("D3: aviso reconciliado usa completedAt e titulo do read_thread", ok and o["occurred_at"] == fm.DIA + "T00:00:11.000Z" and o["thread"]["title"] == "Alpha Perdida", why)
    cont.check("D3: run_settled em all+important; completed so em all",
               sorted(r["canal"] for r in out_fato(snap, "thread.run_settled:run-lost")) == ["beta"]
               and sorted(r["canal"] for r in out_fato(snap, "thread.run_settled:run-2")) == ["alpha", "beta"], "")
    cont.check("D3: cursor de EventRejected persiste (nao reenvia em laco) e run_settled sem evento aceito fica sem cursor",
               snap["cursors"].get("thread.needs_input") == "cjunk" and "thread.run_settled" not in snap["cursors"], f"{snap['cursors']}")
    cont.check("D3: read_thread so nas duas threads que mudaram", hub.read_calls - reads_antes == 2, f"delta={hub.read_calls - reads_antes} (baseline={reads_antes})")
    print(f"d3_list_calls={hub.list_calls} d3_read_calls={hub.read_calls} d3_fatos={len(f)} d3_outbox={len(snap['outbox'])}", flush=True)


def run_cenario_d(a, cont):
    port = a.port_base + 3
    root, db, tok, hub = cenario(a.work, a.secrets, "d4", port)
    A = {"title": "A", "status": "running", "latestRunId": None, "updatedAt": TS, "recentRuns": []}
    X = {"title": "X nova", "status": "completed", "latestRunId": "run-x", "updatedAt": fm.DIA + "T00:00:20.000Z",
         "recentRuns": [{"runId": "run-x", "ordinal": 1, "status": "completed", "startedAt": TS, "completedAt": fm.DIA + "T00:00:21.000Z"}]}
    hub.threads = {"A": dict(A)}
    estado = {"fase": 0, "paginas": 0, "reads_x": 0}

    def items_from(threads):
        return [dict({"threadId": tid}, **info) for tid, info in threads.items()]

    def list_fn(args):
        cur = int(args.get("cursor") or 0)
        estado["paginas"] += 1
        if estado["fase"] == 1:
            if cur == 0:
                return {"projectId": None, "currentThreadId": None, "threads": items_from({"A": A}), "nextCursor": 1, "total": 2}
            hub.threads = {"X": dict(X), "A": dict(A)}
            estado["fase"] = 2
            return {"projectId": None, "currentThreadId": None, "threads": items_from({"A": A}), "nextCursor": None, "total": 2}
        return hub.default_list(args)

    def read_fn(tid):
        if tid == "X":
            estado["reads_x"] += 1
        return hub.default_read(tid)

    hub.list_fn = list_fn
    hub.read_fn = read_fn
    hub.start(port)
    p = c.iniciar_bridge(c.args_run(root, base_url(port), tok, duration_ms=20000, reconcile_ms=300, page_limit=1, max_pages=50), os.path.join(root, "bridge.out"))
    try:
        esperar(lambda: hub.list_calls >= 1 and hub.read_calls >= 1, 5.0)
        time.sleep(0.15)
        estado["fase"] = 1
        esperar(lambda: estado["reads_x"] >= 1, 5.0)
        time.sleep(0.3)
    finally:
        encerrar(p, hub)
    f, snap = facts_dict(db)
    cont.check("D4: thread que entrou no meio da paginacao e avisada na volta seguinte, uma vez",
               f.get("thread.run_settled:run-x") == "run.completed" and sorted(r["canal"] for r in out_fato(snap, "thread.run_settled:run-x")) == ["beta"], f"{f}")
    cont.check("D4: read_thread de X so depois da lista completa", estado["reads_x"] == 1, f"reads_x={estado['reads_x']} reqs={[r for r in hub.requests if r[0] in ('list','read')][:14]}")
    rows = out_fato(snap, "thread.run_settled:run-x")
    ok, why, o = c.verificar_payload(rows[0]["payload"], "thread.run_settled:run-x", "run.completed") if rows else (False, "sem linha", None)
    cont.check("D4: aviso de X completo", ok and o["thread"]["title"] == "X nova" and o["occurred_at"] == fm.DIA + "T00:00:21.000Z", why)
    print(f"d4_paginas={estado['paginas']} d4_list_calls={hub.list_calls} d4_reads_x={estado['reads_x']}", flush=True)


def run_cenario_e(a, cont):
    port = a.port_base + 4
    root, db, tok, hub = cenario(a.work, a.secrets, "d5", port)
    A_run = {"title": "A", "status": "running", "latestRunId": None, "updatedAt": TS, "recentRuns": []}
    A_fin = {"title": "A final", "status": "completed", "latestRunId": "run-incomplete", "updatedAt": fm.DIA + "T00:00:30.000Z",
             "recentRuns": [{"runId": "run-incomplete", "ordinal": 1, "status": "completed", "startedAt": TS, "completedAt": fm.DIA + "T00:00:31.000Z"}]}
    hub.threads = {"A": dict(A_run)}
    estado = {"fase": 0, "inc": 0, "read_fase": []}

    def list_fn(args):
        if estado["fase"] == 1:
            estado["inc"] += 1
            if estado["inc"] >= 4:
                estado["fase"] = 2
            return {"projectId": None, "currentThreadId": None, "threads": [dict({"threadId": "A"}, **A_fin)], "nextCursor": 0, "total": 1}
        return hub.default_list(args)

    def read_fn(tid):
        if estado["fase"] >= 1:
            estado["read_fase"].append(estado["fase"])
        return hub.default_read(tid)

    hub.list_fn = list_fn
    hub.read_fn = read_fn
    hub.start(port)
    p = c.iniciar_bridge(c.args_run(root, base_url(port), tok, duration_ms=20000, reconcile_ms=150, retry_ms=120), os.path.join(root, "bridge.out"))
    try:
        esperar(lambda: hub.list_calls >= 1 and hub.read_calls >= 1, 5.0)
        time.sleep(0.15)
        hub.threads["A"] = dict(A_fin)
        estado["fase"] = 1
        esperar(lambda: len(estado["read_fase"]) >= 1, 5.0)
        time.sleep(0.3)
    finally:
        encerrar(p, hub)
    f, snap = facts_dict(db)
    cont.check("D5: lista incompleta e ignorada ate vir completa", f.get("thread.run_settled:run-incomplete") == "run.completed" and estado["inc"] >= 3, f"fatos={f} inc={estado['inc']}")
    cont.check("D5: nenhuma leitura de thread enquanto a lista era incompleta", len(estado["read_fase"]) >= 1 and all(x == 2 for x in estado["read_fase"]), f"read_fase={estado['read_fase']}")
    cont.check("D5: aviso unico no canal elegivel", sorted(r["canal"] for r in out_fato(snap, "thread.run_settled:run-incomplete")) == ["beta"], "")
    print(f"d5_list_calls={hub.list_calls} d5_incompletas={estado['inc']} d5_reads={len(estado['read_fase'])}", flush=True)

    port2 = a.port_base + 5
    root2, db2, tok2, hub2 = cenario(a.work, a.secrets, "d6", port2)
    B_run = {"title": "B", "status": "running", "latestRunId": None, "updatedAt": TS, "recentRuns": []}
    B_fin = {"title": "B final", "status": "failed", "latestRunId": "run-err", "updatedAt": fm.DIA + "T00:00:40.000Z",
             "recentRuns": [{"runId": "run-err", "ordinal": 1, "status": "failed", "startedAt": TS, "completedAt": fm.DIA + "T00:00:41.000Z"}]}
    hub2.threads = {"B": dict(B_run)}
    est2 = {"fase": 0, "erros": 0, "read_fase": []}

    def list_fn2(args):
        cur = int(args.get("cursor") or 0)
        if est2["fase"] == 1:
            if cur == 0:
                return {"projectId": None, "currentThreadId": None, "threads": [dict({"threadId": "B"}, **B_fin)], "nextCursor": 1, "total": 1}
            est2["erros"] += 1
            if est2["erros"] >= 2:
                est2["fase"] = 2
            return (500, b"{}")
        return hub2.default_list(args)

    def read_fn2(tid):
        if est2["fase"] >= 1:
            est2["read_fase"].append(est2["fase"])
        return hub2.default_read(tid)

    hub2.list_fn = list_fn2
    hub2.read_fn = read_fn2
    hub2.start(port2)
    p2 = c.iniciar_bridge(c.args_run(root2, base_url(port2), tok2, duration_ms=20000, reconcile_ms=150, retry_ms=120, page_limit=1), os.path.join(root2, "bridge.out"))
    try:
        esperar(lambda: hub2.list_calls >= 1 and hub2.read_calls >= 1, 5.0)
        time.sleep(0.15)
        hub2.threads["B"] = dict(B_fin)
        est2["fase"] = 1
        esperar(lambda: len(est2["read_fase"]) >= 1, 5.0)
        time.sleep(0.3)
    finally:
        encerrar(p2, hub2)
    f2, snap2 = facts_dict(db2)
    cont.check("D6: erro no meio da lista nao processa meia lista e tenta de novo", f2.get("thread.run_settled:run-err") == "run.failed" and est2["erros"] >= 2, f"fatos={f2} erros={est2['erros']}")
    cont.check("D6: read_thread so depois da lista completa", len(est2["read_fase"]) >= 1 and all(x == 2 for x in est2["read_fase"]), f"read_fase={est2['read_fase']}")
    cont.check("D6: outbox exactly-once", not c.checar_exatamente_uma_vez(snap2) and sorted(r["canal"] for r in out_fato(snap2, "thread.run_settled:run-err")) == ["alpha", "beta"], "")
    print(f"d6_erros={est2['erros']} d6_list_calls={hub2.list_calls} d6_reads={len(est2['read_fase'])}", flush=True)


def run_cenario_f(a, cont):
    port = a.port_base + 6
    root, db, tok, hub = cenario(a.work, a.secrets, "d7", port)
    hub.threads = {
        "thread-wait": {"title": "Espera Sintética", "status": "running", "latestRunId": "run-w", "updatedAt": TS, "waitingForInput": True, "recentRuns": []},
        "thread-gamma": {"title": "Gamma Real", "status": "running", "latestRunId": "run-g", "updatedAt": TS, "waitingForInput": False, "recentRuns": []},
        "thread-sub": {"title": "Sub Silencioso", "status": "completed", "latestRunId": "run-subb", "updatedAt": TS, "relationshipToParent": "subagent", "recentRuns": []},
    }
    reads_sub = {"n": 0}
    orig_read7 = hub.default_read

    def read_fn7(tid):
        if tid == "thread-sub":
            reads_sub["n"] += 1
        return orig_read7(tid)

    hub.read_fn = read_fn7
    hub.start(port)
    p = c.iniciar_bridge(c.args_run(root, base_url(port), tok, duration_ms=20000, reconcile_ms=150, retry_ms=150, tick_ms=20), os.path.join(root, "bridge.out"))
    try:
        # baseline = volta 0; volta 1 (list_calls>=2) emite o aviso sintetico; list_calls>=3 confirma que a volta terminou
        esperar(lambda: hub.list_calls >= 3, 5.0)
        time.sleep(0.1)
        hub.add_event("thread.needs_input", fm.needs_data("thread.needs_input:req-late", "thread-wait", "req-late", "approval"))
        hub.add_event("thread.needs_input", fm.needs_data("thread.needs_input:req-real", "thread-gamma", "req-real", "question"))
        esperar(lambda: len([r for r in hub.requests if r[0] == "event_sent" and r[1] == "thread.needs_input"]) >= 2, 4.0)
        time.sleep(0.25)
        hub.threads["thread-wait"]["waitingForInput"] = False
        hub.threads["thread-wait"]["updatedAt"] = fm.DIA + "T00:00:50.000Z"
        hub.threads["thread-gamma"]["updatedAt"] = fm.DIA + "T00:00:50.000Z"
        hub.threads["thread-sub"]["updatedAt"] = fm.DIA + "T00:00:55.000Z"
        hub.threads["thread-sub"]["latestRunId"] = "run-subb2"
        base_calls = hub.list_calls
        esperar(lambda: hub.list_calls >= base_calls + 4, 5.0)
        time.sleep(0.25)
    finally:
        encerrar(p, hub)
    f, snap = facts_dict(db)
    idle = {"bridge.baseline", "thread.waiting:thread-wait:run-w", "thread.needs_input:req-late", "thread.needs_input:req-real",
            "thread.input_resolved:req-late", "thread.input_resolved:req-real", "thread.run_settled:run-subb"}
    cont.check("D7: conjunto final de fatos exato", set(f.keys()) == idle and f.get("thread.run_settled:run-subb") == "run.settled", f"{sorted(f.items())}")
    cont.check("D7: thread subagente nunca le runs nem avisa (historico ou mudanca)",
               reads_sub["n"] == 0 and "thread.run_settled:run-subb2" not in f
               and all(r["fato_id"] != "thread.run_settled:run-subb" for r in snap["outbox"]),
               f"reads={reads_sub['n']} fatos={sorted(f.keys())}")
    erros = c.checar_exatamente_uma_vez(snap)
    cont.check("D7: outbox exactly-once por canal elegivel", not erros and len(snap["outbox"]) == 12, f"n={len(snap['outbox'])} {erros[:3]}")
    reqs = {r["id"]: r for r in snap["requests"]}
    cont.check("D7: pedidos encerrados como resolvidos externos em duas voltas sem espera",
               set(reqs.keys()) == {"req-late", "req-real"} and all(r["estado"] == "ja_decidido" and r["decisao_final"] == "resolved" and r["origem_final"] == "external" for r in reqs.values()), f"{reqs}")
    rows = out_fato(snap, "thread.waiting:thread-wait:run-w")
    okw, whyw, ow = c.verificar_payload(rows[0]["payload"], "thread.waiting:thread-wait:run-w", "request.opened", "unknown") if rows else (False, "sem linha", None)
    cont.check("D7: payload sintetico (kind unknown, titulo limpo)", okw and ow["thread"]["title"] == "Espera Sintética" and "aguardando uma resposta" in ow["text"], whyw)
    cont.check("D7: evento real depois do sintetico nao avisa de novo", out_fato(snap, "thread.needs_input:req-late") == [] and f.get("thread.needs_input:req-late") == "request.opened.silent", f"{f}")
    cont.check("D7: pedido real de outra thread avisou (question)",
               sorted(r["canal"] for r in out_fato(snap, "thread.needs_input:req-real")) == ["alpha", "beta", "gamma"], "")
    rows = out_fato(snap, "thread.input_resolved:req-late")
    ok, why, o = c.verificar_payload(rows[0]["payload"], "thread.input_resolved:req-late", "request.resolved", "unknown") if rows else (False, "sem linha", None)
    cont.check("D7: payload de encerramento por reconciliacao (kind unknown, titulo da lista)", ok and o["thread"]["title"] == "Espera Sintética", why)
    cont.check("D7: sintetico nao repetiu em voltas seguintes", len([k for k in f if k.startswith("thread.waiting:")]) == 1, f"{sorted(f.keys())}")
    print(f"d7_fatos={len(f)} d7_outbox={len(snap['outbox'])} d7_reqs={len(reqs)} d7_list_calls={hub.list_calls}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--secrets", required=True)
    ap.add_argument("--port-base", type=int, default=49430)
    a = ap.parse_args()
    cont = c.Contador("D")
    for fn in (run_cenario_a, run_cenario_b, run_cenario_c, run_cenario_d, run_cenario_e, run_cenario_f):
        try:
            fn(a, cont)
        except Exception as e:
            cont.check(f"D: cenario {fn.__name__} sem excecao", False, repr(e)[:300])
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
