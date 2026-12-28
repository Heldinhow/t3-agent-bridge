#!/usr/bin/env python3
"""Parte H: falhas que deixariam o stream surdo ou em laço (achadas na revisão)."""
import argparse
import collections
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c
import fake as f

N = "thread.run_settled"
CAB = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n"


def params(req):
    return json.loads(req["body"])["params"]


def posicao(req):
    return int((params(req).get("cursor") or "c0")[1:])


def pedaco(b):
    return b"%x\r\n" % len(b) + b + b"\r\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prova", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--secrets", required=True)
    ap.add_argument("--port-base", type=int, default=49330)
    a = ap.parse_args()
    cont = c.Contador("H")
    os.makedirs(a.secrets, exist_ok=True)
    tok = os.path.join(a.secrets, "fake-h.tok")
    with os.fdopen(os.open(tok, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fp:
        fp.write("tok-const-h\n")

    def caso(deslocamento, resposta, ms, extra=(), no_meio=None):
        n = [0]

        def cb(srv, conn, req):
            n[0] += 1
            resposta(conn, req, n[0])
        srv = f.ServidorFalso(a.port_base + deslocamento, cb)
        try:
            p = subprocess.Popen([a.prova, "stream", "--base", f"http://127.0.0.1:{a.port_base + deslocamento}",
                                  "--token-file", tok, "--name", N, "--stop-after-ms", str(ms), *extra],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            if no_meio:
                no_meio(p)
            out = p.communicate(timeout=ms / 1000 + 10)[0]
        finally:
            srv.parar_servidor()
        avisos = collections.Counter(re.findall(r"NOTICE kind=(\w+)", out))
        return n[0], re.findall(r"^EVENT .*?cursor=(\S+)", out, re.M), avisos, out, p.returncode

    def intervalo_curto():
        def r(conn, req, n):
            conn.sendall(CAB + b"\r\n" + f.sse_ativo("c0", False, 500))
            for _ in range(6):
                time.sleep(0.5)
                conn.sendall(f.sse_heartbeat("c0"))
        n, _, av, out, rc = caso(0, r, 2500)
        cont.check("H: intervalo de 500 ms nao vira laco de conexoes", rc == 0 and n == 1 and av["connected"] == 1, f"n={n} {dict(av)}")

    def evento_ruim():
        def r(conn, req, n):
            ini = posicao(req)
            b = f.sse_ativo(f"c{ini}", False, params(req)["heartbeatMs"])
            for i in range(ini + 1, 7):
                e = f.sse_evento(N, i, f"c{i}")
                if i == 3:
                    e = e.replace(b'"runId": "run-3"', b'"runId": null')
                if i == 5:
                    e = e.replace(b'"run-5"', b'"' + b"x" * 70_000 + b'"')
                b += e
            conn.sendall(CAB + b"\r\n" + b)
            time.sleep(3)
        n, ev, av, out, rc = caso(1, r, 2000, ["--cursor", "c0"])
        cont.check("H: evento ilegivel ou grande demais e pulado com aviso",
                   rc == 0 and n == 1 and ev == ["c1", "c2", "c4", "c6"] and av["event_rejected"] == 2
                   and "detail=event_too_large cursor=c5" in out, f"n={n} ev={ev} {dict(av)}")

    def falha_repetida():
        def r(conn, req, n):
            conn.sendall(CAB + b"\r\n" + f.sse_ativo("c0", False, params(req)["heartbeatMs"]) + b"data: nao-json\n\n")
            time.sleep(0.2)
        n, _, av, out, rc = caso(2, r, 5000, ["--min-backoff-ms", "200", "--max-backoff-ms", "30000"])
        cont.check("H: falha repetida apos conectar aumenta a espera", rc == 0 and 3 <= n <= 6, f"n={n} {dict(av)}")

    def recusa_passageira():
        def r(conn, req, n):
            if n <= 2:
                conn.sendall(f.montar_resposta(401, "{}"))
                return
            conn.sendall(CAB + b"\r\n" + f.sse_ativo("c0", False, params(req)["heartbeatMs"]) + f.sse_evento(N, 1, "c1"))
            time.sleep(4)
        n, ev, av, out, rc = caso(3, r, 4000, ["--refused-retry-ms", "1000"])
        cont.check("H: 401 passageiro se recupera com o mesmo token e um so aviso",
                   rc == 0 and n == 3 and ev == ["c1"] and av["token_refused"] == 1, f"n={n} ev={ev} {dict(av)}")

    def conexao_longa(desl, em_pedacos):
        def r(conn, req, n):
            w = pedaco if em_pedacos else (lambda b: b)
            conn.sendall(CAB + (b"Transfer-Encoding: chunked\r\n" if em_pedacos else b"") + b"\r\n"
                         + w(f.sse_ativo("c0", False, params(req)["heartbeatMs"])))
            for _ in range(60):
                conn.sendall(w(f.sse_heartbeat("c0")))
                time.sleep(0.05)
        n, _, av, out, rc = caso(desl, r, 2500, ["--max-stream-bytes", "4000"])
        cont.check(f"H: conexao longa nao cai por total acumulado (chunked={em_pedacos})",
                   rc == 0 and n == 1 and av["protocol_incompatible"] == 0, f"n={n} {dict(av)}")

    def congelado():
        def r(conn, req, n):
            ini = posicao(req)
            conn.sendall(CAB + b"\r\n" + f.sse_ativo(f"c{ini}", False, params(req)["heartbeatMs"]))
            for i in range(ini + 1, 21):
                conn.sendall(f.sse_evento(N, i, f"c{i}"))
                time.sleep(0.1)
            time.sleep(3)

        def pausa(p):
            time.sleep(0.8)
            if c.WIN:
                c.suspender_processo(p)   # NtSuspendProcess (equivale a SIGSTOP)
                time.sleep(3)
                c.continuar_processo(p)   # NtResumeProcess (equivale a SIGCONT)
            else:
                p.send_signal(signal.SIGSTOP)
                time.sleep(3)
                p.send_signal(signal.SIGCONT)
        n, ev, av, out, rc = caso(6, r, 7500, ["--heartbeat-ms", "1000", "--cursor", "c0"], pausa)
        cont.check("H: processo congelado 3 s volta sem perder nem repetir",
                   rc == 0 and ev == [f"c{i}" for i in range(1, 21)], f"n={n} ev={ev} {dict(av)}")

    def rajada():
        def r(conn, req, n):
            ini = posicao(req)
            conn.sendall(CAB + b"Transfer-Encoding: chunked\r\n\r\n" + pedaco(
                f.sse_ativo(f"c{ini}", False, params(req)["heartbeatMs"])
                + b"".join(f.sse_evento(N, i, f"c{i}") for i in range(ini + 1, 1001))))
            time.sleep(3)
        n, ev, av, out, rc = caso(7, r, 2500, ["--cursor", "c0"])
        cont.check("H: 1000 eventos de uma vez, em ordem", rc == 0 and ev == [f"c{i}" for i in range(1, 1001)], f"n={n} total={len(ev)}")

    provas = [intervalo_curto, evento_ruim, falha_repetida, recusa_passageira,
              lambda: conexao_longa(4, True), lambda: conexao_longa(5, False), congelado, rajada]
    ts = [threading.Thread(target=p) for p in provas]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    cont.check("H: todos os casos terminaram", cont.ok + cont.falhou == len(provas), f"{cont.ok + cont.falhou}/{len(provas)}")
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
