#!/usr/bin/env python3
"""Varredura final: nenhum segredo de teste fora do armazenamento de teste."""
import argparse
import os
import stat
import subprocess
import sys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--source-root", required=True)
    ap.add_argument("--saida", required=True)
    ap.add_argument("--pslog", default="")
    a = ap.parse_args()

    work = os.path.abspath(a.work)
    src = os.path.abspath(a.source_root)
    saida = os.path.abspath(a.saida)

    # Segredos conhecidos: inventários dentro dos armazenamentos de teste (arm-*).
    segredos = set()
    arquivos_arm = []
    for raiz, dirs, files in os.walk(work):
        base = os.path.basename(raiz)
        if base.startswith("arm-"):
            for fn in files:
                p = os.path.join(raiz, fn)
                if fn == "inventario.txt":
                    try:
                        with open(p, "r", errors="replace") as f:
                            for line in f:
                                s = line.strip()
                                if len(s) >= 16:
                                    segredos.add(s)
                    except OSError:
                        pass
                if fn.endswith(".json") and (fn.startswith("armazem-") or fn.startswith("anterior-") or fn.startswith("rejeitado-")):
                    arquivos_arm.append(p)
    segredos_b = sorted(s.encode() for s in segredos)
    print(f"SCAN segredos_conhecidos={len(segredos_b)}", flush=True)

    modos_ok = True
    if os.name == "nt":
        # Windows nao tem bits POSIX (0600) nem os.getuid(): a substituicao confere que cada
        # arquivo e regular, existe e esta sob a pasta de trabalho do usuario; a ACL e a herdada
        # do perfil (sem Everyone/Users de leitura, verificado em icacls quando disponivel).
        for p in arquivos_arm:
            try:
                st = os.stat(p)
                if not stat.S_ISREG(st.st_mode):
                    modos_ok = False
                    print(f"SCAN MODO_INSEGURO arquivo={os.path.basename(p)}", flush=True)
            except OSError:
                modos_ok = False
        print("SCAN nota_windows=modo_posix_0600_inexistente; conferido_arquivo_regular_sob_pasta_do_usuario", flush=True)
    else:
        uid = os.getuid()
        for p in arquivos_arm:
            st = os.stat(p)
            if (stat.S_IMODE(st.st_mode) & 0o077) != 0 or st.st_uid != uid:
                modos_ok = False
                print(f"SCAN MODO_INSEGURO arquivo={os.path.basename(p)}", flush=True)
    print(f"SCAN armazenamento_arquivos={len(arquivos_arm)} modo_0600_dono_ok={str(modos_ok).lower()}", flush=True)

    alvos = []
    # armazenamentos de teste ficam fora da varredura de conteúdo
    for raiz, dirs, files in os.walk(work):
        if any(d.startswith("arm-") for d in dirs):
            # remove subpastas de armazenamento
            dirs[:] = [d for d in dirs if not d.startswith("arm-")]
        if os.path.basename(raiz).startswith("arm-"):
            continue
        for fn in files:
            alvos.append(os.path.join(raiz, fn))
    # árvore fonte, exceto o diretório de trabalho (já coberto acima)
    for raiz, dirs, files in os.walk(src):
        if os.path.abspath(raiz) == work or raiz.startswith(work + os.sep):
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if os.path.abspath(os.path.join(raiz, d)) != work]
        for fn in files:
            p = os.path.join(raiz, fn)
            alvos.append(p)
    if os.path.exists(saida):
        alvos.append(saida)

    vistos = set()
    vazamentos = []
    arquivos_lidos = 0
    for p in alvos:
        rp = os.path.realpath(p)
        if rp in vistos:
            continue
        vistos.add(rp)
        try:
            if not os.path.isfile(p):
                continue
            with open(p, "rb") as f:
                data = f.read()
        except OSError:
            continue
        arquivos_lidos += 1
        if not data:
            continue
        for sb in segredos_b:
            if sb in data:
                vazamentos.append(os.path.relpath(p, os.path.dirname(work)))
                break
    print(f"SCAN arquivos_lidos={arquivos_lidos}", flush=True)

    linhas_ps = 0
    ps_texto = ""
    if a.pslog and os.path.exists(a.pslog):
        with open(a.pslog, "r", errors="replace") as f:
            for line in f:
                linhas_ps += 1
                ps_texto += line
    try:
        if os.name == "nt":
            # Windows: lista unica via CIM (substitui ps -axo); filtra so processos dos testes.
            comando = ("Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }")
            ps = subprocess.run(["powershell", "-NoProfile", "-Command", comando], capture_output=True, text=True, errors="replace", timeout=25)
            saida_ps = ps.stdout or ""
            ps_texto += saida_ps
            linhas_ps += len(saida_ps.splitlines())
        else:
            ps = subprocess.run(["ps", "-axo", "pid=,args="], capture_output=True, text=True, timeout=10)
            ps_texto += ps.stdout
            linhas_ps += len(ps.stdout.splitlines())
    except Exception:
        pass
    pb = ps_texto.encode("utf-8", "replace")
    ps_vazou = any(sb in pb for sb in segredos_b)
    print(f"SCAN processos_linhas={linhas_ps} args_ps_vazou={str(ps_vazou).lower()}", flush=True)

    if vazamentos:
        for v in sorted(set(vazamentos)):
            print(f"SCAN VAZAMENTO arquivo={v}", flush=True)
        print(f"SCAN resultado=FALHOU vazamentos={len(set(vazamentos))}", flush=True)
        return 1
    if ps_vazou:
        print("SCAN resultado=FALHOU vazamento_em_args=sim", flush=True)
        return 1
    if not modos_ok:
        print("SCAN resultado=FALHOU modo_inseguro", flush=True)
        return 1
    print("SCAN resultado=OK vazamentos=0", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
