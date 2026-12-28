#!/usr/bin/env python3
"""Parte A: T3 isolado real, tres streams + consultas, paginacao, falha antes de iniciar, latencia."""
import argparse
import concurrent.futures
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prova", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--t3iso", required=True)
    ap.add_argument("--t3-app", required=True)
    ap.add_argument("--port", type=int, default=49300)
    ap.add_argument("--secrets", required=True)
    a = ap.parse_args()
    cont = c.Contador("A")
    work = os.path.join(a.work, "a")
    os.makedirs(work, exist_ok=True)
    logs = os.path.join(work, "logs")
    os.makedirs(logs, exist_ok=True)
    base_url = f"http://127.0.0.1:{a.port}"
    base_dir = os.path.join(work, "t3")
    c.preparar_mock_acp(base_dir, a.t3_app, work)
    t3 = None
    multi = None
    try:
        t3 = c.iniciar_t3_com_pidfile(a.t3iso, base_dir, a.port, os.path.join(logs, "t3.log"))
        cont.check("A: T3 isolado sobe e responde 401", c.esperar_t3(a.port), "")
        cont.check("A: CLI enxerga T3", c.esperar_cli(a.t3iso, base_dir), "")
        project_id = c.adicionar_projeto(a.t3iso, base_dir, os.path.join(base_dir, "proj"))
        read_tok_path = c.emitir_token(a.t3iso, base_dir, os.path.join(a.secrets, "read-a.tok"), False, "prova-a")
        op_tok_path = c.emitir_token(a.t3iso, base_dir, os.path.join(a.secrets, "op-a.tok"), True, "prova-a")
        read_tok = open(read_tok_path).read().strip()
        op_tok = open(op_tok_path).read().strip()
        cont.check("A: projeto criado", bool(project_id), str(project_id)[:40])
        # cursor base para poll
        r = c.rodar([a.prova, "poll", "--base", base_url, "--token-file", read_tok_path, "--name", "thread.run_settled"], timeout=15)
        cont.check("A: poll inicial responde", r.returncode == 0 and "POLL " in r.stdout, c.texto(r)[:120])
        m = re.search(r"cursor=(\S+)", r.stdout)
        base_cursor = m.group(1) if m else ""
        out_path = os.path.join(work, "multi.out")
        outf = open(out_path, "w")
        multi = subprocess.Popen([
            a.prova, "multi", "--base", base_url, "--token-file", read_tok_path,
            "--stream", "thread.run_settled", "--stream", "thread.needs_input",
            "--stream", "thread.input_resolved",
            "--duration-ms", "22000", "--heartbeat-ms", "1000",
            "--query-every-ms", "1500", "--min-backoff-ms", "1000", "--max-backoff-ms", "3000",
        ], stdout=outf, stderr=subprocess.STDOUT)
        cont.check("A: tres streams conectam no mesmo processo", c.esperar_contagem(out_path, "NOTICE kind=connected", 3, 6.0), "")
        # falha antes de iniciar: provedor ACP local cujo executavel nao existe (ver
        # preparar_mock_acp). Nunca um provedor real.
        codex_id = ""
        erro_codex = ""
        try:
            codex_id = c.lancar_thread(base_url, op_tok, project_id, "falha codex", "brokenAcp", "default")
        except Exception as e:
            erro_codex = str(e)
        if not codex_id:
            print(f"AVISO A: launch provedor quebrado falhou: {erro_codex[:220]}", flush=True)
        mock_ids = []
        def lancar(i):
            return c.lancar_thread(base_url, op_tok, project_id, f"mock {i}", "mockAcp", "mock-model")
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
            for tid in ex.map(lancar, range(14)):
                mock_ids.append(tid)
        cont.check("A: 14 threads mock lancadas", len(mock_ids) == 14 and all(mock_ids), f"{len(mock_ids)}")
        # espera eventos
        c.esperar_contagem(out_path, "\nEVENT ", 30, 12.0)
        time.sleep(0.5)
        # espera a falha antes de iniciar ficar registrada como failed
        if codex_id:
            fim_codex = time.time() + 15.0
            while time.time() < fim_codex:
                rr = c.rodar([a.prova, "read", "--base", base_url, "--token-file", read_tok_path,
                              "--thread", codex_id], timeout=10)
                if "status=failed" in rr.stdout:
                    break
                time.sleep(0.4)
        # lista paginada (pagina 5) e lista incompleta
        rlist = c.rodar([a.prova, "list", "--base", base_url, "--token-file", read_tok_path,
                         "--page-limit", "5", "--max-total", "200"], timeout=20)
        rinc = c.rodar([a.prova, "list", "--base", base_url, "--token-file", read_tok_path,
                        "--page-limit", "5", "--max-total", "5"], timeout=20)
        if codex_id:
            rread = c.rodar([a.prova, "read", "--base", base_url, "--token-file", read_tok_path,
                             "--thread", codex_id], timeout=15)
        else:
            rread = None
        time.sleep(0.5)
        rpoll = c.rodar([a.prova, "poll", "--base", base_url, "--token-file", read_tok_path,
                         "--name", "thread.run_settled", "--cursor", base_cursor], timeout=15)
        # encerra multi
        try:
            multi.wait(timeout=20)
        except subprocess.TimeoutExpired:
            multi.kill(); multi.wait()
        outf.close()
        out = c.ler_arquivo(out_path)

        def eventos(txt):
            evs = []
            for line in txt.splitlines():
                if not line.startswith("EVENT "):
                    continue
                kv = {}
                for part in line[6:].split(" "):
                    if "=" in part:
                        k, v = part.split("=", 1)
                        kv[k] = v
                evs.append(kv)
            return evs

        evs = eventos(out)
        por_tipo = {}
        lat = []
        threads_vistas = set()
        for e in evs:
            por_tipo[e.get("name", "")] = por_tipo.get(e.get("name", ""), 0) + 1
            threads_vistas.add(e.get("thread", ""))
            try:
                ms = float(e.get("received_ms", "0")) - c.iso_para_ms(e.get("occurred_at", "1970-01-01T00:00:00Z"))
                lat.append(ms)
            except Exception:
                pass
        total = len(evs)
        p50, p95 = c.p50_p95(lat)
        print(f"a_total_eventos={total} run_settled={por_tipo.get('thread.run_settled',0)} needs_input={por_tipo.get('thread.needs_input',0)} input_resolved={por_tipo.get('thread.input_resolved',0)} p50_ms={p50:.1f} p95_ms={p95:.1f} lat_n={len(lat)}", flush=True)
        cont.check("A: tres tipos recebidos", all(por_tipo.get(t, 0) > 0 for t in ("thread.run_settled", "thread.needs_input", "thread.input_resolved")), str(por_tipo))
        cont.check("A: >=30 eventos reais com latencia", total >= 30 and len(lat) >= 30, f"total={total} lat={len(lat)}")
        cont.check("A: p50/p95 plausiveis (0..5000ms)", 0 <= p50 <= 5000 and 0 <= p95 <= 5000, f"p50={p50} p95={p95}")
        cont.check("A: queries no mesmo processo", out.count("QUERY_LIST") >= 2 and "QUERY_ERROR" not in out, f"list={out.count('QUERY_LIST')}")
        # lista paginada
        mlist = re.search(r"LIST complete=(\d) pages=(\d+) total=(\d+) count=(\d+)", rlist.stdout)
        cont.check("A: lista pagina mais de uma vez e completa", rlist.returncode == 0 and mlist is not None and int(mlist.group(1)) == 1 and int(mlist.group(2)) >= 2 and int(mlist.group(4)) >= 13, rlist.stdout[:160] + c.texto(rlist)[:80])
        minc = re.search(r"LIST complete=(\d) pages=(\d+) total=(\d+) count=(\d+)", rinc.stdout)
        cont.check("A: lista com limite indica incompleta", rinc.returncode == 0 and minc is not None and int(minc.group(1)) == 0 and int(minc.group(4)) == 5, rinc.stdout[:120])
        cont.check("A: falha antes de iniciar aparece na lista como failed", bool(codex_id) and (f"THREAD id={codex_id} status=failed" in rlist.stdout), f"codex_id={codex_id} {rlist.stdout[-200:]}")
        cont.check("A: falha antes de iniciar nao gera evento no stream", bool(codex_id) and codex_id not in threads_vistas, f"codex_id={codex_id}")
        cont.check("A: read_thread devolve titulo, estado e ultimo erro", rread is not None and rread.returncode == 0 and "READ " in rread.stdout and "title=falha codex" in rread.stdout and "status=failed" in rread.stdout and "last_error=provider_error" in rread.stdout, (rread.stdout[:200] if rread else "sem read"))
        mpoll = re.search(r"POLL count=(\d+)", rpoll.stdout)
        cont.check("A: poll_events recupera eventos reais", rpoll.returncode == 0 and mpoll is not None and int(mpoll.group(1)) >= 10 and "PEVENT " in rpoll.stdout, rpoll.stdout[:160])
        cont.check("A: encerramento limpo do multi", multi is not None and multi.returncode == 0 and "STOPPED" in out, f"rc={getattr(multi, 'returncode', None)}")
    finally:
        if multi is not None and multi.poll() is None:
            try:
                multi.kill(); multi.wait()
            except Exception:
                pass
        c.parar_t3(t3)
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
