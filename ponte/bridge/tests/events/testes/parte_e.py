#!/usr/bin/env python3
"""Parte E: 1.000 threads — requisicoes por volta, tempo e CPU em repouso."""
import argparse
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c
import fake_mcp as fm

TS = fm.TS


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--secrets", required=True)
    ap.add_argument("--port-base", type=int, default=49450)
    a = ap.parse_args()
    cont = c.Contador("E")
    root = os.path.join(a.work, "e")
    c.preparar_raiz(root)
    db = c.init_db(root)
    tok = c.escrever_token(a.secrets, "tok-e.txt", "tok-e")
    port = a.port_base
    hub = fm.Hub()
    for i in range(1000):
        hub.threads[f"t-{i:04d}"] = {"title": f"Thread {i}", "status": "running", "latestRunId": f"run-{i}",
                                      "updatedAt": TS, "recentRuns": []}
    marcas = []       # (time, list_calls, read_calls) a cada inicio de volta (cursor 0)
    t0 = time.time()

    def list_fn(args):
        cur = int(args.get("cursor") or 0)
        if cur == 0:
            marcas.append((time.time(), hub.list_calls, hub.read_calls))
        return hub.default_list(args)

    hub.list_fn = list_fn
    hub.start(port)
    p = c.iniciar_bridge(c.args_run(root, f"http://127.0.0.1:{port}", tok, duration_ms=60000,
                                    reconcile_ms=1000, retry_ms=300, page_limit=100, max_total=2000, max_pages=50),
                         os.path.join(root, "bridge.out"))
    ok = False
    try:
        # baseline: 1000 leituras de runs (uma vez) e marcador duravel
        fim = time.time() + 40.0
        while time.time() < fim and hub.read_calls < 1000:
            time.sleep(0.02)
        t_baseline_reads = time.time() - t0
        baseline_reads = hub.read_calls
        baseline_pages = hub.list_calls
        # espera o baseline e 2 voltas periodicas; depois mede 4 voltas inteiras
        fim = time.time() + 15.0
        while time.time() < fim and len(marcas) < 3:
            time.sleep(0.01)
        if len(marcas) >= 3:
            cpu_pre = c.mc.cpu_s_pid(p.pid)
            fim = time.time() + 15.0
            while time.time() < fim and len(marcas) < 8:
                time.sleep(0.01)
            cpu_post = c.mc.cpu_s_pid(p.pid)
            rss_now = c.mc.rss_kb_pid(p.pid)
            if len(marcas) >= 8:
                a0 = marcas[3]
                a4 = marcas[7]
                span_s = a4[0] - a0[0]
                pages = a4[1] - a0[1]
                reads = a4[2] - a0[2]
                cpu_delta = (cpu_post - cpu_pre) if (cpu_pre is not None and cpu_post is not None) else None
                ok = True
                voltas = 4
                print(f"e_threads=1000 baseline_list_pages={baseline_pages} baseline_reads={baseline_reads} baseline_s={t_baseline_reads:.2f} "
                      f"voltas={voltas} paginas_por_volta={pages / voltas:.1f} leituras_por_volta={reads / voltas:.1f} span_s={span_s:.2f} "
                      f"cpu_s_janela={cpu_delta if cpu_delta is not None else -1:.3f} rss_kb={rss_now}", flush=True)
                cont.check("E: baseline leu 1000 threads uma vez e paginou a lista", baseline_reads == 1000 and baseline_pages == 10, f"reads={baseline_reads} pages={baseline_pages}")
                cont.check("E: 10 requetes de lista por volta e 0 read_thread em repouso", pages == 40 and reads == 0, f"pages={pages} reads={reads}")
                cont.check("E: volta periodica a cada ~1 s", 3.6 <= span_s <= 4.8, f"span_s={span_s:.2f}")
                cont.check("E: CPU baixa em repouso (<= 0.40 s em 4 s)", cpu_delta is not None and 0 <= cpu_delta <= 0.40, f"cpu={cpu_delta}")
                cont.check("E: RSS <= 60 MB", 0 < rss_now <= 60 * 1024, f"rss_kb={rss_now}")
        if not ok:
            print(f"e_threads=1000 baseline_reads={hub.read_calls} baseline_pages={hub.list_calls} marcas={len(marcas)}", flush=True)
    finally:
        hub.parar()
        c.parar_bridge(p)
    if not ok:
        cont.check("E: coleta da janela de repouso", False, f"marcas={len(marcas)} reads={hub.read_calls} lists={hub.list_calls} saida={c.ler_texto(os.path.join(root, 'bridge.out'))[:200]}")
    else:
        snap = c.snapshot(db)
        cont.check("E: baseline gravado sem avisos de threads running", dict(snap["facts"]).get("bridge.baseline") == "bridge.baseline" and snap["outbox"] == [], f"facts={len(snap['facts'])} outbox={len(snap['outbox'])}")
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
