#!/usr/bin/env python3
"""Parte F: primeira partida com historico; reinicio nao repete; alerta unico por episodio
(mesmo depois de reiniciar a ponte) e aviso de volta ao normal."""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c
import fake_mcp as fm

TS = fm.TS


def esperar(cond, timeout=8.0, step=0.02):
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


def run_historico(a, cont):
    port = a.port_base
    root = os.path.join(a.work, "f1")
    c.preparar_raiz(root)
    db = c.init_db(root)
    tok = c.escrever_token(a.secrets, "tok-f1.txt", "tok-f1")
    hub = fm.Hub()
    hub.threads = {
        "h-done": {"title": "Historico Concluido", "status": "completed", "latestRunId": "run-done", "updatedAt": TS,
                   "recentRuns": [{"runId": "run-done", "ordinal": 1, "status": "completed", "startedAt": TS, "completedAt": fm.DIA + "T00:00:01.000Z"}]},
        "h-fail": {"title": "Historico Falho", "status": "failed", "latestRunId": "run-fail", "updatedAt": TS,
                   "recentRuns": [{"runId": "run-old", "ordinal": 1, "status": "completed", "startedAt": TS, "completedAt": fm.DIA + "T00:00:02.000Z"},
                                  {"runId": "run-fail", "ordinal": 2, "status": "failed", "startedAt": TS, "completedAt": fm.DIA + "T00:00:03.000Z"}]},
        "h-wait": {"title": "Historico Pendente", "status": "running", "latestRunId": "run-wait", "updatedAt": TS, "waitingForInput": True, "recentRuns": []},
        "h-sub": {"title": "Historico Subagente", "status": "completed", "latestRunId": "run-subhist", "updatedAt": TS, "relationshipToParent": "subagent",
                  "recentRuns": [{"runId": "run-subhist", "ordinal": 1, "status": "completed", "startedAt": TS, "completedAt": fm.DIA + "T00:00:04.000Z"}]},
    }
    hub.start(port)
    # ---- primeira partida ----
    p1 = c.iniciar_bridge(c.args_run(root, f"http://127.0.0.1:{port}", tok, duration_ms=20000, reconcile_ms=150, retry_ms=150), os.path.join(root, "bridge1.out"))
    try:
        cont.check("F1: primeira partida completa baseline e avisa pedido pendente",
                   esperar(lambda: hub.list_calls >= 3 and hub.stream_conns.get("thread.run_settled", 0) >= 1, 8.0), f"lists={hub.list_calls}")
        time.sleep(0.2)
    finally:
        hub.parar()
        c.parar_bridge(p1)
    s1 = c.snapshot(db)
    f1 = dict(s1["facts"])
    hist = {"thread.run_settled:run-done": "run.settled", "thread.run_settled:run-old": "run.settled",
            "thread.run_settled:run-fail": "run.settled", "thread.run_settled:run-subhist": "run.settled"}
    cont.check("F1: historico (inclusive execucoes intermediarias) vira fato silencioso", all(f1.get(k) == v for k, v in hist.items()) and f1.get("bridge.baseline") == "bridge.baseline", f"{sorted(f1.items())}")
    cont.check("F1: historico nao gera aviso; so o pedido pendente avisa", sorted(r["fato_id"] for r in s1["outbox"]) == ["thread.waiting:h-wait:run-wait"] * 3 and len(s1["outbox"]) == 3, f"{[(r['canal'], r['fato_id']) for r in s1['outbox']]}")
    row = out_fato(s1, "thread.waiting:h-wait:run-wait")
    ok, why, o = c.verificar_payload(row[0]["payload"], "thread.waiting:h-wait:run-wait", "request.opened", "unknown") if row else (False, "sem linha", None)
    cont.check("F1: payload do pedido pendente", ok and o["thread"]["title"] == "Historico Pendente", why)
    cont.check("F1: primeira partida leu os runs das threads nao-subagente (3)", hub.read_calls == 3, f"read_calls={hub.read_calls}")

    # ---- reinicio da ponte: nao repete nada ----
    hub = fm.Hub()
    hub.threads = {
        "h-done": {"title": "Historico Concluido", "status": "completed", "latestRunId": "run-done", "updatedAt": TS, "recentRuns": []},
        "h-fail": {"title": "Historico Falho", "status": "failed", "latestRunId": "run-fail", "updatedAt": TS, "recentRuns": []},
        "h-wait": {"title": "Historico Pendente", "status": "running", "latestRunId": "run-wait", "updatedAt": TS, "waitingForInput": True, "recentRuns": []},
        "h-sub": {"title": "Historico Subagente", "status": "completed", "latestRunId": "run-subhist", "updatedAt": TS, "relationshipToParent": "subagent", "recentRuns": []},
    }
    hub.start(port)
    p2 = c.iniciar_bridge(c.args_run(root, f"http://127.0.0.1:{port}", tok, duration_ms=20000, reconcile_ms=150, retry_ms=150), os.path.join(root, "bridge2.out"))
    try:
        esperar(lambda: hub.list_calls >= 3, 8.0)
        time.sleep(0.2)
    finally:
        hub.parar()
        c.parar_bridge(p2)
    s2 = c.snapshot(db)
    f2 = dict(s2["facts"])
    cont.check("F1: reinicio nao repete fatos nem avisos", set(f2.keys()) == set(f1.keys()) and len(s2["outbox"]) == len(s1["outbox"]) == 3, f"fatos={len(f2)}/{len(f1)} outbox={len(s2['outbox'])}")
    cont.check("F1: baseline nao e reescrito e historico segue silencioso", all(f2.get(k) == v for k, v in hist.items()) and not any(r["fato_id"].startswith("thread.run_settled:") for r in s2["outbox"]), "")
    print(f"f1_fatos={len(f2)} f1_outbox={len(s2['outbox'])} f1_reads_p1={3} f1_lists={hub.list_calls}", flush=True)


