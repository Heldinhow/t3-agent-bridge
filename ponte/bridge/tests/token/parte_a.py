#!/usr/bin/env python3
"""Parte A: prova 1 (login/emissão/renovação dos dois tokens) e prova 5 (status)."""
import argparse
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prova", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--t3iso", required=True)
    ap.add_argument("--aprovar", required=True)
    ap.add_argument("--port", type=int, default=49200)
    a = ap.parse_args()

    cont = c.Contador("A")
    base_url = f"http://127.0.0.1:{a.port}"
    base_dir = os.path.join(a.work, "base-A")
    arm = os.path.join(a.work, "arm-A")
    logs = os.path.join(a.work, "logs")
    os.makedirs(logs, exist_ok=True)
    os.makedirs(arm, exist_ok=True)
    os.chmod(arm, 0o700)
    wrapper = c.criar_wrapper(os.path.join(arm, "cli-A"), a.t3iso, base_dir)
    t3 = None
    try:
        t3 = c.iniciar_t3(a.t3iso, base_dir, a.port, os.path.join(logs, "t3-A.log"))
        cont.check("A: T3 isolado pronto (/mcp 401)", c.esperar_t3(a.port))
        cont.check("A: CLI enxerga o T3", c.esperar_cli(a.t3iso, base_dir))

        mcp_path = os.path.join(arm, f"armazem-{ 'mcp-read' }.json")
        op_path = os.path.join(arm, f"armazem-{ 't3-operate' }.json")
        mcp_old = os.path.join(arm, "anterior-mcp-read.json")
        op_old = os.path.join(arm, "anterior-t3-operate.json")

        # 1. login MCP
        log = os.path.join(logs, "A-login-mcp.out")
        rc, saida, ap_rc, ap_out = c.executar_com_aprovacao(
            a.prova,
            ["login", "--base", base_url, "--out", mcp_path, "--inv-dir", arm,
             "--timeout-ms", "15000"],
            log, a.aprovar, a.t3iso, base_dir, base_url,
        )
        cont.check("A: login MCP rc=0", rc == 0, f"rc={rc}")
        cont.check("A: login MCP imprimiu LOGIN_OK scope=orchestration:read",
                   "LOGIN_OK scope=orchestration:read" in saida)
        ok_modo = os.path.exists(mcp_path) and os.path.getsize(mcp_path) > 0
        if not c.WIN:
            ok_modo = ok_modo and (os.stat(mcp_path).st_mode & 0o777) == 0o600
        cont.check("A: login MCP gravou arquivo 0600",
                   ok_modo)
        v, _ = c.verificar_arquivo(a.prova, mcp_path)
        cont.check("A: token MCP novo aceito no /mcp", v == "Accepted", v)
        vw, _ = c.verificar_ws_arquivo(a.prova, mcp_path)
        cont.check("A: token de leitura recusado no WebSocket", vw == "Rejected", vw)
        ok_show, show_out = c.mostrar_arquivo(a.prova, mcp_path)
        seg_mcp = c.segredo_arquivo(mcp_path)
        cont.check("A: Show/JSON do token MCP imprimem <oculto> e nao o segredo",
                   ok_show and "<oculto>" in show_out and seg_mcp not in show_out)

        # 2. emissão do token de operação
        cfg = ["--cli", wrapper, "--base", base_url, "--home", os.path.join(base_dir, "home"),
               "--t3-home", os.path.join(base_dir, "base"), "--tmp", os.path.join(base_dir, "tmp")]
        r = c.rodar_prova(a.prova, ["issue-operate"] + cfg + ["--estado-dir", arm, "--inv-dir", arm])
        cont.check("A: issue_operate rc=0", r.returncode == 0, c.texto(r)[:200])
        out_i = c.texto(r)
        seg_op = c.segredo_arquivo(op_path)
        cont.check("A: issue_operate imprime <oculto> e nao o segredo",
                   "<oculto>" in out_i and seg_op not in out_i)
        v, _ = c.verificar_arquivo(a.prova, op_path)
        cont.check("A: token de operacao aceito (WebSocket)", v == "Accepted", v)
        lw, lw_out = c.ler_ws_arquivo(a.prova, op_path)
        cont.check("A: leitura real no /ws com token de operacao", lw, lw_out[:120])
        ids, _ = c.sessoes(a.prova, cfg)
        cont.check("A: uma sessao ponte-blood ativa apos emissao", len(ids) == 1, str(ids))
        sid_op = c.sessao_arquivo(op_path)
        cont.check("A: id da sessao no registro confere com a lista", ids == [sid_op])

        # 3. renovação do MCP
        log2 = os.path.join(logs, "A-renew-mcp.out")
        rc, saida2, ap_rc2, ap_out2 = c.executar_com_aprovacao(
            a.prova,
            ["renew-mcp", "--base", base_url, "--estado-dir", arm,
             "--timeout-ms", "15000"],
            log2, a.aprovar, a.t3iso, base_dir, base_url,
        )
        cont.check("A: renew_mcp rc=0", rc == 0, f"rc={rc}")
        cont.check("A: renew_mcp revogou o antigo", "revogacao=revoked" in saida2, saida2[-200:])
        v_old, _ = c.verificar_arquivo(a.prova, mcp_old)
        v_new, _ = c.verificar_arquivo(a.prova, mcp_path)
        cont.check("A: token MCP antigo recusado no /mcp", v_old == "Rejected", v_old)
        cont.check("A: token MCP novo aceito no /mcp", v_new == "Accepted", v_new)
        seg_mcp_old = c.segredo_arquivo(mcp_old)
        seg_mcp_new = c.segredo_arquivo(mcp_path)
        cont.check("A: segredos MCP antigo e novo sao distintos", seg_mcp_old != seg_mcp_new)

        # 4. renovação do token de operação
        r = c.rodar_prova(a.prova, ["renew-operate"] + cfg + ["--estado-dir", arm])
        saida3 = c.texto(r)
        cont.check("A: renew_operate rc=0", r.returncode == 0, saida3[:200])
        cont.check("A: renew_operate revogou o antigo", "revogacao=revoked" in saida3, saida3[:200])
        lw_old, _ = c.ler_ws_arquivo(a.prova, op_old)
        lw_new, _ = c.ler_ws_arquivo(a.prova, op_path)
        cont.check("A: token de operacao antigo recusado no /ws", not lw_old)
        cont.check("A: token de operacao novo aceito no /ws", lw_new)
        v_old_op, _ = c.verificar_arquivo(a.prova, op_old)
        v_new_op, _ = c.verificar_arquivo(a.prova, op_path)
        cont.check("A: verify do antigo de operacao = Rejected", v_old_op == "Rejected", v_old_op)
        cont.check("A: verify do novo de operacao = Accepted", v_new_op == "Accepted", v_new_op)
        ids, _ = c.sessoes(a.prova, cfg)
        sid_new = c.sessao_arquivo(op_path)
        cont.check("A: apenas a sessao nova de operacao segue ativa", ids == [sid_new], str(ids))
        cont.check("A: segredo de operacao novo diferente do antigo",
                   c.segredo_arquivo(op_old) != c.segredo_arquivo(op_path))

        # 5. status em relógio simulado nos limites
        r = c.rodar_prova(a.prova, ["status-limites"])
        linha = c.texto(r).strip()
        esperado = ("STATUS exato_7d=ExpiresSoon 1ms_antes=Valid 1ms_depois=ExpiresSoon "
                    "expirado=Expired passado=Expired")
        cont.check("A: status nos limites (7d, 1ms antes/depois, expirado)", linha == esperado, linha)
        print(f"SAIDA_STATUS {linha}", flush=True)
    finally:
        c.parar_t3(t3)
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
