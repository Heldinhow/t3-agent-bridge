#!/usr/bin/env python3
"""Parte F: varredura de saídas, logs e erros — nenhum token aparece."""
import argparse
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--work", required=True)
    a = ap.parse_args()
    os.umask(0o077)
    work = a.work
    logs = os.path.join(work, "logs")
    w = os.path.join(work, "f")
    os.makedirs(w, exist_ok=True)
    cont = c.Contador("F")
    root = os.path.join(w, "raiz")
    home = os.path.join(w, "home")
    tmp = os.path.join(w, "tmp")
    for d in (home, tmp):
        os.makedirs(d, exist_ok=True)
    c.preparar_pasta_privada(root, a.base)
    cli = c.criar_falha_cli(os.path.join(w, "cli-falha"))
    c.criar_config(root, 49290, cli)
    db = os.path.join(root, "ponte.sqlite")
    base = a.base
    r = c.rodar([base, "create", root], log_dir=logs, rotulo="f-create")
    cont.check("banco de teste criado", r.returncode == 0)

    seg_mcp = "SEGREDO-MCP-f1a2b3c4d5e6"
    seg_op = "SEGREDO-OP-f6e5d4c3b2a1"
    con = sqlite3.connect(db)
    try:
        con.execute(
            "INSERT INTO tokens(nome, valor, escopo, emitido_em, expira_em, sessao_id, issuer, criado_em, atualizado_em) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            ("mcp-read", seg_mcp, "orchestration:read", 1, 10**15, "",
             "http://127.0.0.1:49290", 1, 1))
        con.execute(
            "INSERT INTO tokens(nome, valor, escopo, emitido_em, expira_em, sessao_id, issuer, criado_em, atualizado_em) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            ("t3-operate", seg_op, "orchestration:read orchestration:operate", 1, 10**15, "",
             "http://127.0.0.1:49290", 1, 1))
        con.commit()
    finally:
        con.close()
    for suf in ("", "-wal", "-shm"):
        p = db + suf
        if os.path.exists(p):
            os.chmod(p, 0o600)

    args = c.args_base(root, home, os.path.join(w, "t3base"), tmp, "alpha", timeout=5000)
    c.rodar([base, "start"] + args, log_dir=logs, rotulo="f-start")
    c.rodar([base, "renew-operate"] + args, log_dir=logs, rotulo="f-renew-op")
    c.rodar([base, "renew-mcp"] + args, log_dir=logs, rotulo="f-renew-mcp")
    c.rodar([base, "login-mcp"] + args, log_dir=logs, rotulo="f-login-mcp")
    c.rodar([base, "create", root], log_dir=logs, rotulo="f-create-existente")
    # erros de configuração e banco
    with open(os.path.join(root, "config.json"), "w") as f:
        f.write("{invalido")
    os.chmod(os.path.join(root, "config.json"), 0o600)
    c.rodar([base, "start"] + args, log_dir=logs, rotulo="f-config-invalida")
    with open(os.path.join(root, "config.json"), "w") as f:
        f.write('{"t3":{"address":"http://127.0.0.1:1"},"paths":{"command_folder":"%s","t3_cli":"%s"}}'
                % (os.path.join(w, "command_folder"), cli))
    os.chmod(os.path.join(root, "config.json"), 0o600)
    c.rodar([base, "start"] + args, log_dir=logs, rotulo="f-config-curta")

    # varredura dos próprios logs/saídas (os demais logs são varridos no fim do provar.sh)
    achados = []
    arquivos = 0
    for base_dir, _, nomes in os.walk(logs):
        for nome in nomes:
            if not nome.startswith("f-"):
                continue
            p = os.path.join(base_dir, nome)
            arquivos += 1
            try:
                dados = open(p, "rb").read()
            except OSError:
                continue
            if seg_mcp.encode() in dados or seg_op.encode() in dados:
                achados.append(nome)
    cont.check("nenhuma saída/log/erro contém os tokens plantados",
               len(achados) == 0 and arquivos >= 8, f"arquivos={arquivos} achados={achados}")
    print(f"SCAN_PARCIAL arquivos={arquivos} segredos=2 ocorrencias={len(achados)}", flush=True)
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