def subir_hub(port, timeout=4.0):
    fim = time.time() + timeout
    while time.time() < fim:
        try:
            h = fm.Hub()
            h.start(port)
            return h
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("nao subiu hub")


def run_alertas(a, cont):
    port = a.port_base + 1
    root = os.path.join(a.work, "f2")
    c.preparar_raiz(root)
    db = c.init_db(root)
    tok = c.escrever_token(a.secrets, "tok-f2.txt", "tok-f2")
    base = f"http://127.0.0.1:{port}"
    extra = ["--connect-timeout-ms", "300"]
    # fase 1: T3 fora do ar -> alerta unico depois de alert_ms
    p = c.iniciar_bridge(c.args_run(root, base, tok, duration_ms=20000, reconcile_ms=60000, alert_ms=400, tick_ms=20, extra=extra), os.path.join(root, "b1.out"))
    time.sleep(1.6)
    c.parar_bridge(p)
    s = c.snapshot(db)
    f = dict(s["facts"])
    cont.check("F2: T3 inacessivel por mais de alert_ms gera 1 alerta (3 canais, inclusive requests)",
               list(f.keys()) == ["bridge.alert:unreachable:1"] and sorted(r["canal"] for r in s["outbox"]) == ["alpha", "beta", "gamma"], f"fatos={f} outbox={[(r['canal'], r['fato_id']) for r in s['outbox']]}")
    row = out_fato(s, "bridge.alert:unreachable:1")
    ok, why, o = c.verificar_payload(row[0]["payload"], "bridge.alert:unreachable:1", "bridge.alert") if row else (False, "sem linha", None)
    cont.check("F2: payload do alerta (sem titulo, texto pt-BR)", ok and o["thread"]["title"] is None and o["text"] == "A ponte não consegue falar com o T3.", why)
    # fase 2: reinicia a ponte ainda fora do ar -> nao repete o alerta
    p = c.iniciar_bridge(c.args_run(root, base, tok, duration_ms=20000, reconcile_ms=60000, alert_ms=400, tick_ms=20, extra=extra), os.path.join(root, "b2.out"))
    time.sleep(1.4)
    c.parar_bridge(p)
    s = c.snapshot(db)
    f = dict(s["facts"])
    cont.check("F2: reinicio durante o mesmo episodio nao repete o alerta",
               list(f.keys()) == ["bridge.alert:unreachable:1"] and len(s["outbox"]) == 3, f"fatos={list(f.keys())} outbox={len(s['outbox'])}")
    # fase 3: T3 volta -> aviso de volta ao normal (uma vez)
    hub = subir_hub(port)
    p = c.iniciar_bridge(c.args_run(root, base, tok, duration_ms=20000, reconcile_ms=60000, alert_ms=400, tick_ms=20, extra=extra), os.path.join(root, "b3.out"))
    try:
        esperar(lambda: hub.list_calls >= 1 and all(hub.stream_conns.get(n, 0) >= 1 for n in fm.STREAMS), 6.0)
        time.sleep(0.4)
    finally:
        c.parar_bridge(p)
        hub.parar()
    s = c.snapshot(db)
    f = dict(s["facts"])
    cont.check("F2: volta do T3 gera aviso de recuperacao unico",
               "bridge.alert:recovered:unreachable:1" in f and len(out_fato(s, "bridge.alert:recovered:unreachable:1")) == 3 and len(s["outbox"]) == 6, f"fatos={list(f.keys())} outbox={len(s['outbox'])}")
    row = out_fato(s, "bridge.alert:recovered:unreachable:1")
    ok, why, o = c.verificar_payload(row[0]["payload"], "bridge.alert:recovered:unreachable:1", "bridge.alert") if row else (False, "sem linha", None)
    cont.check("F2: payload de recuperacao", ok and o["text"] == "A ponte voltou a falar com o T3.", why)
    cont.check("F2: baseline concluido quando o T3 voltou", f.get("bridge.baseline") == "bridge.baseline", "")
    # fase 4: segundo episodio -> alerta novo (identidade nova)
    p = c.iniciar_bridge(c.args_run(root, base, tok, duration_ms=20000, reconcile_ms=60000, alert_ms=400, tick_ms=20, extra=extra), os.path.join(root, "b4.out"))
    time.sleep(1.6)
    c.parar_bridge(p)
    s = c.snapshot(db)
    f = dict(s["facts"])
    cont.check("F2: segundo episodio gera novo alerta (um por episodio)", f.get("bridge.alert:unreachable:2") == "bridge.alert" and len(out_fato(s, "bridge.alert:unreachable:2")) == 3 and len(s["outbox"]) == 9, f"fatos={list(f.keys())} outbox={len(s['outbox'])}")
    # fase 5: reinicio no segundo episodio nao repete
    p = c.iniciar_bridge(c.args_run(root, base, tok, duration_ms=20000, reconcile_ms=60000, alert_ms=400, tick_ms=20, extra=extra), os.path.join(root, "b5.out"))
    time.sleep(1.2)
    c.parar_bridge(p)
    s = c.snapshot(db)
    cont.check("F2: reinicio no segundo episodio nao repete", len(s["outbox"]) == 9 and "bridge.alert:unreachable:3" not in dict(s["facts"]), f"outbox={len(s['outbox'])}")
    # fase 6: volta de novo -> recuperacao do episodio 2
    hub = subir_hub(port)
    p = c.iniciar_bridge(c.args_run(root, base, tok, duration_ms=20000, reconcile_ms=60000, alert_ms=400, tick_ms=20, extra=extra), os.path.join(root, "b6.out"))
    try:
        esperar(lambda: hub.list_calls >= 1 and all(hub.stream_conns.get(n, 0) >= 1 for n in fm.STREAMS), 6.0)
        time.sleep(0.4)
    finally:
        c.parar_bridge(p)
        hub.parar()
    s = c.snapshot(db)
    f = dict(s["facts"])
    erros = c.checar_exatamente_uma_vez(s)
    cont.check("F2: recuperacao do segundo episodio; exactly-once em todos os fatos",
               f.get("bridge.alert:recovered:unreachable:2") == "bridge.alert" and len(s["outbox"]) == 12 and not erros, f"fatos={list(f.keys())} outbox={len(s['outbox'])} erros={erros[:3]}")
    print(f"f2_fatos={len(f)} f2_outbox={len(s['outbox'])} f2_episodios=2", flush=True)


