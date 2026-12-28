#!/usr/bin/env python3
"""Varredura da prova de events: tokens sinteticos em saidas/logs e nomes/caminhos
pessoais ou de canais reais nas fontes do modulo e das provas (sem imprimir segredos)."""
import argparse
import os
import subprocess
import sys


def arquivos(base, pular_dirs):
    out = []
    for raiz, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in pular_dirs and not d.startswith("prova-run")]
        for fn in files:
            p = os.path.join(raiz, fn)
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            if fn.endswith((".exe", ".pdb", ".pyc")):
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


# Sem nomes no codigo: pasta pessoal de quem roda, caminhos genericos e, se quiser,
# termos extras em PONTE_TERMOS_PROIBIDOS (separados por virgula).
PROIBIDOS_FONTE = ["c:/users/", "c:\\users\\", "/users/", ".t3/", ".t3\\",
                   os.path.expanduser("~").lower(), os.path.expanduser("~").replace("\\", "/").lower()]
PROIBIDOS_FONTE += [t.strip().lower() for t in os.environ.get("PONTE_TERMOS_PROIBIDOS", "").split(",") if t.strip()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--saida", required=True)
    ap.add_argument("--source-root", default="")
    ap.add_argument("--source-root2", default="")
    ap.add_argument("--lib-root", default="")
    ap.add_argument("--pslog", default="")
    a = ap.parse_args()
    tokens = []
    if os.path.isdir(a.work):
        for raiz, dirs, files in os.walk(a.work):
            for fn in sorted(files):
                p = os.path.join(raiz, fn)
                if not (fn.endswith(".input") or fn.endswith(".totp") or raiz.rstrip("\\/").endswith("secrets")):
                    continue
                if os.path.islink(p) or not os.path.isfile(p):
                    continue
                try:
                    txt = open(p, "r", errors="replace").read().strip()
                except OSError:
                    continue
                if txt and len(txt) <= 256:
                    tokens.append(txt)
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
    if a.pslog and os.path.isfile(a.pslog):
        alvos.append(a.pslog)
    for p in arquivos(a.work, {"secrets"}):
        pn = p.replace("\\", "/")
        if "/b/t3/base/" in pn or "/b/t3/home/" in pn or "/b/t3/tmp/" in pn or os.path.basename(p) in ("t3.log", "t3-restart.log", "t3-restart2.log"):
            continue
        if p not in alvos:
            alvos.append(p)
    if os.name == "nt":
        try:
            comando = "Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }"
            r = subprocess.run(["powershell", "-NoProfile", "-Command", comando], capture_output=True, text=True, errors="replace", timeout=40)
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
    # fontes: nomes pessoais, caminhos pessoais e canais reais
    fontes = []
    if a.source_root:
        fontes += arquivos(a.source_root, {"prova-run", "__pycache__"})
    if a.source_root2:
        fontes += arquivos(a.source_root2, {"prova-run", "__pycache__"})
    if a.lib_root:
        fontes += arquivos(a.lib_root, {"prova-run", "__pycache__"})
    achados = 0
    for p in fontes:
        if os.path.basename(p) == "scan.py":
            continue  # o proprio detector contem a lista de termos proibidos
        try:
            txt = open(p, "r", encoding="utf-8", errors="replace").read().lower()
        except OSError:
            continue
        for termo in PROIBIDOS_FONTE:
            if termo in txt:
                achados += 1
                print(f"SCAN_FONTE proibido arquivo={os.path.basename(p)} termo={termo!r}")
    print(f"SCAN_FONTE arquivos={len(fontes)} proibidos={achados} resultado={'OK' if achados == 0 else 'FALHOU'}")
    return 0 if (vazamentos == 0 and achados == 0) else 1


if __name__ == "__main__":
    sys.exit(main())
