#!/usr/bin/env python3
"""Parte G: RAM e CPU com 3 streams ociosos por 20 s contra T3 isolado."""
import argparse
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c


def cpu_segundos(txt):
    txt = txt.strip()
    if not txt:
        return 0.0
    partes = txt.split(":")
    try:
        if len(partes) == 2:
            return int(partes[0]) * 60 + float(partes[1])
        if len(partes) == 3:
            return int(partes[0]) * 3600 + int(partes[1]) * 60 + float(partes[2])
    except ValueError:
        return 0.0
    return 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prova", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--t3iso", required=True)
    ap.add_argument("--port", type=int, default=49325)
    ap.add_argument("--secrets", required=True)
    a = ap.parse_args()
    cont = c.Contador("G")
    work = os.path.join(a.work, "g")
    os.makedirs(work, exist_ok=True)
    logs = os.path.join(work, "logs")
    os.makedirs(logs, exist_ok=True)
    base_url = f"http://127.0.0.1:{a.port}"
    base_dir = os.path.join(work, "t3")
    t3 = None
    proc = None
    try:
        t3 = c.iniciar_t3_com_pidfile(a.t3iso, base_dir, a.port, os.path.join(logs, "t3.log"))
        cont.check("G: T3 isolado sobe", c.esperar_t3(a.port, 30.0))
        cont.check("G: CLI enxerga T3", c.esperar_cli(a.t3iso, base_dir))
        tok_path = c.emitir_token(a.t3iso, base_dir, os.path.join(a.secrets, "read-g.tok"), False, "prova-g")
        out_path = os.path.join(work, "multi.out")
        outf = open(out_path, "w")
        proc = subprocess.Popen([
            a.prova, "multi", "--base", base_url, "--token-file", tok_path,
            "--stream", "thread.run_settled", "--stream", "thread.needs_input",
            "--stream", "thread.input_resolved", "--duration-ms", "20000",
            "--heartbeat-ms", "1000", "--query-every-ms", "0",
            "--min-backoff-ms", "1000", "--max-backoff-ms", "30000",
        ], stdout=outf, stderr=subprocess.STDOUT)
        conectados = c.esperar_contagem(out_path, "NOTICE kind=connected", 3, 8.0)
        rss_max = 0
        cpu_ini = 0.0
        cpu_fim = 0.0
        primeira = True
        while proc.poll() is None:
            # Windows: K32GetProcessMemoryInfo/GetProcessTimes (sem ps -o rss=/time= do Mac).
            rss = c.rss_kb_pid(proc.pid)
            if rss > 0:
                rss_max = max(rss_max, rss)
            cs = c.cpu_s_pid(proc.pid)
            if cs is not None:
                if primeira:
                    cpu_ini = cs
                    primeira = False
                else:
                    cpu_fim = cs
            time.sleep(0.5)
        proc.wait()
        outf.close()
        out = c.ler_arquivo(out_path)
        cpu_delta = max(0.0, cpu_fim - cpu_ini)
        print(f"g_rss_max_kb={rss_max} g_cpu_s={cpu_delta:.3f} g_conectados={out.count('NOTICE kind=connected')} g_eventos={out.count('EVENT ')} rc={proc.returncode}", flush=True)
        cont.check("G: 3 streams conectam e ficam ociosos 20s sem cair",
                   conectados and proc.returncode == 0 and out.count("NOTICE kind=connected") >= 3 and
                   "kind=reconnecting" not in out and "kind=unreachable" not in out and "kind=protocol_incompatible" not in out and "STOPPED" in out,
                   out[-300:])
        cont.check("G: RAM contida", 0 < rss_max <= 20 * 1024, f"rss={rss_max}KB")
        cont.check("G: CPU contida em 20s ociosos", cpu_delta <= 1.0, f"cpu={cpu_delta:.3f}s")
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill(); proc.wait()
            except Exception:
                pass
        c.parar_t3(t3)
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
