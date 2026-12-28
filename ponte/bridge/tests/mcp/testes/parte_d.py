#!/usr/bin/env python3
"""Parte D: servidor falso mudo, lento, 401/403/503, redirecionamento, versao, corpo gigante e isolamento."""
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
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fp:
        fp.write(valor + "\n")
    return p


def rodar_stream(a, args, timeout=12):
    return c.rodar([a.prova, "stream", "--base", f"http://127.0.0.1:{args.get('port')}", "--token-file", args["tok"]] + args["extra"], timeout=timeout)


def pedido_json(req):
    try:
        return json.loads(req["body"].decode())
    except Exception:
        return {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prova", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--secrets", required=True)
    ap.add_argument("--port-base", type=int, default=49307)
    a = ap.parse_args()
    cont = c.Contador("D")
    work = os.path.join(a.work, "d")
    os.makedirs(work, exist_ok=True)
    tok_const = preparar_token(a.secrets, "fake-d-const.tok", "tok-const-d")
    base = lambda p: f"http://127.0.0.1:{p}"

    # 1) loopback
    ok_valid = True
    for b in ["http://10.0.0.1:49307", "http://example.com:49307", "http://127.0.0.1@evil.com:80",
              "http://localhost:49307", "https://127.0.0.1:49307"]:
        r = c.rodar([a.prova, "validate-base", "--base", b], timeout=5)
        ok_valid = ok_valid and "BASE valid=0" in r.stdout
    for b in ["http://127.0.0.1:49307", "http://[::1]:49307"]:
        r = c.rodar([a.prova, "validate-base", "--base", b], timeout=5)
        ok_valid = ok_valid and "BASE valid=1" in r.stdout
    cont.check("D: so aceita loopback literal", ok_valid)

    # 2) mudo (conexao aberta sem heartbeat)
    port = a.port_base
    hs = {"vezes": [], "parar": False}
    def cb_mudo(srv, conn, req):
        j = pedido_json(req)
        hb = (j.get("params", {}).get("heartbeatMs") or 1000)
        hs["vezes"].append(time.time())
        cab = f"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n".encode()
        f.enviar(conn, cab + f.sse_ativo("c0", False, hb))
        time.sleep(4.5)
    srv = f.ServidorFalso(port, cb_mudo)
    try:
        r = c.rodar([a.prova, "stream", "--base", base(port), "--token-file", tok_const,
                     "--name", "thread.run_settled", "--heartbeat-ms", "1000",
                     "--stop-after-ms", "4300", "--min-backoff-ms", "1000", "--max-backoff-ms", "1000"], timeout=12)
    finally:
        srv.parar_servidor()
    out = r.stdout or ""
    ms = re.findall(r"(STOP_REQUEST|STOPPED) ms=(\d+)", out)
    lat = int(ms[-1][1]) - int(ms[-2][1]) if len(ms) >= 2 else -1
    delta = (hs["vezes"][1] - hs["vezes"][0]) if len(hs["vezes"]) >= 2 else 0
    print(f"d_mudo_conexoes={len(hs['vezes'])} delta_s={delta:.2f} stop_latency_ms={lat}", flush=True)
    cont.check("D: mudo derruba em 2 intervalos e reconecta", len(hs["vezes"]) >= 2 and delta >= 2.8 and "NOTICE kind=connected" in out and "kind=reconnecting" in out and "delay_ms=1000" in out, out[-300:])
    cont.check("D: encerra <2s no mudo", lat >= 0 and lat < 2000 and r.returncode == 0, f"lat={lat}")

    # 3) lento byte a byte
    port += 1
    def cb_lento(srv, conn, req):
        j = pedido_json(req)
        nome = j.get("params", {}).get("name", "thread.run_settled")
        cab = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
        ativo = f.sse_ativo("c0", False, 1000)
        cuerpo = cab + ativo + f.sse_evento(nome, 1, "c1")
        for b in cuerpo:
            if not f.enviar(conn, bytes([b])):
                return
            time.sleep(0.0015)
        time.sleep(1.0)
    srv = f.ServidorFalso(port, cb_lento)
    try:
        # Windows: o timer de 1,5 ms por byte pode esticar sob carga; mais folga no corte
        # sem mudar o estimulo (byte a byte). POSIX mantem 3200 ms.
        parada_ms = "8000" if c.WIN else "3200"
        r = c.rodar([a.prova, "stream", "--base", base(port), "--token-file", tok_const,
                     "--name", "thread.run_settled", "--heartbeat-ms", "1000",
                     "--stop-after-ms", parada_ms, "--min-backoff-ms", "1000", "--max-backoff-ms", "1000"], timeout=16)
    finally:
        srv.parar_servidor()
    out = r.stdout or ""
    cont.check("D: SSE lento byte a byte entrega sem erro", "EVENT " in out and "cursor=c1" in out and "protocol_incompatible" not in out and r.returncode == 0, out[-300:])

    # 4) 401 e troca de token
    port += 1
    tok_path = preparar_token(a.secrets, "fake-d-auth.tok", "tok-a")
    auth = {"a": 0, "b": 0}
    def cb_auth(srv, conn, req):
        h = req["headers"].get("authorization", "")
        if h == "Bearer tok-b":
            auth["b"] += 1
            j = pedido_json(req)
            nome = j.get("params", {}).get("name", "thread.run_settled")
            cab = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
            f.enviar(conn, cab + f.sse_ativo("c0", False, 1000) + f.sse_evento(nome, 1, "c1"))
            time.sleep(2.0)
        else:
            auth["a"] += 1
            f.enviar(conn, f.montar_resposta(401, json.dumps({"error": "invalid_mcp_credential"})))
    srv = f.ServidorFalso(port, cb_auth)
    try:
        p = subprocess.Popen([a.prova, "stream", "--base", base(port), "--token-file", tok_path,
                              "--name", "thread.run_settled", "--heartbeat-ms", "1000",
                              "--stop-after-ms", "3500", "--min-backoff-ms", "100", "--max-backoff-ms", "200"],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(1.3)
        pedidos_antes = auth["a"]
        c_token_b = False
        with open(tok_path, "w") as fp:
            fp.write("tok-b\n")
        out, _ = p.communicate(timeout=12)
    finally:
        srv.parar_servidor()
    cont.check("D: 401 nao martela e espera token", pedidos_antes == 1 and "NOTICE kind=token_refused" in out, f"antes={pedidos_antes} {out[:200]}")
    cont.check("D: troca de token reconecta e recebe", "NOTICE kind=connected" in out and "EVENT " in out and "cursor=c1" in out and auth["b"] >= 1, out[-300:])
    cont.check("D: token nao aparece na saida", "tok-a" not in out and "tok-b" not in out, "")

    # 5) 403
    port += 1
    cont403 = {"n": 0}
    def cb_403(srv, conn, req):
        cont403["n"] += 1
        f.enviar(conn, f.montar_resposta(403, json.dumps({"error": "forbidden"})))
    srv = f.ServidorFalso(port, cb_403)
    try:
        r = c.rodar([a.prova, "stream", "--base", base(port), "--token-file", tok_const,
                     "--name", "thread.run_settled", "--stop-after-ms", "1200"], timeout=8)
    finally:
        srv.parar_servidor()
    out = r.stdout or ""
    ms = re.findall(r"(STOP_REQUEST|STOPPED) ms=(\d+)", out)
    lat = int(ms[-1][1]) - int(ms[-2][1]) if len(ms) >= 2 else -1
    cont.check("D: 403 avisa escopo insuficiente sem martelar", cont403["n"] == 1 and "NOTICE kind=insufficient_scope" in out and lat >= 0 and lat < 2000, f"n={cont403['n']} lat={lat}")

    # 6) 503 e recuperacao
    port += 1
    cont503 = {"n": 0}
    def cb_503(srv, conn, req):
        cont503["n"] += 1
        if cont503["n"] <= 2:
            f.enviar(conn, f.montar_resposta(503, json.dumps({"error": "starting"})))
            return
        j = pedido_json(req)
        nome = j.get("params", {}).get("name", "thread.run_settled")
        cab = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
        f.enviar(conn, cab + f.sse_ativo("c0", False, 1000) + f.sse_evento(nome, 1, "c1"))
        time.sleep(1.5)
    srv = f.ServidorFalso(port, cb_503)
    try:
        r = c.rodar([a.prova, "stream", "--base", base(port), "--token-file", tok_const,
                     "--name", "thread.run_settled", "--heartbeat-ms", "1000",
                     "--stop-after-ms", "4600", "--min-backoff-ms", "1000", "--max-backoff-ms", "2000"], timeout=12)
    finally:
        srv.parar_servidor()
    out = r.stdout or ""
    delays = [int(x) for x in re.findall(r"kind=reconnecting .*?delay_ms=(\d+)", out)]
    cont.check("D: 503 avisa servidor iniciando e recupera", cont503["n"] >= 3 and out.count("NOTICE kind=server_starting") >= 2 and "NOTICE kind=connected" in out and "EVENT " in out, out[-400:])
    cont.check("D: espera de reconexao entre 1 e 30 s", len(delays) >= 2 and all(1000 <= d <= 30000 for d in delays), str(delays))

    # 7) redirecionamento nao seguido
    port += 1
    port_b = port + 1
    cont_b = {"n": 0}
    def cb_b(srv, conn, req):
        cont_b["n"] += 1
        f.enviar(conn, f.montar_resposta(200, b"{}"))
    srv_b = f.ServidorFalso(port_b, cb_b)
    def cb_redir(srv, conn, req):
        f.enviar(conn, f.montar_resposta(302, b"", headers={"Location": f"http://127.0.0.1:{port_b}/x"}))
    srv = f.ServidorFalso(port, cb_redir)
    try:
        r = c.rodar([a.prova, "stream", "--base", base(port), "--token-file", tok_const,
                     "--name", "thread.run_settled", "--stop-after-ms", "900",
                     "--min-backoff-ms", "20", "--max-backoff-ms", "50"], timeout=8)
    finally:
        srv.parar_servidor(); srv_b.parar_servidor()
    out = r.stdout or ""
    cont.check("D: redirecionamento recusado e nao seguido", "kind=protocol_incompatible" in out and "detail=redirect_refused" in out and cont_b["n"] == 0, f"b={cont_b['n']} {out[:250]}")

    # 8) versao/protocolo incompativel (stream 400 e consulta com erro JSON-RPC -32022)
    port += 1
    def cb_ver(srv, conn, req):
        method = req["headers"].get("mcp-method", "")
        if method == "events/stream":
            f.enviar(conn, f.montar_resposta(400, json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"code": -32022, "message": "unsupported"}})))
        else:
            f.enviar(conn, f.montar_resposta(200, json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"code": -32022, "message": "unsupported"}})))
    srv = f.ServidorFalso(port, cb_ver)
    try:
        r1 = c.rodar([a.prova, "stream", "--base", base(port), "--token-file", tok_const,
                      "--name", "thread.run_settled", "--stop-after-ms", "700",
                      "--min-backoff-ms", "20", "--max-backoff-ms", "50"], timeout=8)
        r2 = c.rodar([a.prova, "list", "--base", base(port), "--token-file", tok_const], timeout=8)
    finally:
        srv.parar_servidor()
    cont.check("D: stream com versao errada avisa protocolo", "kind=protocol_incompatible" in (r1.stdout or ""), (r1.stdout or "")[:200])
    cont.check("D: consulta com erro -32022 e erro tipado", r2.returncode == 1 and "ERROR kind=protocol_incompatible" in (r2.stdout or ""), c.texto(r2)[:200])

    # 9) corpo gigante (consulta e stream), linha SSE > limite e evento > limite
    port += 1
    grande = f.montar_resposta(200, b'{"jsonrpc":"2.0","id":1,"result":{"pad":"' + b"x" * 200_000 + b'"}}')
    def cb_gigante(srv, conn, req):
        metodo = req["headers"].get("mcp-method", "")
        if metodo == "events/stream":
            j = pedido_json(req)
            nome = j.get("params", {}).get("name", "thread.run_settled")
            corpo = bytearray(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
            corpo += f.sse_ativo("c0", False, 1000)
            corpo += b"data: " + b"{" + b"x" * 1500 + b"}\n\n"
            f.enviar(conn, bytes(corpo))
        else:
            f.enviar(conn, grande)
    srv = f.ServidorFalso(port, cb_gigante)
    try:
        rq = c.rodar([a.prova, "list", "--base", base(port), "--token-file", tok_const,
                      "--max-response-bytes", "10000"], timeout=8)
        rs1 = c.rodar([a.prova, "stream", "--base", base(port), "--token-file", tok_const,
                       "--name", "thread.run_settled", "--max-event-bytes", "500",
                       "--stop-after-ms", "700", "--min-backoff-ms", "20", "--max-backoff-ms", "50"], timeout=8)
    finally:
        srv.parar_servidor()
    port += 1
    def cb_linha(srv, conn, req):
        corpo = bytearray(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
        corpo += f.sse_ativo("c0", False, 1000)
        corpo += (b": " + b"a" * 1_100_000 + b"\n")
        f.enviar(conn, bytes(corpo))
    srv = f.ServidorFalso(port, cb_linha)
    try:
        rs2 = c.rodar([a.prova, "stream", "--base", base(port), "--token-file", tok_const,
                       "--name", "thread.run_settled", "--stop-after-ms", "700",
                       "--min-backoff-ms", "20", "--max-backoff-ms", "50"], timeout=8)
    finally:
        srv.parar_servidor()
    cont.check("D: resposta gigante recusada sem trap", rq.returncode == 1 and "ERROR kind=response_too_large" in (rq.stdout or "") and "blood trap" not in c.texto(rq), c.texto(rq)[:160])
    cont.check("D: evento gigante recusado sem trap", "kind=protocol_incompatible" in (rs1.stdout or "") and "event_too_large" in (rs1.stdout or "") and "blood trap" not in c.texto(rs1), (rs1.stdout or "")[:200])
    cont.check("D: linha SSE > 1 MiB recusada sem trap", "kind=protocol_incompatible" in (rs2.stdout or "") and "bad_sse" in (rs2.stdout or "") and "blood trap" not in c.texto(rs2), (rs2.stdout or "")[:200])

    # 10) um stream com problema nao para os outros (falso por nome)
    port += 1
    cont_iso = {}
    def cb_iso(srv, conn, req):
        j = pedido_json(req)
        nome = j.get("params", {}).get("name", "")
        cont_iso[nome] = cont_iso.get(nome, 0) + 1
        cab = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
        if nome == "thread.needs_input":
            f.enviar(conn, cab + f.sse_ativo("c0", False, 1000) + b"data: {bad-json\n\n")
            return
        corpo = cab + f.sse_ativo("c0", False, 1000) + f.sse_evento(nome, 1, "c1")
        f.enviar(conn, corpo)
        for _ in range(15):
            time.sleep(0.2)
            if not f.enviar(conn, f.sse_heartbeat("c1")):
                return
    srv = f.ServidorFalso(port, cb_iso)
    try:
        r = c.rodar([a.prova, "multi", "--base", base(port), "--token-file", tok_const,
                     "--stream", "thread.run_settled", "--stream", "thread.needs_input",
                     "--stream", "thread.input_resolved", "--duration-ms", "2200",
                     "--heartbeat-ms", "1000", "--min-backoff-ms", "100", "--max-backoff-ms", "200"], timeout=10)
    finally:
        srv.parar_servidor()
    out = r.stdout or ""
    cont.check("D: stream ruim nao impede os outros no mesmo processo",
               r.returncode == 0 and out.count("EVENT ") >= 2 and "name=thread.run_settled" in out and "name=thread.input_resolved" in out and "name=thread.needs_input" in out and "kind=protocol_incompatible" in out and "name=thread.needs_input" in out,
               out[:400])
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
