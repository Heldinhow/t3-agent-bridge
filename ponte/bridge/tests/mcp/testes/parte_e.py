#!/usr/bin/env python3
"""Parte E: 2000 entradas malformadas com semente, zero traps, processos vivos; respostas HTTP hostis."""
import argparse
import base64
import json
import os
import random
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c
import fake as f


def gerar_casos(seed, total):
    rnd = random.Random(seed)
    base_ev = {
        "jsonrpc": "2.0", "method": "notifications/events/event",
        "params": {
            "eventId": "evt_1", "name": "thread.run_settled", "timestamp": "2026-12-27T00:00:00.000Z",
            "cursor": "c1",
            "data": {
                "id": "thread.run_settled:run:1", "type": "thread.run_settled",
                "occurredAt": "2026-12-27T00:00:00.000Z", "projectId": None, "threadId": "t1",
                "parentThreadId": None, "isSubagentChild": False, "runId": "run-1", "outcome": "completed",
            },
            "_meta": {"io.modelcontextprotocol/subscriptionId": 7},
        },
    }
    base_txt = json.dumps(base_ev)
    casos = []
    for i in range(total):
        cat = i % 12
        if cat == 0:
            # JSON truncado em posicao aleatoria
            cut = rnd.randrange(1, len(base_txt))
            body = base_txt[:cut]
            casos.append(b"data: " + body.encode() + b"\n\n")
        elif cat == 1:
            # UTF-8 invalido no data
            pos = rnd.randrange(0, len(base_txt))
            b = base_txt.encode()
            bad = bytes([rnd.choice([0x80, 0xc0, 0xff, 0xfe, 0xf5])])
            casos.append(b"data: " + b[:pos] + bad + b[pos:] + b"\n\n")
        elif cat == 2:
            # numero fora de faixa
            num = rnd.choice(["18446744073709551616", "-999999999999999999999999", "1e400", "18446744073709551615"])
            txt = base_txt.replace('"run-1"', num)
            casos.append(b"data: " + txt.encode() + b"\n\n")
        elif cat == 3:
            # campo obrigatorio ausente
            campo = rnd.choice(["id", "type", "occurredAt", "isSubagentChild", "runId", "outcome", "threadId"])
            obj = json.loads(base_txt)
            if campo in ("id", "type", "occurredAt", "threadId"):
                obj["params"]["data"].pop(campo, None)
            else:
                obj["params"]["data"].pop(campo, None)
            casos.append(b"data: " + json.dumps(obj).encode() + b"\n\n")
        elif cat == 4:
            # tipo errado
            obj = json.loads(base_txt)
            campo = rnd.choice(["id", "type", "occurredAt", "isSubagentChild", "runId", "outcome", "cursor"])
            if campo == "cursor":
                obj["params"]["cursor"] = rnd.choice([123, True, None, ["x"]])
            elif campo == "isSubagentChild":
                obj["params"]["data"][campo] = "sim"
            else:
                obj["params"]["data"][campo] = rnd.choice([1, True, [], {}])
            casos.append(b"data: " + json.dumps(obj).encode() + b"\n\n")
        elif cat == 5:
            # aninhamento profundo
            depth = rnd.choice([80, 300, 1200])
            body = '{"jsonrpc":"2.0","method":"notifications/events/event","params":' + "[" * depth + "]" * depth + "}"
            casos.append(b"data: " + body.encode() + b"\n\n")
        elif cat == 6:
            # SSE com comentarios, CRLF/LF e varios data
            linhas = rnd.choice([
                b": comentario\r\ndata: " + base_txt.encode() + b"\r\n\r\n",
                b": a\n: b\r\n\r\ndata: {}\n\n",
                b"event: x\r\ndata: {\"jsonrpc\":\"2.0\",\r\ndata: \"method\":\"x\"}\r\n\r\n",
                b"data\n\n",
                b"\xef\xbb\xbfdata: " + base_txt.encode() + b"\n\n",
                b"data: hello\rdata: world\r\r",
            ])
            casos.append(linhas)
        elif cat == 7:
            # evento maior que o limite (max_event_bytes=2048)
            body = 'data: {"x":"' + "a" * rnd.randrange(2500, 5000) + '"}\n\n'
            casos.append(body.encode())
        elif cat == 8:
            # byte flip em evento valido
            b = bytearray(("data: " + base_txt + "\n\n").encode())
            for _ in range(rnd.randrange(1, 4)):
                b[rnd.randrange(0, len(b))] = rnd.randrange(0, 256)
            casos.append(bytes(b))
        elif cat == 9:
            # linha gigante (acima do limite de 1 MiB do parser) - poucos casos
            if i % 120 == 9:
                casos.append(b": " + b"z" * rnd.randrange(1_050_000, 1_100_000) + b"\n")
            else:
                casos.append(b"data: " + bytes([rnd.randrange(0, 256) for _ in range(rnd.randrange(1, 80))]) + b"\n\n")
        elif cat == 10:
            # JSON valido porem sem method/params/result
            obj = rnd.choice([{"jsonrpc": "2.0"}, {"jsonrpc": "2.0", "method": 5}, {"jsonrpc": "2.0", "params": []}])
            casos.append(b"data: " + json.dumps(obj).encode() + b"\n\n")
        else:
            # bytes totalmente aleatorios
            casos.append(bytes([rnd.randrange(0, 256) for _ in range(rnd.randrange(1, 120))]))
    return casos


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prova", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--port", type=int, default=49318)
    ap.add_argument("--secrets", required=True)
    ap.add_argument("--seed", type=int, default=424242)
    ap.add_argument("--count", type=int, default=2000)
    a = ap.parse_args()
    cont = c.Contador("E")
    work = os.path.join(a.work, "e")
    os.makedirs(work, exist_ok=True)
    casos = gerar_casos(a.seed, a.count)
    arquivo = os.path.join(work, "casos.txt")
    with open(arquivo, "w") as fp:
        for b in casos:
            fp.write(base64.b64encode(b).decode() + "\n")
    r = c.rodar([a.prova, "malformed", "--file", arquivo, "--event-name", "thread.run_settled",
                 "--max-event-bytes", "2048"], timeout=90)
    out = c.texto(r)
    print(f"e_seed={a.seed} e_casos={a.count} rc={r.returncode} saida={out.strip().splitlines()[-1] if out.strip() else ''}", flush=True)
    cont.check("E: 2000 malformadas sem trap e processo vivo", r.returncode == 0 and "processed=2000" in out and "alive=1" in out and "blood trap" not in out, out[-300:])
    # respostas HTTP hostis em consultas
    os.makedirs(a.secrets, exist_ok=True)
    tok = os.path.join(a.secrets, "fake-e.tok")
    with open(tok, "w") as fp:
        fp.write("tok-e\n")
    modos = [
        b'{"jsonrpc":"2.0","id":1,"result":{"pad":"\xff\xfe"}}',
        b'{"jsonrpc":"2.0","id":1,"result":',
        b'{"jsonrpc":"2.0","id":1,"result":{"isError":false,"structuredContent":{"threads":[],"total":18446744073709551616,"nextCursor":null}}}',
        b'{"jsonrpc":"2.0","id":1,"result":{"isError":false,"structuredContent":{"threads":[],"nextCursor":null}}}',
        b'{"jsonrpc":"2.0","id":1,"result":' + b"[" * 200 + b"]" * 200 + b"}",
        b'{"jsonrpc":"2.0","id":1,"result":{"isError":false,"structuredContent":{"threads":[],"total":"5","nextCursor":null}}}',
    ]
    estado = {"n": 0}
    def cb(srv, conn, req):
        i = estado["n"]
        estado["n"] += 1
        body = modos[i] if i < len(modos) else modos[-1]
        f.enviar(conn, f.montar_resposta(200, body))
    srv = f.ServidorFalso(a.port, cb)
    erros_ok = 0
    try:
        for i in range(len(modos)):
            rl = c.rodar([a.prova, "list", "--base", f"http://127.0.0.1:{a.port}", "--token-file", tok], timeout=8)
            txt = c.texto(rl)
            if rl.returncode == 1 and "ERROR kind=malformed_response" in txt and "blood trap" not in txt:
                erros_ok += 1
            else:
                print(f"AVISO E: modo {i} saida={txt[:160]}", flush=True)
    finally:
        srv.parar_servidor()
    cont.check("E: respostas HTTP hostis viram erro tipado sem trap", erros_ok == len(modos), f"{erros_ok}/{len(modos)}")
    # SSE com UTF-8 invalido no data
    port2 = a.port + 8
    def cb_utf8(srv, conn, req):
        corpo = bytearray(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
        corpo += f.sse_ativo("c0", False, 1000)
        corpo += b"data: \xff\xfe\n\n"
        f.enviar(conn, bytes(corpo))
    srv2 = f.ServidorFalso(port2, cb_utf8)
    try:
        rs = c.rodar([a.prova, "stream", "--base", f"http://127.0.0.1:{port2}", "--token-file", tok,
                      "--name", "thread.run_settled", "--stop-after-ms", "600",
                      "--min-backoff-ms", "20", "--max-backoff-ms", "50"], timeout=8)
    finally:
        srv2.parar_servidor()
    txt = c.texto(rs)
    cont.check("E: UTF-8 invalido em SSE recusado sem trap", "kind=protocol_incompatible" in txt and "blood trap" not in txt and rs.returncode == 0, txt[:200])
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
