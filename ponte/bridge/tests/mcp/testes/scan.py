#!/usr/bin/env python3
"""Varredura de tokens em saidas, logs, fontes e linha de comando (sem imprimir segredos)."""
import argparse
import os
import sys


def arquivos(base, pular_dirs):
    out = []
    for raiz, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in pular_dirs and not d.startswith("prova-run")]
        for fn in files:
            p = os.path.join(raiz, fn)
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            out.append(p)
    return out


def contar(caminho, tokens):
    try:
        with open(caminho, "rb") as f:
            data = f.read()
    except OSError:
        return 0
    n = 0
    for t in tokens:
        if not t:
            continue
        n += data.count(t.encode())
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--saida", required=True)
    ap.add_argument("--pslog", required=True)
    ap.add_argument("--source-root", required=False, default="")
    a = ap.parse_args()
    secrets_dir = os.path.join(a.work, "secrets")
    tokens = []
    if os.path.isdir(secrets_dir):
        for fn in sorted(os.listdir(secrets_dir)):
            p = os.path.join(secrets_dir, fn)
            if os.path.isfile(p):
                try:
                    txt = open(p, "r", errors="replace").read().strip()
                except OSError:
                    continue
                if txt:
                    tokens.append(txt)
    tokens = sorted(set(tokens))
    if not tokens:
        print("SCAN resultado=FALHOU motivo=sem_tokens_para_varrer")
        return 2
    # autoteste do detector
    plant = os.path.join(a.work, "plant-scan.txt")
    with open(plant, "w") as f:
        f.write("prefixo " + tokens[0] + " sufixo\n")
    detectou = contar(plant, [tokens[0]]) > 0
    try:
        os.remove(plant)
    except OSError:
        pass
    if not detectou:
        print("SCAN resultado=FALHOU motivo=detector_nao_detectou")
        return 2
    alvos = [a.saida, a.pslog]
    for p in arquivos(a.work, {"secrets"}):
        pn = p.replace("\\", "/")
        if os.path.basename(p) in ("t3.log",) or "/t3/base/" in pn or "/t3/home/" in pn or "/t3/tmp/" in pn:
            continue
        if p not in alvos:
            alvos.append(p)
    if os.name == "nt":
        # Windows: sem amostrador continuo de ps; uma foto CIM dos processos entra na varredura.
        import subprocess
        try:
            comando = "Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }"
            r = subprocess.run(["powershell", "-NoProfile", "-Command", comando],
                               capture_output=True, text=True, errors="replace", timeout=40)
            snap = os.path.join(a.work, "cim-processos.txt")
            with open(snap, "w", encoding="utf-8") as f:
                f.write(r.stdout or "")
            alvos.append(snap)
        except Exception:
            pass
    vistos = set()
    total_bytes = 0
    vazamentos = 0
    for p in alvos:
        rp = os.path.realpath(p)
        if rp in vistos:
            continue
        vistos.add(rp)
        try:
            total_bytes += os.path.getsize(p)
        except OSError:
            pass
        n = contar(p, tokens)
        if n > 0:
            vazamentos += n
            print(f"SCAN VAZAMENTO arquivo={os.path.basename(p)} ocorrencias={n}")
    print(f"SCAN resultado={'OK' if vazamentos == 0 else 'FALHOU'} arquivos={len(vistos)} bytes={total_bytes} tokens={len(tokens)} ocorrencias={vazamentos} autoteste=ok")
    return 0 if vazamentos == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
