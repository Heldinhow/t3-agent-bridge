#!/usr/bin/env python3
"""Parte H: casos achados na revisao da 2B.

H1 segundo pedido na mesma execucao depois do aviso sintetico tem de avisar.
H2 execucao antiga cujo fato ja saiu na limpeza de 30 dias nao vira novidade.
H3 thread que sempre falha na leitura nao trava a linha de base nem as outras.
H4 falha de gravacao na volta ao normal: o aviso sai quando o banco aceitar.
H5 token recusado, permissao insuficiente e protocolo incompativel de ponta a ponta.
"""
import argparse
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c
import fake_mcp as fm


def iso(delta_s=0.0):
    t = time.time() + delta_s
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".%03dZ" % int((t % 1) * 1000)


def esperar(cond, timeout=6.0):
    fim = time.time() + timeout
    while time.time() < fim:
        if cond():
            return True
        time.sleep(0.02)
    return False


def canais(snap, fato):
    return sorted(r["canal"] for r in snap["outbox"] if r["fato_id"] == fato)


def sql_exec(root, sql):
    r = c.rodar([c.BIN, "sql-exec", "--root", c.winpath(root), "--db", "ponte.sqlite", "--sql", sql], timeout=10)
    if "SQL_OK" not in (r.stdout or ""):
        raise RuntimeError(c.texto(r)[:200])


def cenario(a, nome):
    root = os.path.join(a.work, nome)
    c.preparar_raiz(root)
    return root, c.init_db(root), c.escrever_token(a.secrets, f"tok-{nome}.txt", f"tok-{nome}")


def ponte(root, port, tok, saida="bridge.out", **kw):
    kw.setdefault("reconcile_ms", 150)
    kw.setdefault("retry_ms", 150)
    return c.iniciar_bridge(c.args_run(root, f"http://127.0.0.1:{port}", tok, duration_ms=30000, tick_ms=20, **kw), os.path.join(root, saida))


def th(titulo, status, run, upd, runs=(), **mais):
    return dict({"title": titulo, "status": status, "latestRunId": run, "updatedAt": upd, "recentRuns": list(runs)}, **mais)


def execucao(rid, status, fim, ordinal=1):
    return {"runId": rid, "ordinal": ordinal, "status": status, "startedAt": fim, "completedAt": fim}


def h1(a, cont, port):
    root, db, tok = cenario(a, "h1")
    hub = fm.Hub()
    hub.threads = {"t-w": th("Espera", "running", "run-w", iso(), waitingForInput=True)}
    hub.start(port)
    antes = iso(-30)
    p = ponte(root, port, tok)
    try:
        esperar(lambda: hub.list_calls >= 5)
        # atrasado: aberto antes do aviso sintetico, que ja o cobriu
        hub.add_event("thread.needs_input", fm.needs_data("thread.needs_input:req-1", "t-w", "req-1", "approval", occurred=antes))
        time.sleep(0.4)
        hub.add_event("thread.input_resolved", fm.resolved_data("thread.input_resolved:req-1", "t-w", "req-1", "approval", "resolved", occurred=iso()))
        time.sleep(0.4)
        hub.add_event("thread.needs_input", fm.needs_data("thread.needs_input:req-2", "t-w", "req-2", "approval", occurred=iso()))
        time.sleep(0.8)
    finally:
        hub.parar()
        c.parar_bridge(p)
    s = c.snapshot(db)
    cont.check("H1: aviso sintetico saiu e o evento atrasado do mesmo pedido nao repete",
               len(canais(s, "thread.waiting:t-w:run-w")) == 3 and canais(s, "thread.needs_input:req-1") == [], f"{s['facts']}")
    cont.check("H1: segundo pedido da mesma execucao avisa nos 3 canais", canais(s, "thread.needs_input:req-2") == ["alpha", "beta", "gamma"], f"{s['facts']}")


def h2(a, cont, port):
    root, db, tok = cenario(a, "h2")
    velho, novo = iso(-40 * 86400), iso(-3600)
    hub = fm.Hub()
    hub.threads = {"t-old": th("Velha", "failed", "run-old", velho, [execucao("run-old", "failed", velho)]),
                   "t-mix": th("Mista", "running", "run-now", iso(), [execucao("run-old2", "failed", velho)])}
    hub.start(port)
    p = ponte(root, port, tok, "b1.out")
    try:
        esperar(lambda: hub.list_calls >= 3)
    finally:
        c.parar_bridge(p)
    # o que a limpeza de 30 dias faz com fatos ja entregues ou silenciosos
    sql_exec(root, "DELETE FROM facts WHERE id LIKE 'thread.run_settled:%'")
    # e uma execucao que falhou com a ponte parada, ha uma hora
    hub.threads["t-new"] = th("Nova", "failed", "run-new", novo, [execucao("run-new", "failed", novo)])
    antes = hub.list_calls
    p = ponte(root, port, tok, "b2.out")
    try:
        esperar(lambda: hub.list_calls >= antes + 3)
        time.sleep(0.2)
    finally:
        hub.parar()
        c.parar_bridge(p)
    s = c.snapshot(db)
    cont.check("H2: execucoes de 40 dias atras nao viram novidade depois da limpeza",
               canais(s, "thread.run_settled:run-old") == [] and canais(s, "thread.run_settled:run-old2") == [], f"{[(r['canal'], r['fato_id']) for r in s['outbox']]}")
    cont.check("H2: falha de uma hora atras, com a ponte parada, avisa", canais(s, "thread.run_settled:run-new") == ["alpha", "beta"], f"{s['facts']}")


