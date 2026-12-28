#!/usr/bin/env python3
"""Parte B: renovar os dois tokens no T3 isolado, reiniciar e usar os tokens do banco;
depois alterar a data para expirado no banco de teste e renovar de novo."""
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
    ap.add_argument("--aprovar", required=True)
    ap.add_argument("--port", type=int, default=49210)
    a = ap.parse_args()
    os.umask(0o077)
    work = a.work
    logs = os.path.join(work, "logs")
    w = os.path.join(work, "b")
    os.makedirs(w, exist_ok=True)
    cont = c.Contador("B")
    port = a.port
    base_url = f"http://127.0.0.1:{port}"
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
    nome = "alpha"
    args = c.args_base(root, home, base_dir, tmp, nome)
    base = a.base
    t3 = None
    try:
        t3 = c.iniciar_t3(a.t3iso, base_dir, port, os.path.join(logs, "b-t3.log"))
        cont.check("T3 isolado pronto", c.esperar_t3(port))
        cont.check("CLI enxerga o T3", c.esperar_cli(a.t3iso, base_dir))
        r = c.rodar([base, "create", root], log_dir=logs, rotulo="b-create")
        cont.check("criar banco", r.returncode == 0 and "CREATE_OK" in r.stdout, c.texto(r))

        rc, saida, apr, _ = c.executar_com_aprovacao(
            base, ["login-mcp"] + args, os.path.join(logs, "b-login-mcp.log"),
            a.aprovar, a.t3iso, base_dir, base_url)
        cont.check("login MCP real grava no banco", rc == 0 and "SAVE_OK kind=mcp" in saida, f"rc={rc} apr={apr}")
        c.inventariar(work, db, "b")

        r = c.rodar([base, "issue-operate"] + args, log_dir=logs, rotulo="b-issue")
        cont.check("emissão operação real grava no banco", r.returncode == 0 and "SAVE_OK kind=operate" in r.stdout, c.texto(r))
        c.inventariar(work, db, "b")
        toks0 = c.tokens_db(db)
        cont.check("banco tem os dois tokens", set(toks0.keys()) == {"mcp-read", "t3-operate"})

        rc, saida, apr, _ = c.executar_com_aprovacao(
            base, ["renew-mcp"] + args, os.path.join(logs, "b-renew-mcp-1.log"),
            a.aprovar, a.t3iso, base_dir, base_url)
        cont.check("renovar MCP de verdade", rc == 0 and "RENEW_OK kind=mcp" in saida and "revocation=revoked" in saida, saida[-300:])
        c.inventariar(work, db, "b")
        r = c.rodar([base, "renew-operate"] + args, log_dir=logs, rotulo="b-renew-op-1")
        cont.check("renovar operação de verdade", r.returncode == 0 and "RENEW_OK kind=operate" in r.stdout and "revocation=revoked" in r.stdout, c.texto(r))
        c.inventariar(work, db, "b")
        toks1 = c.tokens_db(db)
        cont.check("renovações trocaram os dois segredos",
                   toks1["mcp-read"][0] != toks0["mcp-read"][0] and toks1["t3-operate"][0] != toks0["t3-operate"][0])

        r = c.rodar([base, "verify-stored"] + args, log_dir=logs, rotulo="b-verify-1")
        s = c.texto(r)
        cont.check("processo reiniciado usa os tokens lidos do banco",
                   r.returncode == 0 and "VERIFY mcp=Accepted operate=Accepted operate_ws=ok" in s, s)

        # expira os dois tokens no banco de teste
        c.expirar_tokens_db(db, 1)
        r = c.rodar([base, "start"] + args, log_dir=logs, rotulo="b-start-expirado")
        s = c.texto(r)
        cont.check("start lê registro completo mesmo expirado (status Expired)",
                   r.returncode == 0 and "TOKENS mcp=Expired operate=Expired" in s, s)

        rc, saida, apr, _ = c.executar_com_aprovacao(
            base, ["renew-mcp"] + args, os.path.join(logs, "b-renew-mcp-2.log"),
            a.aprovar, a.t3iso, base_dir, base_url)
        cont.check("renovar MCP com token antigo expirado no banco",
                   rc == 0 and "RENEW_OK kind=mcp" in saida, saida[-300:])
        c.inventariar(work, db, "b")
        r = c.rodar([base, "renew-operate"] + args, log_dir=logs, rotulo="b-renew-op-2")
        cont.check("renovar operação com token antigo expirado no banco",
                   r.returncode == 0 and "RENEW_OK kind=operate" in r.stdout, c.texto(r))
        c.inventariar(work, db, "b")
        toks2 = c.tokens_db(db)
        exp2 = {n: v[2] for n, v in toks2.items()}
        cont.check("novos tokens do banco têm data futura", all(e > 10**12 for e in exp2.values()), str(exp2))
        r = c.rodar([base, "verify-stored"] + args, log_dir=logs, rotulo="b-verify-2")
        s = c.texto(r)
        cont.check("tokens renovados após expiração funcionam",
                   r.returncode == 0 and "VERIFY mcp=Accepted operate=Accepted operate_ws=ok" in s, s)
        if c.WIN:
            cont.check("banco e laterais (presentes) com DACL privada",
                       c.arquivo_privado(db) and
                       all(c.arquivo_privado(db + suf) for suf in ("-wal", "-shm", "-journal") if os.path.exists(db + suf)),
                       f"db={c.dacl_aces(db)} wal={c.dacl_aces(db + '-wal') if os.path.exists(db + '-wal') else 'ausente'}")
        else:
            cont.check("banco e laterais em 0600",
                       (os.stat(db).st_mode & 0o777) == 0o600 and
                       all((os.stat(db + suf).st_mode & 0o777) == 0o600 for suf in ("-wal", "-shm") if os.path.exists(db + suf)))
    finally:
        c.parar_t3(t3)
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
