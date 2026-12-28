#!/usr/bin/env python3
"""Conta processos remanescentes dos testes no Windows (substitui ps -axo | grep).

Recebe --work, --t3iso e --prova e imprime as mesmas linhas do provar.sh POSIX.
Ignora o proprio processo. Nao mata nada; so le a lista via CIM.
"""
import argparse
import os
import subprocess
import sys


def listar():
    comando = "Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }"
    r = subprocess.run(["powershell", "-NoProfile", "-Command", comando],
                       capture_output=True, text=True, errors="replace", timeout=40)
    linhas = []
    for ln in (r.stdout or "").splitlines():
        if "\t" not in ln:
            continue
        pid_s, cmd = ln.split("\t", 1)
        try:
            pid = int(pid_s.strip())
        except ValueError:
            continue
        linhas.append((pid, cmd or ""))
    return linhas


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--t3iso", required=True)
    ap.add_argument("--prova", required=True)
    a = ap.parse_args()
    eu = os.getpid()
    procs = [(pid, cmd) for pid, cmd in listar() if pid != eu]
    w = a.work.replace("\\", "/")
    t = a.t3iso.replace("\\", "/")
    p = a.prova.replace("\\", "/")
    def norm(s):
        return s.replace("\\", "/")
    vivos = sum(1 for _, cmd in procs if w.lower() in norm(cmd).lower())
    t3 = sum(1 for _, cmd in procs if t.lower() in norm(cmd).lower())
    prova = sum(1 for _, cmd in procs if p.lower() in norm(cmd).lower())
    print(f"processos_com_caminho_de_trabalho={vivos}")
    print(f"processos_t3iso={t3}")
    print(f"processos_prova={prova}")


if __name__ == "__main__":
    main()