def h3(a, cont, port):
    root, db, tok = cenario(a, "h3")
    hub = fm.Hub()
    hub.threads = {"t-ruim": th("Ruim", "running", "run-r", iso()), "t-boa": th("Boa", "running", "run-b", iso())}
    hub.read_fn = lambda tid: None if tid == "t-ruim" else hub.default_read(tid)
    hub.start(port)
    p = ponte(root, port, tok)
    try:
        esperar(lambda: hub.list_calls >= 4)
        fim = iso()
        hub.threads["t-boa"] = th("Boa", "failed", "run-b", fim, [execucao("run-b", "failed", fim)])
        hub.threads["t-ruim"] = th("Ruim", "failed", "run-r", fim, [execucao("run-r", "failed", fim)])
        antes = hub.list_calls
        esperar(lambda: hub.list_calls >= antes + 4)
        time.sleep(0.2)
    finally:
        hub.parar()
        c.parar_bridge(p)
    s = c.snapshot(db)
    cont.check("H3: thread ilegivel nao trava a linha de base", "bridge.baseline" in dict(s["facts"]), f"{s['facts']}")
    cont.check("H3: a outra thread avisa", canais(s, "thread.run_settled:run-b") == ["alpha", "beta"], f"{s['facts']}")
    cont.check("H3: a thread ilegivel avisa com o que a lista informa", canais(s, "thread.run_settled:run-r") == ["alpha", "beta"], f"{s['facts']}")


def h4(a, cont, port):
    root, db, tok = cenario(a, "h4")
    p = ponte(root, port, tok, "b1.out", alert_ms=300, extra=["--connect-timeout-ms", "300"])
    time.sleep(1.5)
    c.parar_bridge(p)
    s = c.snapshot(db)
    cont.check("H4: alerta de T3 inacessivel gravado", len(canais(s, "bridge.alert:unreachable:1")) == 3, f"{s['facts']}")
    limite = int(time.time()) + 3
    sql_exec(root, "CREATE TRIGGER falha_volta BEFORE INSERT ON facts WHEN NEW.id LIKE 'bridge.alert:recovered:%' "
                   f"AND NEW.criado_em < {limite * 1000} BEGIN SELECT RAISE(ABORT, 'injetado'); END")
    hub = fm.Hub()
    hub.start(port)
    p = ponte(root, port, tok, "b2.out", alert_ms=300)
    try:
        time.sleep(max(0.0, limite - time.time()) + 1.5)
    finally:
        hub.parar()
        c.parar_bridge(p)
    s = c.snapshot(db)
    cont.check("H4: volta ao normal avisa mesmo depois de falha de gravacao", len(canais(s, "bridge.alert:recovered:unreachable:1")) == 3, f"{s['facts']}")


def h5(a, cont, port):
    for i, (status, cod) in enumerate(((401, "token_refused"), (403, "insufficient_scope"), (404, "protocol_incompatible"))):
        root, db, tok = cenario(a, f"h5-{cod}")
        hub = fm.Hub()

        def recusa(h, conn, name, cur, hb, status=status):
            fm.mf.enviar(conn, fm.mf.montar_resposta(status, b"{}", ctype="application/json", reason="Recusado"))

        hub.stream_script = recusa
        hub.list_fn = lambda args, status=status: (status, b"{}")
        hub.start(port + i)
        p = ponte(root, port + i, tok, alert_ms=300)
        try:
            time.sleep(1.6)
            hub.list_fn = None
            hub.stream_script = None
            esperar(lambda: hub.list_calls >= 1 and all(n in [o[0] for o in hub.stream_opens[-6:]] for n in fm.STREAMS))
            time.sleep(1.6)
        finally:
            hub.parar()
            c.parar_bridge(p)
        s = c.snapshot(db)
        alertas = {k for k, _ in s["facts"] if k.startswith("bridge.alert")}
        cont.check(f"H5: {cod} gera 1 alerta e 1 volta ao normal", alertas == {f"bridge.alert:{cod}:1", f"bridge.alert:recovered:{cod}:1"} and len(s["outbox"]) == 6, f"{alertas} outbox={len(s['outbox'])}")


def h6(a, cont, port):
    """Maquina de um nucleo so: os 3 streams e a reconciliacao rodam todos."""
    root, db, tok = cenario(a, "h6")
    hub = fm.Hub()
    hub.start(port)
    args = c.args_run(root, f"http://127.0.0.1:{port}", tok, duration_ms=30000, tick_ms=20, reconcile_ms=150, retry_ms=150)
    p = c.iniciar_bridge(args, os.path.join(root, "bridge.out"), env=dict(os.environ, BLOOD_THREADS="1"))
    try:
        ok = esperar(lambda: hub.list_calls >= 2 and all(hub.stream_conns.get(n, 0) >= 1 for n in fm.STREAMS))
    finally:
        hub.parar()
        c.parar_bridge(p)
    cont.check("H6: com um nucleo, 3 streams e reconciliacao rodam juntos", ok, f"listas={hub.list_calls} streams={hub.stream_conns}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--secrets", required=True)
    ap.add_argument("--port-base", type=int, default=49460)
    a = ap.parse_args()
    cont = c.Contador("H")

    def seguro(fn, port):
        try:
            fn(a, cont, port)
        except Exception as e:
            cont.check(f"H: {fn.__name__} sem excecao", False, repr(e)[:300])

    ts = [threading.Thread(target=seguro, args=(fn, a.port_base + i)) for i, fn in enumerate((h1, h2, h3, h4, h6))] + [threading.Thread(target=seguro, args=(h5, a.port_base + 5))]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
