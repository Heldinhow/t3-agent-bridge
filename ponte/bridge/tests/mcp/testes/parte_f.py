#!/usr/bin/env python3
"""Parte F: sink falha no 3o evento e volta; encerramento <2 s em cinco estados."""
import argparse
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c
import fake as f


def preparar_token(secrets, nome, valor):
    os.makedirs(secrets, exist_ok=True)
    p = os.path.join(secrets, nome)
    with open(p, "w") as fp:
        fp.write(valor + "\n")
    return p


def pedido_json(req):
    try:
        return json.loads(req["body"].decode())
    except Exception:
        return {}


def latencia_parada(out):
    ms = re.findall(r"(STOP_REQUEST|STOPPED) ms=(\d+)", out)
    if len(ms) >= 2:
        return int(ms[-1][1]) - int(ms[-2][1])
    return -1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prova", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--secrets", required=True)
    ap.add_argument("--port-base", type=int, default=49319)
    a = ap.parse_args()
    cont = c.Contador("F")
    work = os.path.join(a.work, "f")
    os.makedirs(work, exist_ok=True)
    tok = preparar_token(a.secrets, "fake-f.tok", "tok-f")
    base = lambda p: f"http://127.0.0.1:{p}"

    # 1) sink falha no 3o evento e volta
    port_sink = a.port_base
    nome = "thread.run_settled"
    reg = {"reqs": [], "envios": {}, "parar": False}
    def cb_sink(srv, conn, req):
        j = pedido_json(req)
        cur = j.get("params", {}).get("cursor")
        reg["reqs"].append(cur or "null")
        start = 1
        if cur and cur.startswith("c"):
            try:
                start = int(cur[1:]) + 1
            except ValueError:
                start = 1
        cab = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
        corpo = bytearray(cab + f.sse_ativo(cur or "c0", False, 1000))
        for seq in range(start, 6):
            reg["envios"][seq] = reg["envios"].get(seq, 0) + 1
            corpo += f.sse_evento(nome, seq, f"c{seq}")
        f.enviar(conn, bytes(corpo))
        time.sleep(0.6)
    srv = f.ServidorFalso(port_sink, cb_sink)
    try:
        r = c.rodar([a.prova, "stream", "--base", base(port_sink), "--token-file", tok,
                     "--name", nome, "--stop-after-ms", "1200", "--sink-fail-at", "3",
                     "--stop-after-events", "5", "--min-backoff-ms", "50", "--max-backoff-ms", "100",
                     "--heartbeat-ms", "1000"], timeout=8)
    finally:
        srv.parar_servidor()
    out = r.stdout or ""
    evs = re.findall(r"^EVENT .*? id=(\S+)", out, re.M)
    fail = re.findall(r"^SINK_FAIL .*? id=(\S+)", out, re.M)
    delays = [int(x) for x in re.findall(r"delay_ms=(\d+)", out)]
    print(f"f_sink_fail_n={len(fail)} eventos_entregues={len(evs)} reqs={reg['reqs']} envios={reg['envios']} delays={delays}", flush=True)
    cont.check("F: sink falha no 3o evento e recebe de novo depois",
               len(fail) == 1 and fail[0].endswith(":run:3") and len(evs) == 5 and
               evs[0].endswith(":run:1") and evs[-1].endswith(":run:5") and evs.count(fail[0]) == 1,
               f"fail={fail} evs={evs}")
    cont.check("F: cursor nao avanca antes do sink confirmar",
               len(reg["reqs"]) >= 2 and reg["reqs"][1] == "c2" and reg["envios"].get(1, 0) == 1 and reg["envios"].get(2, 0) == 1 and all(reg["envios"].get(k, 0) <= 2 for k in (3, 4, 5)),
               f"reqs={reg['reqs']} envios={reg['envios']}")
    cont.check("F: espera na reconexao entre 1 e 30s (aqui 50..100 ms injetado)", len(delays) >= 1 and all(1 <= d <= 30000 for d in delays), str(delays))

    # 2) encerramento em cinco estados
    port = port_sink + 1
    estados_ok = 0
    total_estados = 5

    # estado 1: conectado ocioso
    def cb_idle(srv, conn, req):
        j = pedido_json(req)
        hb = (j.get("params", {}).get("heartbeatMs") or 1000)
        f.enviar(conn, b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n" + f.sse_ativo("c0", False, hb))
        time.sleep(3.0)
    srv = f.ServidorFalso(port, cb_idle)
    try:
        r = c.rodar([a.prova, "stream", "--base", base(port), "--token-file", tok,
                     "--name", nome, "--heartbeat-ms", "1000", "--stop-after-ms", "500"], timeout=8)
    finally:
        srv.parar_servidor()
    out = r.stdout or ""; lat = latencia_parada(out)
    ok = r.returncode == 0 and "NOTICE kind=connected" in out and 0 <= lat < 2000
    estados_ok += 1 if ok else 0
    print(f"f_estado=ocioso lat_ms={lat} rc={r.returncode} ok={ok}", flush=True)

    # estado 2: esperando reconexao (backoff de 5 s)
    port_fechada = a.port_base + 5
    if c.WIN:
        # No Windows, connect TCP a porta loopback fechada so recusa em ~2,03 s (medido), maior
        # que os 500 ms de parada deste caso. Substituto: servidor local que aceita e fecha a
        # conexao na hora (read_failed), produzindo o mesmo estado de backoff de 5000 ms.
        srv_rst = f.ServidorFalso(port_fechada, lambda srv, conn, req: None)
        try:
            r = c.rodar([a.prova, "stream", "--base", base(port_fechada), "--token-file", tok,
                         "--name", nome, "--stop-after-ms", "500", "--min-backoff-ms", "5000", "--max-backoff-ms", "5000"], timeout=8)
        finally:
            srv_rst.parar_servidor()
    else:
        c.esperar_porta_livre(port_fechada, 1.0)
        r = c.rodar([a.prova, "stream", "--base", base(port_fechada), "--token-file", tok,
                     "--name", nome, "--stop-after-ms", "500", "--min-backoff-ms", "5000", "--max-backoff-ms", "5000"], timeout=8)
    out = r.stdout or ""; lat = latencia_parada(out)
    ok = r.returncode == 0 and "kind=reconnecting" in out and "delay_ms=5000" in out and 0 <= lat < 2000
    estados_ok += 1 if ok else 0
    print(f"f_estado=backoff lat_ms={lat} rc={r.returncode} ok={ok}", flush=True)

    # estado 3: leitura SSE lenta no meio de um evento
    port += 1
    def cb_slow(srv, conn, req):
        j = pedido_json(req)
        hb = (j.get("params", {}).get("heartbeatMs") or 1000)
        cab = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
        if not f.enviar(conn, cab + f.sse_ativo("c0", False, hb)):
            return
        corpo = b"data: " + b"{" * 80 + b'"lento":"' + b"a" * 500 + b'"}\n\n'
        for b in corpo:
            if not f.enviar(conn, bytes([b])):
                return
            time.sleep(0.02)
    srv = f.ServidorFalso(port, cb_slow)
    try:
        r = c.rodar([a.prova, "stream", "--base", base(port), "--token-file", tok,
                     "--name", nome, "--heartbeat-ms", "1000", "--stop-after-ms", "500"], timeout=8)
    finally:
        srv.parar_servidor()
    out = r.stdout or ""; lat = latencia_parada(out)
    ok = r.returncode == 0 and "NOTICE kind=connected" in out and 0 <= lat < 2000
    estados_ok += 1 if ok else 0
    print(f"f_estado=leitura_lenta lat_ms={lat} rc={r.returncode} ok={ok}", flush=True)

    # estado 4: esperando troca de token (401)
    port += 1
    def cb_401(srv, conn, req):
        f.enviar(conn, f.montar_resposta(401, json.dumps({"error": "invalid_mcp_credential"})))
    srv = f.ServidorFalso(port, cb_401)
    try:
        r = c.rodar([a.prova, "stream", "--base", base(port), "--token-file", tok,
                     "--name", nome, "--stop-after-ms", "500"], timeout=8)
    finally:
        srv.parar_servidor()
    out = r.stdout or ""; lat = latencia_parada(out)
    ok = r.returncode == 0 and "kind=token_refused" in out and 0 <= lat < 2000
    estados_ok += 1 if ok else 0
    print(f"f_estado=token_recusado lat_ms={lat} rc={r.returncode} ok={ok}", flush=True)

    # estado 5: leitura de cabecalhos (servidor aceita e nao responde)
    port += 1
    recebeu = {"n": 0}
    def cb_head_mute(srv, conn, req):
        recebeu["n"] += 1
        time.sleep(3.0)
    srv = f.ServidorFalso(port, cb_head_mute)
    try:
        r = c.rodar([a.prova, "stream", "--base", base(port), "--token-file", tok,
                     "--name", nome, "--headers-timeout-ms", "5000", "--stop-after-ms", "500"], timeout=8)
    finally:
        srv.parar_servidor()
    out = r.stdout or ""; lat = latencia_parada(out)
    ok = r.returncode == 0 and recebeu["n"] >= 1 and 0 <= lat < 2000
    estados_ok += 1 if ok else 0
    print(f"f_estado=cabecalhos_mudos lat_ms={lat} rc={r.returncode} recebeu={recebeu['n']} ok={ok}", flush=True)
    # estado 6: parada durante a conexao a uma porta fechada (T3 fora do ar). No Windows a
    # recusa leva ~2 s; a parada nao pode esperar por ela.
    piores = []
    for parada in ("300", "900", "1500"):
        c.esperar_porta_livre(port_fechada, 1.0)
        r = c.rodar([a.prova, "stream", "--base", base(port_fechada), "--token-file", tok,
                     "--name", nome, "--stop-after-ms", parada, "--min-backoff-ms", "1000", "--max-backoff-ms", "1000"], timeout=8)
        piores.append(latencia_parada(r.stdout or "") if r.returncode == 0 else -1)
    print(f"f_estado=porta_fechada lat_ms={piores}", flush=True)
    cont.check("F: T3 fora do ar: encerra em menos de 1 s", all(0 <= x < 1000 for x in piores), str(piores))
    cont.check("F: encerramento <2s nos cinco estados", estados_ok == total_estados, f"{estados_ok}/{total_estados}")
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
