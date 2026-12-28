#!/usr/bin/env python3
"""Varredura da prova de outbox: segredos sinteticos em saida/logs/CIM e nomes ou
caminhos pessoais nas fontes do modulo e das provas. Nunca imprime segredos."""
import argparse
import os
import subprocess
import sys


def arquivos(base, pular_dirs):
    out = []
    for raiz, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in pular_dirs and not d.startswith("prova-run")
                   and d != "__pycache__" and d != "secrets"]
        for fn in files:
            p = os.path.join(raiz, fn)
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            if fn.endswith((".exe", ".pdb", ".pyc", ".sqlite", ".sqlite-wal", ".sqlite-shm", ".sqlite-journal")):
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
        if t:
            n += data.count(t.encode("utf-8"))
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--saida", required=True)
    ap.add_argument("--source-root", default="")
    ap.add_argument("--lib1", default="")
    ap.add_argument("--lib2", default="")
    a = ap.parse_args()
    # tokens: arquivos *.output dentro de qualquer pasta secrets (raiz/secrets e work/secrets)
    tokens = []
    for raiz, dirs, files in os.walk(a.work):
        if os.path.basename(raiz) != "secrets":
            continue
        for fn in files:
            if not fn.endswith(".output"):
                continue
            p = os.path.join(raiz, fn)
            try:
                txt = open(p, "r", encoding="utf-8", errors="replace").read().strip()
            except OSError:
                continue
            if txt:
                tokens.append(txt)
    tokens = sorted(set(tokens))
    if not tokens:
        print("SCAN resultado=FALHOU motivo=sem_tokens_para_varrer")
        return 2
    plant = os.path.join(a.work, "secrets", "plant-scan.txt")
    with open(plant, "w", encoding="utf-8") as f:
        f.write("prefixo " + tokens[0] + " sufixo\n")
    detectou = contar(plant, [tokens[0]]) > 0
    try:
        os.remove(plant)
    except OSError:
        pass
    if not detectou:
        print("SCAN resultado=FALHOU motivo=detector_nao_detectou")
        return 2
    alvos = [a.saida]
    for p in arquivos(a.work, {"secrets"}):
        if p not in alvos:
            alvos.append(p)
    if os.name == "nt":
        try:
            comando = "Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }"
            r = subprocess.run(["powershell", "-NoProfile", "-Command", comando],
                               capture_output=True, text=True, errors="replace", timeout=40)
            snap = os.path.join(a.work, "secrets", "cim-processos.txt")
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
    # fontes: caminhos/nomes pessoais
    proibidos = ["c:/users/", "c:\\users\\", "/users/", ".t3/", ".t3\\",
                 os.path.expanduser("~").lower(), os.path.expanduser("~").replace("\\", "/").lower()]
    proibidos += [t.strip().lower() for t in os.environ.get("PONTE_TERMOS_PROIBIDOS", "").split(",") if t.strip()]
    fontes = []
    if a.source_root:
        fontes += arquivos(a.source_root, {"prova-run", "__pycache__", "secrets"})
    for lib in (a.lib1, a.lib2):
        if lib:
            fontes += arquivos(lib, {"prova-run", "__pycache__", "secrets"})
    achados = 0
    for p in fontes:
        if os.path.basename(p) == "scan.py":
            continue
        try:
            txt = open(p, "r", encoding="utf-8", errors="replace").read().lower()
        except OSError:
            continue
        for termo in proibidos:
            if termo and termo in txt:
                achados += 1
                print(f"SCAN_FONTE proibido arquivo={os.path.basename(p)} termo={termo!r}")
    print(f"SCAN_FONTE arquivos={len(fontes)} proibidos={achados} resultado={'OK' if achados == 0 else 'FALHOU'}")
    return 0 if (vazamentos == 0 and achados == 0) else 1


if __name__ == "__main__":
    sys.exit(main())
