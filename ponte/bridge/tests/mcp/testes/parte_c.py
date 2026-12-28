#!/usr/bin/env python3
"""Parte C: quedas em cada fronteira de evento e em 200 bytes aleatorios (semente registrada)."""
import argparse
import json
import os
import random
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c
import fake as f


def montar_resposta(nome, cursor_req, total_eventos):
    start = 1
    if "." in cursor_req:
        try:
            start = int(cursor_req.rsplit(".", 1)[1]) + 1
        except ValueError:
            start = 1
    cab = (f"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n").encode()
    ativo = f.sse_ativo(cursor_req, False, 1000)
    corpo = bytearray(cab)
    quadros = []
    ini = len(corpo)
    corpo += ativo
    quadros.append((0, "active", ini, len(corpo)))
    base = cursor_req.rsplit(".", 1)[0] if "." in cursor_req else cursor_req
    for seq in range(start, total_eventos + 1):
        ev = f.sse_evento(nome, seq, f"{base}.{seq}")
        ini = len(corpo)
        corpo += ev
        quadros.append((seq, "event", ini, len(corpo)))
    return bytes(corpo), quadros, len(cab)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prova", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--port", type=int, default=49302)
    ap.add_argument("--secrets", required=True)
    ap.add_argument("--seed", type=int, default=20261227)
    ap.add_argument("--random-cases", type=int, default=200)
    a = ap.parse_args()
    cont = c.Contador("C")
    work = os.path.join(a.work, "c")
    os.makedirs(work, exist_ok=True)
    tok_path = os.path.join(a.secrets, "fake-c.tok")
    os.makedirs(a.secrets, exist_ok=True)
    fd = os.open(tok_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fp:
        fp.write("token-falso-c\n")
    nome = "thread.run_settled"
    total_eventos = 5
    # monta resposta padrao para calcular cortes de fronteira
    base_bytes, quadros, _hl = montar_resposta(nome, "case0", total_eventos)
    rnd = random.Random(a.seed)
    cortes = []
    for idx in range(3 + total_eventos):
        cortes.append(("boundary", idx))
    for _ in range(a.random_cases):
        cortes.append(("random", rnd.randrange(0, len(base_bytes))))
    total_cases = len(cortes)
    estado = {"casos": {}, "nome": nome, "total": total_eventos}

    def callback(srv, conn, req):
        try:
            body = json.loads(req["body"].decode())
            pr = body.get("params", {})
            cur = pr.get("cursor") or ""
            nome_req = pr.get("name", nome)
        except Exception:
            return
        m = re.match(r"^case(\d+)(?:\.(\d+))?$", cur)
        if not m:
            return
        ci = int(m.group(1))
        if ci >= total_cases:
            return
        rec = estado["casos"].setdefault(ci, {"requests": [], "cuts": [], "attempts": 0})
        rec["requests"].append(cur)
        full0, q0, header_len = montar_resposta(nome_req, f"case{ci}", total_eventos)
        evs = [(seq, ini, fim) for (seq, kind, ini, fim) in q0 if kind == "event"]
        if rec["attempts"] == 0:
            rec["attempts"] = 1
            tipo, val = cortes[ci]
            if tipo == "boundary":
                if val == 0:
                    corte = 0
                elif val == 1:
                    corte = header_len
                elif val == 2:
                    corte = q0[0][3]
                else:
                    k = val - 2
                    corte = evs[k - 1][2] if k <= len(evs) else len(full0)
            else:
                corte = val % len(full0)
            rec["cuts"].append({"cut": corte, "len": len(full0), "evs": evs, "header_len": header_len, "active_end": q0[0][3]})
            f.enviar(conn, full0[:corte])
            return
        start = 1 if m.group(2) is None else int(m.group(2)) + 1
        cab = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
        ativo = f.sse_ativo(cur, False, 1000)
        corpo = bytearray(cab + ativo)
        for seq in range(start, total_eventos + 1):
            corpo += f.sse_evento(nome_req, seq, f"case{ci}.{seq}")
        f.enviar(conn, bytes(corpo))

    srv = f.ServidorFalso(a.port, callback)
    sal = os.path.join(work, "batch.out")
    try:
        with open(sal, "w") as outf:
            r = subprocess.run([
                a.prova, "batch", "--base", f"http://127.0.0.1:{a.port}", "--token-file", tok_path,
                "--name", nome, "--cases", str(total_cases), "--stop-after-events", str(total_eventos),
                "--heartbeat-ms", "1000", "--min-backoff-ms", "1", "--max-backoff-ms", "3",
                "--connect-timeout-ms", "1000", "--headers-timeout-ms", "1000",
            ], stdout=outf, stderr=subprocess.STDOUT, timeout=90)
        time.sleep(0.2)
    finally:
        srv.parar_servidor()
    out = c.ler_arquivo(sal)
    print(f"c_seed={a.seed} c_casos={total_cases} fronteiras={3+total_eventos} aleatorios={a.random_cases} rc={r.returncode}", flush=True)
    cont.check("C: batch terminou sem trap", r.returncode == 0 and "CASE_END" in out, out[-300:])
    # divide por caso
    entradas = {}
    atual = None
    for line in out.splitlines():
        m = re.match(r"^CASE i=(\d+)$", line)
        if m:
            atual = int(m.group(1))
            entradas[atual] = {"events": [], "end": ""}
            continue
        if atual is None:
            continue
        if line.startswith("EVENT "):
            kv = dict(p.split("=", 1) for p in line[6:].split(" ") if "=" in p)
            entradas[atual]["events"].append(kv)
        elif line.startswith("CASE_END "):
            entradas[atual]["end"] = line
    perdidos = []
    duplicados = []
    cursor_errado = []
    sem_retry = []
    for ci in range(total_cases):
        e = entradas.get(ci)
        if e is None:
            perdidos.append((ci, "sem entrada"))
            continue
        ids = [ev.get("id", "") for ev in e["events"]]
        esperado = [f"thread.run_settled:run:{s}" for s in range(1, total_eventos + 1)]
        if ids != esperado:
            if len(ids) < len(esperado):
                perdidos.append((ci, ids))
            if len(ids) != len(set(ids)):
                duplicados.append((ci, ids))
            if ids != esperado and len(ids) == len(esperado):
                perdidos.append((ci, ids))
        rec = estado["casos"].get(ci)
        if rec is None:
            perdidos.append((ci, "servidor sem registro"))
            continue
        reqs = rec["requests"]
        corte_info = rec["cuts"][0]
        corte = corte_info["cut"]
        evs = corte_info["evs"]
        completos = 0
        for seq, ini, fim in evs:
            if fim <= corte:
                completos = seq
        esperado_cursor = f"case{ci}" if completos == 0 else f"case{ci}.{completos}"
        if corte >= corte_info["len"]:
            if len(reqs) != 1:
                sem_retry.append((ci, reqs))
        else:
            if len(reqs) >= 2:
                if reqs[1] != esperado_cursor:
                    cursor_errado.append((ci, reqs, esperado_cursor, corte))
            else:
                # se ainda assim recebeu tudo sem retry? impossivel se corte < len
                cursor_errado.append((ci, reqs, esperado_cursor, corte))
    print(f"c_eventos_ok={sum(1 for ci in range(total_cases) if len(entradas.get(ci,{}).get('events',[]))==total_eventos)} c_perdidos={len(perdidos)} c_duplicados={len(duplicados)} c_cursor_errado={len(cursor_errado)}", flush=True)
    cont.check("C: nenhum evento perdido em 208 casos", len(perdidos) == 0, str(perdidos[:3]))
    cont.check("C: nenhuma repeticao confirmada (sink sem duplicatas)", len(duplicados) == 0, str(duplicados[:3]))
    cont.check("C: reconexao sempre do cursor confirmado (so o nao confirmado repete)", len(cursor_errado) == 0 and len(sem_retry) == 0, f"err={cursor_errado[:3]} sem={sem_retry[:2]}")
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
