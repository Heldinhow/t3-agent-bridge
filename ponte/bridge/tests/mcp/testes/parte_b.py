#!/usr/bin/env python3
"""Parte B: T3 isolado reiniciado com stream aberto (truncated/reconcile) e parado 10 s."""
import argparse
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c


def subir(a, base_dir, logpath):
    p = c.iniciar_t3_com_pidfile(a.t3iso, base_dir, a.port, logpath)
    ok = c.esperar_t3(a.port, 30.0)
    return p, ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prova", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--t3iso", required=True)
    ap.add_argument("--t3-app", required=True)
    ap.add_argument("--port", type=int, default=49301)
    ap.add_argument("--secrets", required=True)
    a = ap.parse_args()
    cont = c.Contador("B")
    work = os.path.join(a.work, "b")
    os.makedirs(work, exist_ok=True)
    logs = os.path.join(work, "logs")
    os.makedirs(logs, exist_ok=True)
    base_url = f"http://127.0.0.1:{a.port}"
    base_dir = os.path.join(work, "t3")
    t3 = None
    stream = None
    c.preparar_mock_acp(base_dir, a.t3_app, work)
    try:
        t3, ok = subir(a, base_dir, os.path.join(logs, "t3-1.log"))
        cont.check("B: T3 isolado sobe", ok)
        cont.check("B: CLI enxerga T3", c.esperar_cli(a.t3iso, base_dir))
        project_id = c.adicionar_projeto(a.t3iso, base_dir, os.path.join(base_dir, "proj"))
        read_tok_path = c.emitir_token(a.t3iso, base_dir, os.path.join(a.secrets, "read-b.tok"), False, "prova-b")
        op_tok_path = c.emitir_token(a.t3iso, base_dir, os.path.join(a.secrets, "op-b.tok"), True, "prova-b")
        with open(op_tok_path) as fp:
            op_tok = fp.read().strip()
        out_path = os.path.join(work, "stream.out")
        outf = open(out_path, "w")
        stream = subprocess.Popen([
            a.prova, "stream", "--base", base_url, "--token-file", read_tok_path,
            "--name", "thread.run_settled", "--heartbeat-ms", "1000",
            "--stop-after-ms", "35000", "--min-backoff-ms", "1000", "--max-backoff-ms", "30000",
        ], stdout=outf, stderr=subprocess.STDOUT)
        cont.check("B: stream conecta", c.esperar_contagem(out_path, "NOTICE kind=connected", 1, 5.0))
        # 1) evento antes do reinicio
        tid1 = c.lancar_thread_retry(base_url, op_tok, project_id, "b antes")
        cont.check("B: evento antes do reinicio", c.esperar_contagem(out_path, "\nEVENT ", 1, 6.0) and tid1 in c.ler_arquivo(out_path), tid1)
        # 2) reinicia T3
        c.parar_t3(t3)
        c.esperar_porta_livre(a.port, 5.0)
        t3, ok = subir(a, base_dir, os.path.join(logs, "t3-2.log"))
        cont.check("B: T3 reiniciado", ok)
        cont.check("B: reconecta com truncated", c.esperar_contagem(out_path, "NOTICE kind=truncated", 1, 12.0))
        # reconciliacao pedida pelo aviso
        rl = c.rodar([a.prova, "list", "--base", base_url, "--token-file", read_tok_path,
                      "--page-limit", "20", "--max-total", "200"], timeout=20)
        cont.check("B: reconciliacao lista thread anterior", rl.returncode == 0 and tid1 in rl.stdout and "LIST complete=1" in rl.stdout, rl.stdout[:120])
        # volta a receber
        tid2 = c.lancar_thread_retry(base_url, op_tok, project_id, "b depois 1")
        c.esperar_contagem(out_path, "\nEVENT ", 2, 8.0)
        cont.check("B: volta a receber apos reiniciar", tid2 in c.ler_arquivo(out_path), tid2)
        # 3) para por 10 s
        c.parar_t3(t3)
        t3 = None
        c.esperar_porta_livre(a.port, 5.0)
        t_fim = time.time() + 10.0
        while time.time() < t_fim:
            time.sleep(0.25)
        out = c.ler_arquivo(out_path)
        cont.check("B: T3 inacessivel avisado durante 10s", "NOTICE kind=unreachable" in out and "NOTICE kind=reconnecting" in out, out[-300:])
        t3, ok = subir(a, base_dir, os.path.join(logs, "t3-3.log"))
        cont.check("B: T3 de volta", ok)
        cont.check("B: reconecta com truncated de novo", c.esperar_contagem(out_path, "NOTICE kind=truncated", 2, 25.0))
        rl2 = c.rodar([a.prova, "list", "--base", base_url, "--token-file", read_tok_path,
                       "--page-limit", "20", "--max-total", "200"], timeout=20)
        cont.check("B: reconciliacao apos 10s", rl2.returncode == 0 and tid2 in rl2.stdout, rl2.stdout[:120])
        tid3 = c.lancar_thread_retry(base_url, op_tok, project_id, "b depois 2")
        c.esperar_contagem(out_path, "\nEVENT ", 3, 8.0)
        cont.check("B: volta a receber apos 10s parado", tid3 in c.ler_arquivo(out_path), tid3)
        # deixa o timer encerrar limpo
        try:
            stream.wait(timeout=20)
        except subprocess.TimeoutExpired:
            stream.kill(); stream.wait()
        outf.close()
        out = c.ler_arquivo(out_path)
        print("b_eventos=" + str(out.count("\nEVENT ")) + " truncated=" + str(out.count("NOTICE kind=truncated")) +
              " unreachable=" + str(out.count("NOTICE kind=unreachable")) +
              " connected=" + str(out.count("NOTICE kind=connected")) +
              " reconnecting=" + str(out.count("NOTICE kind=reconnecting")), flush=True)
        cont.check("B: encerrou limpo", stream.returncode == 0 and "STOPPED" in out, f"rc={stream.returncode}")
        # atraso de encerramento
        ms = re.findall(r"(STOP_REQUEST|STOPPED) ms=(\d+)", out)
        lat = 0
        if len(ms) >= 2:
            lat = int(ms[-1][1]) - int(ms[-2][1])
        print(f"b_stop_latency_ms={lat}", flush=True)
    finally:
        if stream is not None and stream.poll() is None:
            try:
                stream.kill(); stream.wait()
            except Exception:
                pass
        c.parar_t3(t3)
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
