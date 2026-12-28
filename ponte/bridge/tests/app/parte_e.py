#!/usr/bin/env python3
"""Parte E: órfãs — nenhuma, uma, falha de listagem, sem registro salvo."""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--t3iso", required=True)
    ap.add_argument("--port", type=int, default=49213)
    a = ap.parse_args()
    os.umask(0o077)
    work = a.work
    logs = os.path.join(work, "logs")
    w = os.path.join(work, "e")
    os.makedirs(w, exist_ok=True)
    cont = c.Contador("E")
    port = a.port
    base_dir = os.path.join(w, "t3base")
    root = os.path.join(w, "raiz")
    home = os.path.join(w, "home")
    tmp = os.path.join(w, "tmp")
    for d in (home, tmp):
        os.makedirs(d, exist_ok=True)
    c.preparar_pasta_privada(root, a.base)
    cli = c.criar_wrapper(os.path.join(w, "cli"), a.t3iso, base_dir)
    c.criar_config(root, port, cli)
    db = os.path.join(root, "ponte.sqlite")
    nome = "orphantest"
    args = c.args_base(root, home, base_dir, tmp, nome)
    base = a.base
    t3 = None
    try:
        t3 = c.iniciar_t3(a.t3iso, base_dir, port, os.path.join(logs, "e-t3.log"))
        cont.check("T3 isolado pronto", c.esperar_t3(port))
        cont.check("CLI enxerga o T3", c.esperar_cli(a.t3iso, base_dir))
        cont.check("criar banco", c.rodar([base, "create", root], log_dir=logs, rotulo="e-create").returncode == 0)

        r = c.rodar([base, "start"] + args, log_dir=logs, rotulo="e-sem-registro")
        st, ids = c.parse_orphans(c.texto(r))
        cont.check("sem registro salvo é distinto de lista vazia",
                   r.returncode == 0 and st == "no_saved_record" and ids == [], c.texto(r))

        r = c.rodar([base, "issue-operate"] + args, log_dir=logs, rotulo="e-issue")
        cont.check("emissão operação inicial", r.returncode == 0 and "SAVE_OK kind=operate" in r.stdout, c.texto(r))
        salva = c.sessao_arquivo_db(db).get("t3-operate")
        r = c.rodar([base, "start"] + args, log_dir=logs, rotulo="e-nenhuma")
        st, ids = c.parse_orphans(c.texto(r))
        cont.check("nenhuma órfã: lista obtida com zero",
                   r.returncode == 0 and st == "listed" and ids == [], c.texto(r))

        cont.check("emissão de sessão extra com o mesmo nome",
                   c.emitir_sessao_extra(a.t3iso, base_dir, nome))
        ativos = c.sessoes_ativas(a.t3iso, base_dir, nome) or []
        extras = [x for x in ativos if x != salva]
        cont.check("T3 tem a salva e uma extra", len(extras) == 1 and salva in ativos, str(ativos))
        r = c.rodar([base, "start"] + args, log_dir=logs, rotulo="e-uma")
        st, ids = c.parse_orphans(c.texto(r))
        cont.check("uma órfã: lista obtida com o id da extra",
                   r.returncode == 0 and st == "listed" and ids == extras, f"st={st} ids={ids} extras={extras}")

        falha = c.criar_falha_cli(os.path.join(w, "cli-falha"))
        c.criar_config(root, port, falha)
        r = c.rodar([base, "start"] + args, log_dir=logs, rotulo="e-list-falha")
        st, ids = c.parse_orphans(c.texto(r))
        cont.check("falha de listagem é distinta de nenhuma e de sem registro",
                   r.returncode == 0 and st == "list_failed" and ids == [], c.texto(r))
    finally:
        c.parar_t3(t3)
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
