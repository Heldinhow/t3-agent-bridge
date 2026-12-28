#!/usr/bin/env python3
"""Varredura: tokens sinteticos/reais da prova nao aparecem na saida; fontes sem caminho pessoal."""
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
            if fn.endswith((".exe", ".pdb", ".pyc", ".sqlite", ".sqlite-wal", ".sqlite-shm")):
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
    ap.add_argument("--source-root", action="append", default=[])
    a = ap.parse_args()
    tokens = []
    token_paths = set()
    for raiz, dirs, files in os.walk(a.work):
        dirs[:] = [d for d in dirs if d not in ("__pycache__",)]
        for fn in files:
            if "token" in fn.lower() or fn.lower().startswith("tok"):
                p = os.path.join(raiz, fn)
                try:
                    if os.path.getsize(p) <= 20000:
                        token_paths.add(os.path.realpath(p))
                        txt = open(p, "r", errors="replace").read().strip()
                        for line in txt.splitlines():
                            line = line.strip()
                            if line:
                                tokens.append(line)
                except OSError:
                    pass
    tokens = sorted(set(tokens))
    if not tokens:
        print("SCAN resultado=FALHOU motivo=sem_tokens_para_varrer")
        return 2
    plant = os.path.join(a.work, "plant-scan.txt")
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
        pn = p.replace("\\", "/")
        if "/t3/base/" in pn or "/g/t3/" in pn or os.path.basename(p) in ("agente.log",):
            continue
        if p not in alvos:
            alvos.append(p)
    vistos = set()
    total_bytes = 0
    vazamentos = 0
    for p in alvos:
        rp = os.path.realpath(p)
        if rp in vistos or rp in token_paths:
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
    proibidos = ["c:/users/", "c:\\users\\", "/users/", ".t3/", ".t3\\",
                 os.path.expanduser("~").lower(), os.path.expanduser("~").replace("\\", "/").lower()]
    fontes = []
    for base in a.source_root:
        fontes += arquivos(base, {"prova-run", "__pycache__"})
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
