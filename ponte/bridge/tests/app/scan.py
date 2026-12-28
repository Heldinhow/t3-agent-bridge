#!/usr/bin/env python3
"""Varredura final: nenhum token conhecido aparece em saídas, logs e erros."""
import argparse
import glob
import os
import sys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    segredos = set()
    for inv in sorted(glob.glob(os.path.join(a.work, "inv-*-segredos.txt"))):
        try:
            os.chmod(inv, 0o600)
            for line in open(inv, "r", errors="replace"):
                v = line.strip()
                if v:
                    segredos.add(v)
        except OSError:
            pass
    alvos = []
    logs = os.path.join(a.work, "logs")
    if os.path.isdir(logs):
        for base_dir, _, nomes in os.walk(logs):
            for nome in nomes:
                alvos.append(os.path.join(base_dir, nome))
    alvos.extend(sorted(glob.glob(os.path.join(a.work, "out-*.txt"))))
    if a.out and os.path.exists(a.out):
        alvos.append(a.out)
    ocorrencias = 0
    arquivos_lidos = 0
    bytes_lidos = 0
    for p in alvos:
        try:
            dados = open(p, "rb").read()
        except OSError:
            continue
        arquivos_lidos += 1
        bytes_lidos += len(dados)
        for v in segredos:
            if v.encode() in dados:
                print(f"VAZAMENTO em {os.path.relpath(p, os.path.dirname(a.work))}")
                ocorrencias += 1
    print(f"SCAN_FINAL arquivos={arquivos_lidos} bytes={bytes_lidos} segredos={len(segredos)} ocorrencias={ocorrencias} resultado={'OK' if ocorrencias == 0 else 'FALHOU'}", flush=True)
    return 0 if ocorrencias == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
