#!/usr/bin/env python3
"""Parte B-MCP: falhas de renovação do token MCP (save, deny, revogação) em T3 isolado."""
import argparse
import hashlib
import json
import os
import signal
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
    ap.add_argument("--aprovar", required=True)
    ap.add_argument("--port", type=int, default=49205)
    a = ap.parse_args()

    cont = c.Contador("B-MCP")
    base_url = f"http://127.0.0.1:{a.port}"
    base_dir = os.path.join(a.work, "base-BM")
    arm = os.path.join(a.work, "arm-BM")
    logs = os.path.join(a.work, "logs")
    os.makedirs(logs, exist_ok=True)
    os.makedirs(arm, exist_ok=True)
    os.chmod(arm, 0o700)
    mcp_path = os.path.join(arm, "armazem-mcp-read.json")
    mcp_old = os.path.join(arm, "anterior-mcp-read.json")
    t3 = None

    def arquivo_sha(path):
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()

    def esperar_arquivo(path, timeout=10.0):
        fim = time.time() + timeout
        while time.time() < fim:
            if os.path.exists(path):
                return True
            time.sleep(0.05)
        return False

    def matar_grupo(p):
        c.matar_grupo(p)

    try:
        t3 = c.iniciar_t3(a.t3iso, base_dir, a.port, os.path.join(logs, "t3-BM.log"))
        cont.check("B-MCP: T3 isolado (porta 49205) pronto", c.esperar_t3(a.port))
        cont.check("B-MCP: CLI enxerga o T3", c.esperar_cli(a.t3iso, base_dir))
        # adapta o bloco extraido (indentacao 8 -> 8, nomes já definidos)
        # provas de renovação MCP: salvar falhando, login negado, revogação falhando
        log_m = os.path.join(logs, "B-login-mcp.out")
        rc, saida_m, _, _ = c.executar_com_aprovacao(
            a.prova,
            ["login", "--base", base_url, "--out", mcp_path, "--inv-dir", arm, "--timeout-ms", "15000"],
            log_m, a.aprovar, a.t3iso, base_dir, base_url,
        )
        cont.check("B-MCP: login MCP inicial rc=0", rc == 0, f"rc={rc}")
        v, _ = c.verificar_arquivo(a.prova, mcp_path)
        cont.check("B-MCP: token MCP inicial aceito", v == "Accepted", v)
        sha_m = arquivo_sha(mcp_path)

        log_m2 = os.path.join(logs, "B-renew-mcp-savefail.out")
        rc, saida_ms, _, _ = c.executar_com_aprovacao(
            a.prova,
            ["renew-mcp", "--base", base_url, "--estado-dir", arm, "--timeout-ms", "15000",
             "--falha-salvar"],
            log_m2, a.aprovar, a.t3iso, base_dir, base_url,
        )
        print(f"SAIDA mcp_save_falha: {saida_ms.strip().splitlines()[-1] if saida_ms.strip() else ''}", flush=True)
        cont.check("B-MCP: save falhando no MCP mantem antigo",
                   rc == 1 and "token antigo mantido" in saida_ms and arquivo_sha(mcp_path) == sha_m)
        v, _ = c.verificar_arquivo(a.prova, mcp_path)
        cont.check("B-MCP: token MCP antigo ainda funciona apos falha de save", v == "Accepted", v)
        rej = os.path.join(arm, "rejeitado-mcp-read.json")
        cont.check("B-MCP: save falhando gravou registro rejeitado para prova", os.path.exists(rej))
        if os.path.exists(rej):
            vr, _ = c.verificar_arquivo(a.prova, rej)
            cont.check("B-MCP: credencial MCP nova foi revogada na falha de save", vr == "Rejected", vr)

        log_m3 = os.path.join(logs, "B-renew-mcp-deny.out")
        rc, saida_md, ap_rc3, _ = c.executar_com_aprovacao(
            a.prova,
            ["renew-mcp", "--base", base_url, "--estado-dir", arm, "--timeout-ms", "15000"],
            log_m3, a.aprovar, a.t3iso, base_dir, base_url, extra_aprovar=["--deny"],
        )
        cont.check("B-MCP: login negado no renew_mcp mantem antigo",
                   rc != 0 and arquivo_sha(mcp_path) == sha_m)
        v, _ = c.verificar_arquivo(a.prova, mcp_path)
        cont.check("B-MCP: token MCP antigo segue valido apos deny", v == "Accepted", v)

        # revogação MCP falhando: para o T3 durante a pausa depois de salvar
        marker_m = os.path.join(arm, "marco-depois")
        if os.path.exists(marker_m):
            os.remove(marker_m)
        log_path = os.path.join(logs, "B-renew-mcp-revfail.out")
        logf = open(log_path, "w")
        p = c.abrir_processo(
            [a.prova, "renew-mcp", "--base", base_url, "--estado-dir", arm,
             "--timeout-ms", "15000", "--pausa-depois-ms", "3000"],
            stdout=logf, stderr=subprocess.STDOUT,
        )
        ok_url = False
        for _ in range(200):
            try:
                with open(log_path, errors="replace") as f:
                    linhas = [l.strip() for l in f if l.startswith("AUTH_URL ")]
                if linhas:
                    url_m = linhas[0].split(" ", 1)[1]
                    ok_url = True
                    break
            except OSError:
                pass
            time.sleep(0.05)
        cont.check("B-MCP: renew_mcp com pausa imprimiu AUTH_URL", ok_url)
        if ok_url:
            ap = c.rodar([c.PY, a.aprovar, "--t3iso", a.t3iso, "--base-dir", base_dir,
                          "--base", base_url, "--authorize-url", url_m], timeout=30)
            cont.check("B-MCP: aprovacao do renew_mcp com pausa ok", ap.returncode == 0)
        cont.check("B-MCP: renew_mcp chegou a pausa depois de salvar", esperar_arquivo(marker_m, timeout=15))
        c.parar_t3(t3)
        t3 = None
        cont.check("B-MCP: T3 parado durante pausa", c.esperar_porta_livre(a.port))
        try:
            rc_m = p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            matar_grupo(p)
            p.wait()
            rc_m = 124
        c.fechar_grupo(p)
        logf.close()
        with open(log_path, errors="replace") as f:
            saida_mr = f.read()
        print(f"SAIDA mcp_revoke_falha: {saida_mr.strip().splitlines()[-1] if saida_mr.strip() else ''}", flush=True)
        cont.check("B-MCP: revogacao MCP falhando -> left_active com aviso",
                   rc_m == 0 and "revogacao=left_active" in saida_mr and "aviso=[]" not in saida_mr)
        # reinicia T3 no mesmo base para provar novo/antigo
        t3 = c.iniciar_t3(a.t3iso, base_dir, a.port, os.path.join(logs, "t3-B-restart.log"))
        cont.check("B-MCP: T3 reiniciado pronto", c.esperar_t3(a.port))
        cont.check("B-MCP: CLI ve o T3 reiniciado", c.esperar_cli(a.t3iso, base_dir))
        v_new, _ = c.verificar_arquivo(a.prova, mcp_path)
        cont.check("B-MCP: MCP novo salvo funciona apos reinicio", v_new == "Accepted", v_new)
        v_oldm, _ = c.verificar_arquivo(a.prova, mcp_old)
        cont.check("B-MCP: MCP antigo continua ativo (left_active honesto)", v_oldm == "Accepted", v_oldm)
        rlist = c.rodar(c.t3iso_argv(a.t3iso, base_dir, "auth", "session", "list", "--json"), timeout=15)
        try:
            linhas = json.loads(rlist.stdout)
        except Exception:
            linhas = []
        print(f"SESSOES_TODAS mcp_revoke_falha n={len(linhas)}", flush=True)
        for row in linhas:
            print(f"SESSAO_TODA mcp_revoke_falha id={row.get('sessionId')} subject={row.get('subject')} method={row.get('method')}", flush=True)
    finally:
        c.parar_t3(t3)
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
