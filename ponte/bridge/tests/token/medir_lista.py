#!/usr/bin/env python3
"""Mede auth session list --json pela funcao real da ponte (prova.cmd_medir_lista ->
token.sessoes_operate -> executar_cli -> CLI real do T3 isolado).

Condicoes: repouso, carga moderada e curta, e logo apos matar uma renovacao em voo.
Registra p50, p95, maximo e, por falha, o motivo fixo e a duracao. Nao imprime segredos.
Uso (Git Bash, depois de provar.sh ter compilado prova.exe/cli_runner.exe):
  python medir_lista.py [--t3iso C:/.../ponte/t3iso-win.py] [--port 49230]
"""
import argparse
import http.client
import math
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import comum as c

c.CLI_RUNNER = os.environ.get("TOKEN_CLI_RUNNER", os.path.join(AQUI, "cli_runner.exe"))
PROVA = os.path.join(AQUI, "prova.exe" if c.WIN else "prova")


def percentil(valores, p):
    if not valores:
        return 0.0
    v = sorted(valores)
    idx = max(0, min(len(v) - 1, int(math.ceil(p / 100.0 * len(v))) - 1))
    return float(v[idx])


def rodar_medicao(cfg, n):
    r = c.rodar_prova(PROVA, ["medir-lista"] + list(cfg) + ["--iteracoes", str(n)], timeout=60 + n * 10)
    res = []
    for ln in (r.stdout or "").splitlines():
        if not ln.startswith("LISTA "):
            continue
        kv = {}
        for parte in ln[6:].split(" "):
            if "=" in parte:
                k, v = parte.split("=", 1)
                kv[k] = v
        ms = int(kv.get("ms", "0"))
        ok = kv.get("ok") == "1"
        motivo = ""
        if not ok:
            det = kv.get("detalhe", "")
            motivo = det.split(": ", 1)[1] if ": " in det else det
        res.append({"ms": ms, "ok": ok, "motivo": motivo, "bruto": ln})
    if len(res) != n:
        print(f"AVISO medicao: esperava {n} linhas LISTA, veio {len(res)} (rc={r.returncode}) {c.texto(r)[:200]}", flush=True)
    return res


