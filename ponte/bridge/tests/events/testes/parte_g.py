#!/usr/bin/env python3
"""Parte G: banco ocupado e erro de gravacao — nada perdido, nada repetido.

Windows: o bsqlite mantem a trava exclusiva de escritor enquanto a conexao vive
(README, Locking), entao a disputa por escritor so e possivel antes de a ponte abrir.
G1 ocupa o banco com um escritor sqlite antes da partida: a ponte recusa abrir
(RUN_OPEN_ERROR error=busy), nao consome nada; liberado o banco, a ponte sobe e entrega
tudo uma vez. G2 cria um trigger que aborta o INSERT de um fato especifico: a ponte
tenta, falha (sink Failed), reconecta e reentrega sem avancar o cursor; com o trigger
removido e a ponte reiniciada, o evento pendente e o seguinte saem uma vez so.
"""
import argparse
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c
import fake_mcp as fm

TS = fm.TS


def esperar(cond, timeout=8.0, step=0.01):
    fim = time.time() + timeout
    while time.time() < fim:
        try:
            if cond():
                return True
        except Exception:
            pass
        time.sleep(step)
    return False


def out_fato(snap, fato):
    return [r for r in snap["outbox"] if r["fato_id"] == fato]


def sql_exec(root, sql, timeout=10):
    return c.rodar([c.BIN, "sql-exec", "--root", c.winpath(root), "--db", "ponte.sqlite", "--sql", sql], timeout=timeout)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--secrets", required=True)
    ap.add_argument("--port-base", type=int, default=49470)
    a = ap.parse_args()
    cont = c.Contador("G")

    # ---------------- G1: banco ocupado na partida ----------------
    port = a.port_base
    root = os.path.join(a.work, "g1")
    c.preparar_raiz(root)
    db = c.init_db(root)
    tok = c.escrever_token(a.secrets, "tok-g1.txt", "tok-g1")
    hub = fm.Hub()
    hub.threads = {"thread-alpha": {"title": "G Ocupado", "status": "running", "latestRunId": None, "updatedAt": TS, "recentRuns": []}}
    hub.add_event("thread.run_settled", fm.run_data("thread.run_settled:run-busy", "thread-alpha", "run-busy", "completed"))
    hub.add_event("thread.run_settled", fm.run_data("thread.run_settled:run-sent", "thread-alpha", "run-sent", "failed"))
    hub.start(port)
    lock_con = sqlite3.connect(db, timeout=5.0, isolation_level=None)
    lock_con.execute("BEGIN IMMEDIATE")
    t_ini = time.time()
    if c.WIN:
        r1 = c.rodar(c.args_run(root, f"http://127.0.0.1:{port}", tok, duration_ms=20000, reconcile_ms=60000), timeout=20)
        r1_out = r1.stdout or ""
        r1_rc = r1.returncode
    else:
        # Fora do Windows a ponte abre o banco ocupado; as gravacoes e que falham.
        p0 = c.iniciar_bridge(c.args_run(root, f"http://127.0.0.1:{port}", tok, duration_ms=60000, reconcile_ms=60000), os.path.join(root, "bridge1.out"))
        time.sleep(7.0)
        r1_rc = p0.poll()
        c.parar_bridge(p0)
        r1_out = c.ler_texto(os.path.join(root, "bridge1.out"))
    t_open = time.time() - t_ini
    lock_con.execute("ROLLBACK")
    lock_con.close()
    s0 = c.snapshot(db)
    recusou = r1_rc == 1 and "RUN_OPEN_ERROR error=busy" in r1_out
    cont.check("G1: banco ocupado por outro escritor na partida — sem trap e sem consumir nada",
               (recusou or (not c.WIN and r1_rc is None)) and "trap" not in r1_out and s0["facts"] == [] and s0["outbox"] == [] and s0["cursors"] == {},
               f"rc={r1_rc} out={r1_out[:160]!r} fatos={s0['facts']}")
    if recusou:
        cont.check("G1: nenhuma conexao de stream antes de abrir o banco", all(v == 0 for v in hub.stream_conns.values()), f"{hub.stream_conns}")
    else:
        cont.check("G1: ponte aberta com banco ocupado segue viva e reentrega", hub.stream_conns["thread.run_settled"] >= 1, f"{hub.stream_conns}")
    with hub.lock:
        hub.requests.clear()
    p = c.iniciar_bridge(c.args_run(root, f"http://127.0.0.1:{port}", tok, duration_ms=20000, reconcile_ms=60000), os.path.join(root, "bridge2.out"))
    try:
        esperar(lambda: len([r for r in hub.requests if r[0] == "event_sent"]) >= 2, 5.0)
        time.sleep(0.4)
    finally:
        hub.parar()
        c.parar_bridge(p)
    s = c.snapshot(db)
    f = dict(s["facts"])
    cont.check("G1: liberado o banco, os eventos pendentes saem uma vez so",
               f.get("thread.run_settled:run-busy") == "run.completed" and f.get("thread.run_settled:run-sent") == "run.failed"
               and s["cursors"].get("thread.run_settled") == "c2", f"fatos={f} cursors={s['cursors']}")
    erros = c.checar_exatamente_uma_vez(s)
    cont.check("G1: exactly-once (completed so em all; failed em all+important)",
               not erros and sorted(r["canal"] for r in out_fato(s, "thread.run_settled:run-busy")) == ["beta"]
               and sorted(r["canal"] for r in out_fato(s, "thread.run_settled:run-sent")) == ["alpha", "beta"] and len(s["outbox"]) == 3,
               f"outbox={len(s['outbox'])} erros={erros[:3]}")
    rows = out_fato(s, "thread.run_settled:run-busy")
    ok, why, o = c.verificar_payload(rows[0]["payload"], "thread.run_settled:run-busy", "run.completed") if rows else (False, "sem linha", None)
    cont.check("G1: payload integro", ok and o["thread"]["title"] == "G Ocupado", why)
    print(f"g1_open_busy_s={t_open:.2f} g1_rc={r1_rc} g1_fatos={len(f)} g1_outbox={len(s['outbox'])}", flush=True)

    # ---------------- G2: erro de gravacao no meio da operacao ----------------
    port = a.port_base + 1
    root = os.path.join(a.work, "g2")
    c.preparar_raiz(root)
    db = c.init_db(root)
    tok = c.escrever_token(a.secrets, "tok-g2.txt", "tok-g2")
    rtr = sql_exec(root, "CREATE TRIGGER fail_facts BEFORE INSERT ON facts WHEN NEW.id = 'thread.run_settled:run-errg' BEGIN SELECT RAISE(ABORT, 'injected'); END")
    cont.check("G2: trigger de erro criado antes da ponte", rtr.returncode == 0 and "SQL_OK" in (rtr.stdout or ""), c.texto(rtr)[:200])
    hub = fm.Hub()
    hub.threads = {"thread-alpha": {"title": "G Erro", "status": "running", "latestRunId": None, "updatedAt": TS, "recentRuns": []}}
    hub.add_event("thread.run_settled", fm.run_data("thread.run_settled:run-good", "thread-alpha", "run-good", "completed"))
    hub.add_event("thread.run_settled", fm.run_data("thread.run_settled:run-errg", "thread-alpha", "run-errg", "completed"))
    hub.start(port)
    p = c.iniciar_bridge(c.args_run(root, f"http://127.0.0.1:{port}", tok, duration_ms=20000, reconcile_ms=60000), os.path.join(root, "bridge1.out"))
    try:
        # run-good (c1) e aceito; run-errg (c2) falha na gravacao -> sink Failed -> reconecta e reentrega
        esperar(lambda: len([r for r in hub.requests if r[0] == "event_sent" and r[2] == "c2"]) >= 2 and hub.stream_conns["thread.run_settled"] >= 2, 10.0)
        time.sleep(0.3)
    finally:
        c.parar_bridge(p)
    s1 = c.snapshot(db)
    f1 = dict(s1["facts"])
    reconexoes = hub.stream_conns["thread.run_settled"]
    envios_errg = len([r for r in hub.requests if r[0] == "event_sent" and r[2] == "c2"])
    cont.check("G2: erro de gravacao — fato com defeito nao entra, cursor nao avanca e o cliente reentrega",
               reconexoes >= 2 and envios_errg >= 2 and f1.get("thread.run_settled:run-good") == "run.completed"
               and "thread.run_settled:run-errg" not in f1 and s1["cursors"].get("thread.run_settled") == "c1"
               and len(s1["outbox"]) == 1 and s1["outbox"][0]["canal"] == "beta",
               f"reconexoes={reconexoes} envios_errg={envios_errg} fatos={f1} cursors={s1['cursors']} outbox={len(s1['outbox'])}")
    rdr = sql_exec(root, "DROP TRIGGER fail_facts")
    cont.check("G2: trigger removido com a ponte parada", rdr.returncode == 0 and "SQL_OK" in (rdr.stdout or ""), c.texto(rdr)[:200])
    hub.add_event("thread.run_settled", fm.run_data("thread.run_settled:run-ok", "thread-alpha", "run-ok", "cancelled"))
    p = c.iniciar_bridge(c.args_run(root, f"http://127.0.0.1:{port}", tok, duration_ms=20000, reconcile_ms=60000), os.path.join(root, "bridge2.out"))
    try:
        esperar(lambda: len([r for r in hub.requests if r[0] == "event_sent" and r[2] == "c3"]) >= 1, 6.0)
        time.sleep(0.5)
    finally:
        hub.parar()
        c.parar_bridge(p)
    s2 = c.snapshot(db)
    f2 = dict(s2["facts"])
    cont.check("G2: ponte reiniciada retoma do cursor salvo e entrega o pendente e o seguinte",
               f2.get("thread.run_settled:run-errg") == "run.completed" and f2.get("thread.run_settled:run-ok") == "run.cancelled"
               and s2["cursors"].get("thread.run_settled") == "c3", f"fatos={f2} cursors={s2['cursors']}")
    erros = c.checar_exatamente_uma_vez(s2)
    cont.check("G2: exactly-once nos tres fatos (completed em all+important; cancelled so em all)",
               not erros and len(s2["outbox"]) == 3
               and sorted(r["canal"] for r in out_fato(s2, "thread.run_settled:run-good")) == ["beta"]
               and sorted(r["canal"] for r in out_fato(s2, "thread.run_settled:run-errg")) == ["beta"]
               and sorted(r["canal"] for r in out_fato(s2, "thread.run_settled:run-ok")) == ["beta"],
               f"outbox={len(s2['outbox'])} erros={erros[:3]}")
    cont.check("G2: run-good nao repetiu no reinicio", len([k for k in f2 if k == "thread.run_settled:run-good"]) == 1 and len(f2) == 4, f"{f2}")
    print(f"g2_reconexoes={reconexoes} g2_envios_errg={envios_errg} g2_fatos={len(f2)} g2_outbox={len(s2['outbox'])}", flush=True)
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
