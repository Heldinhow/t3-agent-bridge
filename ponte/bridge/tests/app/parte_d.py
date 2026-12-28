#!/usr/bin/env python3
"""Parte D: falha injetada no salvar nos três casos (não gravou, gravou e devolveu
erro, ilegível); o token salvo continua funcionando nos três."""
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
    ap.add_argument("--port", type=int, default=49212)
    a = ap.parse_args()
    os.umask(0o077)
    work = a.work
    logs = os.path.join(work, "logs")
    w = os.path.join(work, "d")
    os.makedirs(w, exist_ok=True)
    cont = c.Contador("D")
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
    nome = "faulttest"
    args = c.args_base(root, home, base_dir, tmp, nome)
    base = a.base
    t3 = None

    def sessao(nome_token):
        return c.sessao_arquivo_db(db).get(nome_token)

    def verificar_salvo():
        r = c.rodar([base, "verify-stored"] + args, log_dir=logs, rotulo="d-verify")
        s = c.texto(r)
        return r.returncode == 0 and "VERIFY mcp=Accepted operate=Accepted operate_ws=ok" in s, s

    try:
        t3 = c.iniciar_t3(a.t3iso, base_dir, port, os.path.join(logs, "d-t3.log"))
        cont.check("T3 isolado pronto", c.esperar_t3(port))
        cont.check("CLI enxerga o T3", c.esperar_cli(a.t3iso, base_dir))
        cont.check("criar banco", c.rodar([base, "create", root], log_dir=logs, rotulo="d-create").returncode == 0)
        rc, saida, apr, _ = c.executar_com_aprovacao(
            base, ["login-mcp"] + args, os.path.join(logs, "d-login-mcp.log"),
            a.aprovar, a.t3iso, base_dir, base_url)
        cont.check("login MCP inicial", rc == 0 and "SAVE_OK kind=mcp" in saida, f"rc={rc} apr={apr}")
        r = c.rodar([base, "issue-operate"] + args, log_dir=logs, rotulo="d-issue")
        cont.check("emissão operação inicial", r.returncode == 0 and "SAVE_OK kind=operate" in r.stdout, c.texto(r))
        c.inventariar(work, db, "d")

        casos = ["not-written", "written-then-error", "unreadable"]
        for caso in casos:
            # --- operate ---
            antes = c.tokens_db(db)["t3-operate"]
            sid_antes = sessao("t3-operate")
            r = c.rodar([base, "renew-operate"] + args + ["--save-fault", caso],
                        log_dir=logs, rotulo=f"d-operate-{caso}")
            s = c.texto(r)
            c.inventariar(work, db, "d")
            depois = c.tokens_db(db)["t3-operate"]
            ativos = sorted(c.sessoes_ativas(a.t3iso, base_dir, nome) or [])
            if caso == "not-written":
                cont.check("operate not-written retorna erro", r.returncode != 0 and "kind=token_error" in s, s)
                cont.check("operate not-written mantém token antigo no banco", depois[0] == antes[0])
                cont.check("operate not-written revoga a sessão nova (só a salva ativa)", ativos == [sid_antes], str(ativos))
            elif caso == "written-then-error":
                cont.check("operate written-then-error relê novo e trata como sucesso",
                           r.returncode == 0 and "RENEW_OK kind=operate" in s, s)
                cont.check("operate written-then-error gravou o token novo", depois[0] != antes[0])
                cont.check("operate written-then-error revogou a sessão antiga (só a nova ativa)",
                           ativos == [sessao("t3-operate")] and sid_antes not in ativos, str(ativos))
            else:
                cont.check("operate unreadable devolve erro incerto",
                           r.returncode != 0 and "kind=storage_uncertain" in s
                           and "incerto" in s and "nenhum token revogado" in s, s)
                cont.check("operate unreadable não gravou (antigo intacto)", depois[0] == antes[0])
                cont.check("operate unreadable não revogou nenhum dos dois tokens",
                           sid_antes in ativos and len(ativos) == 2, str(ativos))
            ok_salvo, s_salvo = verificar_salvo()
            cont.check(f"operate {caso} token salvo continua funcionando", ok_salvo, s_salvo[-300:])
            if caso == "unreadable":
                # limpa a sessão nova que ficou órfã após o incerto
                salva = sessao("t3-operate")
                for sid in (c.sessoes_ativas(a.t3iso, base_dir, nome) or []):
                    if sid != salva:
                        c.revogar_sessao(a.t3iso, base_dir, sid)
                cont.check("operate unreadable: órfã removida na limpeza", salva in (c.sessoes_ativas(a.t3iso, base_dir, nome) or []))

            # --- mcp ---
            antes_m = c.tokens_db(db)["mcp-read"]
            rc, saida, apr, _ = c.executar_com_aprovacao(
                base, ["renew-mcp"] + args + ["--save-fault", caso],
                os.path.join(logs, f"d-mcp-{caso}.log"), a.aprovar, a.t3iso, base_dir, base_url)
            c.inventariar(work, db, "d")
            depois_m = c.tokens_db(db)["mcp-read"]
            if caso == "not-written":
                cont.check("mcp not-written retorna erro de armazenamento",
                           rc != 0 and "kind=token_error" in saida and "credencial nova revogada" in saida, saida[-300:])
                cont.check("mcp not-written mantém token antigo no banco", depois_m[0] == antes_m[0])
            elif caso == "written-then-error":
                cont.check("mcp written-then-error relê novo e trata como sucesso",
                           rc == 0 and "RENEW_OK kind=mcp" in saida, saida[-300:])
                cont.check("mcp written-then-error gravou o token novo", depois_m[0] != antes_m[0])
            else:
                cont.check("mcp unreadable devolve erro incerto sem revogar",
                           rc != 0 and "kind=storage_uncertain" in saida
                           and "incerto" in saida and "nenhum token revogado" in saida
                           and "credencial nova revogada" not in saida, saida[-300:])
                cont.check("mcp unreadable não gravou (antigo intacto)", depois_m[0] == antes_m[0])
            ok_salvo, s_salvo = verificar_salvo()
            cont.check(f"mcp {caso} token salvo continua funcionando", ok_salvo, s_salvo[-300:])
    finally:
        c.parar_t3(t3)
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