def resumir(nome, res):
    ok = [x for x in res if x["ok"]]
    falhas = [x for x in res if not x["ok"]]
    ms = [x["ms"] for x in ok]
    if ms:
        p50 = statistics.median(ms)
        p95 = percentil(ms, 95)
        mx = max(ms)
        print(f"CONDICAO {nome} n={len(res)} ok={len(ok)} falhas={len(falhas)} p50={p50:.0f} p95={p95:.0f} max={mx}", flush=True)
    else:
        print(f"CONDICAO {nome} n={len(res)} ok=0 falhas={len(falhas)} p50=- p95=- max=-", flush=True)
    for f in falhas:
        print(f"FALHA {nome} motivo={f['motivo']} ms={f['ms']} linha={f['bruto']}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ponte_dir = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
    if c.WIN or sys.platform.startswith("linux"):
        padrao_t3iso = os.path.join(ponte_dir, "t3iso-win.py")
    else:
        padrao_t3iso = os.path.join(ponte_dir, "t3iso.sh")
    ap.add_argument("--t3iso", default=padrao_t3iso)
    ap.add_argument("--port", type=int, default=49230)
    ap.add_argument("--repouso", type=int, default=30)
    ap.add_argument("--carga", type=int, default=15)
    ap.add_argument("--pos-kill", type=int, default=4)
    a = ap.parse_args()
    if not os.path.isfile(PROVA):
        print(f"ABORTADO: {PROVA} nao existe; rode provar.sh antes", flush=True)
        return 2
    base_tmp = os.environ.get("TEMP") or tempfile.gettempdir()
    raiz = tempfile.mkdtemp(prefix="medir-lista-", dir=base_tmp)
    base = os.path.join(raiz, "base")
    arm = os.path.join(raiz, "arm")
    os.makedirs(arm, exist_ok=True)
    base_url = f"http://127.0.0.1:{a.port}"
    t3 = None
    parar_carga = threading.Event()
    threads = []
    try:
        wrapper = c.criar_wrapper(os.path.join(arm, "cli-real"), a.t3iso, base)
        t3 = c.iniciar_t3(a.t3iso, base, a.port, os.path.join(raiz, "t3.log"))
        if not c.esperar_t3(a.port, 40) or not c.esperar_cli(a.t3iso, base, 30):
            print("ABORTADO: T3 isolado nao ficou pronto", flush=True)
            return 2
        cfg = ["--cli", wrapper, "--base", base_url, "--home", os.path.join(base, "home"),
               "--t3-home", os.path.join(base, "base"), "--tmp", os.path.join(base, "tmp")]
        r = c.rodar_prova(PROVA, ["issue-operate"] + cfg + ["--estado-dir", arm, "--inv-dir", arm], timeout=60)
        if r.returncode != 0:
            print("ABORTADO: emissao inicial falhou: " + c.texto(r)[:200], flush=True)
            return 2
        # aquecimento (primeiro uso do cache da CLI)
        cal = rodar_medicao(cfg, 3)
        print(f"CONDICAO aquecimento n={len(cal)} ok={sum(1 for x in cal if x['ok'])} ms={[x['ms'] for x in cal]}", flush=True)

        repouso = rodar_medicao(cfg, a.repouso)
        resumir("repouso", repouso)

        # carga moderada e curta: 3 workers de list pela CLI real + 1 emissor + 1 HTTP 401
        contadores = {"cli_list": 0, "cli_issue": 0, "http": 0, "erros": 0}
        trava = threading.Lock()

        def worker_list():
            while not parar_carga.is_set():
                try:
                    r = c.rodar(c.t3iso_argv(a.t3iso, base, "auth", "session", "list", "--json"), timeout=30)
                    with trava:
                        if r.returncode == 0:
                            contadores["cli_list"] += 1
                        else:
                            contadores["erros"] += 1
                except Exception:
                    with trava:
                        contadores["erros"] += 1

        def worker_issue():
            while not parar_carga.is_set():
                try:
                    r = c.rodar(c.t3iso_argv(a.t3iso, base, "auth", "session", "issue",
                                             "--scope", "orchestration:read", "--ttl", "1h",
                                             "--label", "carga", "--subject", "carga", "--token-only"), timeout=30)
                    with trava:
                        if r.returncode == 0:
                            contadores["cli_issue"] += 1
                        else:
                            contadores["erros"] += 1
                except Exception:
                    with trava:
                        contadores["erros"] += 1
                time.sleep(0.4)

        def worker_http():
            while not parar_carga.is_set():
                try:
                    con = http.client.HTTPConnection("127.0.0.1", a.port, timeout=2)
                    con.request("POST", "/mcp", body=b"{}", headers={"Content-Type": "application/json"})
                    rr = con.getresponse()
                    rr.read()
                    con.close()
                    with trava:
                        contadores["http"] += 1
                except Exception:
                    pass
                time.sleep(0.05)

        for fn in (worker_list, worker_list, worker_list, worker_issue, worker_http):
            t = threading.Thread(target=fn, daemon=True)
            t.start()
            threads.append(t)
        time.sleep(0.5)
        carga = rodar_medicao(cfg, a.carga)
        parar_carga.set()
        for t in threads:
            t.join(timeout=40)
        resumir("carga_moderada_curta", carga)
        print(f"CARGA ops cli_list={contadores['cli_list']} cli_issue={contadores['cli_issue']} http={contadores['http']} erros_load={contadores['erros']}", flush=True)

        # logo apos matar renovacoes em voo (em instantes variados do fluxo)
        pos = []
        for rodada, atraso_ms in enumerate((120, 220, 320, 420, 520, 650)):
            log = open(os.path.join(raiz, f"renew-{rodada}.log"), "w")
            p = c.abrir_processo([PROVA, "renew-operate"] + cfg + ["--estado-dir", arm],
                                 stdout=log, stderr=subprocess.STDOUT)
            time.sleep(atraso_ms / 1000.0)
            vivo_antes = p.poll() is None
            c.matar_grupo(p)
            p.wait(timeout=10)
            c.fechar_grupo(p)
            log.close()
            # imediatamente apos a morte abrupta
            res = rodar_medicao(cfg, a.pos_kill)
            for x in res:
                x["rodada"] = rodada
                x["atraso_ms"] = atraso_ms
                x["estava_viva"] = vivo_antes
            pos += res
            print(f"POS_KILL rodada={rodada} atraso_ms={atraso_ms} renovacao_viva_no_corte={vivo_antes} ms={[x['ms'] for x in res]} ok={[x['ok'] for x in res]}", flush=True)
        resumir("pos_kill_renovacao", pos)

        # O token salvo continua valido depois das quedas?
        v, _ = c.verificar_arquivo(PROVA, os.path.join(arm, "armazem-t3-operate.json"))
        print(f"TOKEN_SALVO_APOS_QUEDAS verificacao={v}", flush=True)
        return 0
    finally:
        parar_carga.set()
        for t in threads:
            try:
                t.join(timeout=5)
            except Exception:
                pass
        c.parar_t3(t3)
        # so apaga depois de o T3 ter saido
        for _ in range(10):
            try:
                shutil.rmtree(raiz)
                break
            except OSError:
                time.sleep(0.3)
        print(f"LIMPEZA pasta_apagada={not os.path.exists(raiz)}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