def latencia_parada(out):
    import re
    ms = re.findall(r"(STOP_REQUEST|STOPPED) ms=(\d+)", out)
    if len(ms) >= 2:
        return int(ms[-1][1]) - int(ms[-2][1])
    return -1


def run_encerramento(a, cont):
    # T3 fora do ar: porta fechada, connect timeout padrao (3 s); o cancelamento deve cortar a espera
    port_down = a.port_base + 3
    root = os.path.join(a.work, "f3down")
    c.preparar_raiz(root)
    c.init_db(root)
    tok = c.escrever_token(a.secrets, "tok-f3.txt", "tok-f3")
    saida = os.path.join(root, "bridge.out")
    p = c.iniciar_bridge(c.args_run(root, f"http://127.0.0.1:{port_down}", tok, duration_ms=1400,
                                    reconcile_ms=60000, retry_ms=300, tick_ms=20), saida)
    p.wait(timeout=25)
    out = c.ler_texto(saida)
    lat_down = latencia_parada(out)
    cont.check("F3: encerra em <1 s com o T3 fora do ar (porta fechada, connect timeout padrao)",
               p.returncode == 0 and "RUN_START" in out and "STOPPED" in out and 0 <= lat_down < 1000, f"rc={p.returncode} lat={lat_down} out={out[:200]!r}")
    # T3 vivo e ocioso (3 streams conectados)
    port_up = a.port_base + 2
    root2 = os.path.join(a.work, "f3up")
    c.preparar_raiz(root2)
    c.init_db(root2)
    tok2 = c.escrever_token(a.secrets, "tok-f3up.txt", "tok-f3up")
    hub = subir_hub(port_up)
    saida2 = os.path.join(root2, "bridge.out")
    p2 = c.iniciar_bridge(c.args_run(root2, f"http://127.0.0.1:{port_up}", tok2, duration_ms=1200, reconcile_ms=60000), saida2)
    try:
        p2.wait(timeout=25)
    finally:
        hub.parar()
        c.parar_bridge(p2)
    out2 = c.ler_texto(saida2)
    lat_up = latencia_parada(out2)
    cont.check("F3: encerra em <1 s com 3 streams conectados e ociosos",
               p2.returncode == 0 and all(hub.stream_conns.get(n, 0) >= 1 for n in fm.STREAMS) and 0 <= lat_up < 1000, f"rc={p2.returncode} lat={lat_up} conns={hub.stream_conns}")
    print(f"f3_parada_t3_fora_ms={lat_down} f3_parada_ocioso_ms={lat_up}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--secrets", required=True)
    ap.add_argument("--port-base", type=int, default=49440)
    a = ap.parse_args()
    cont = c.Contador("F")
    for fn in (run_historico, run_alertas, run_encerramento):
        try:
            fn(a, cont)
        except Exception as e:
            cont.check(f"F: {fn.__name__} sem excecao", False, repr(e)[:300])
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
