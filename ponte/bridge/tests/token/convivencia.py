#!/usr/bin/env python3
"""Teste de convivência: duas instalações com nomes próprios no mesmo T3, outra ponte
já instalada e o relay original copiado sem alterações."""
import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c

OUTRA = "hell-t3-bridge"   # outra ponte já instalada no T3 isolado
ALFA = "ponte-alfa"
BETA = "ponte-beta"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prova", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--t3iso", required=True)
    ap.add_argument("--port", type=int, default=49203)
    ap.add_argument("--port-F", type=int, default=49204)
    a = ap.parse_args()

    cont = c.Contador("CONV")
    logs = os.path.join(a.work, "logs")
    os.makedirs(logs, exist_ok=True)
    relay = os.environ.get("RELAY_ORIGINAL", "")
    tem_relay = bool(relay) and os.path.isfile(relay) and not c.WIN
    if not tem_relay:
        motivo = "relay original usa O_NOFOLLOW/getuid/st_uid/fsync de diretorio (POSIX), sem equivalente no Windows" if c.WIN else f"relay original ausente (RELAY_ORIGINAL={relay!r})"
        print(f"CONV: C2 PULADO ({motivo}); C1 roda normalmente", flush=True)

    # =================================================================
    # C1. duas instalações (alfa/beta) + outra ponte no mesmo T3
    # =================================================================
    base_url = f"http://127.0.0.1:{a.port}"
    base_dir = os.path.join(a.work, "base-C1")
    arm_a = os.path.join(a.work, "arm-alfa")
    arm_b = os.path.join(a.work, "arm-beta")
    for d in (arm_a, arm_b):
        os.makedirs(d, exist_ok=True)
        os.chmod(d, 0o700)
    cli_real = c.criar_wrapper(os.path.join(a.work, "cli-C1"), a.t3iso, base_dir)
    home = os.path.join(base_dir, "home")
    t3home = os.path.join(base_dir, "base")
    tmp = os.path.join(base_dir, "tmp")
    t3 = None

    def cfg_args(cli, nome, prazo=30000):
        return ["--cli", cli, "--base", base_url, "--home", home,
                "--t3-home", t3home, "--tmp", tmp, "--prazo-ms", str(prazo),
                "--nome-sessao", nome]

    def sess_ids(arm, nome, cli=cli_real):
        # usa o mesmo binário de prova; a lista vem da sessão/config do nome
        ids, _ = c.sessoes(a.prova, cfg_args(cli, nome))
        return ids

    def imprimir_sessoes(rotulo, nome, ids):
        print(f"SESSOES {rotulo} nome={nome} n={len(ids)}", flush=True)
        for sid in sorted(ids):
            print(f"SESSAO {rotulo} id={sid}", flush=True)

    hell_regs = []
    hell_ids = []
    b_mid_regs = []
    b_mid_ids = []
    a_saved_ids = []

    def anotar(tok, regs, ids_):
        cl = c.claims_de_token(tok)
        if isinstance(cl.get("sid"), str):
            ids_.append(cl["sid"])

    def emitir_externa(label, arm_ref, regs, ids_):
        tok = c.emitir_token_cli(a.t3iso, base_dir, label, label)
        if not tok:
            return ""
        c.anexar_segredo(arm_ref, tok)
        p = os.path.join(arm_ref, f"ext-{label}-{len(regs)}.json")
        c.criar_registro_simples(p, tok, base_url)
        regs.append(p)
        anotar(tok, regs, ids_)
        return tok

    def criar_wrapper_cenario(nome_cen, mid_old, mid_other=None, principal=ALFA,
                              criar_beta=False, revoke_fail=False, fail_issue=False):
        t3b = c.t3iso_bash(a.t3iso, base_dir)
        old_cmd = (f'mid=$({t3b} auth session issue '
                   f'--scope orchestration:read --scope orchestration:operate --ttl 90d '
                   f'--label {OUTRA} --subject {OUTRA} --token-only); '
                   f'printf "%s\\n" "$mid" > "{mid_old}"')
        beta_cmd = ""
        if criar_beta:
            beta_cmd = (f'; midb=$({t3b} auth session issue '
                        f'--scope orchestration:read --scope orchestration:operate --ttl 90d '
                        f'--label {BETA} --subject {BETA} --token-only); '
                        f'printf "%s\\n" "$midb" > "{mid_other}"')
        env_exp = c.t3_env_exports()
        lines = [env_exp.rstrip("\n")] if env_exp else []
        lines += [
            'if [ "$1 $2 $3" = "auth session issue" ]; then',
            f'out=$({t3b} "$@"); {old_cmd}{beta_cmd}; printf "%s\\n" "$out"',
            "exit 1" if fail_issue else "exit 0",
            "fi",
        ]
        if revoke_fail:
            lines += ['if [ "$1 $2 $3" = "auth session revoke" ]; then', "exit 2", "fi"]
        lines.append(f'exec {t3b} "$@"')
        return c.criar_cli_script(os.path.join(a.work, f"cli-cen-{principal}-{nome_cen}"), "\n".join(lines) + "\n")

    def ler_tok(path):
        try:
            return open(path).read().strip()
        except OSError:
            return ""

    def verificar_regs(rotulo, regs, ids_esperadas):
        ok = True
        for p in regs:
            lw, _ = c.ler_ws_arquivo(a.prova, p)
            if not lw:
                ok = False
                break
        cont.check(f"CONV: {rotulo}: todas as {len(regs)} sessoes de {ids_esperadas} funcionam",
                   ok and len(regs) == ids_esperadas, f"regs={len(regs)}")
        return ok

    try:
        t3 = c.iniciar_t3(a.t3iso, base_dir, a.port, os.path.join(logs, "t3-C1.log"))
        cont.check("CONV: T3 isolado (porta 49203) pronto", c.esperar_t3(a.port))
        cont.check("CONV: CLI enxerga o T3", c.esperar_cli(a.t3iso, base_dir))

        # outra ponte já instalada: duas sessões pré-existentes
        for i in range(2):
            tok = emitir_externa(OUTRA, arm_a, hell_regs, hell_ids)
            cont.check(f"CONV: outra ponte ja instalada, sessao pre {i}", bool(tok))
        cont.check("CONV: duas sessoes da outra ponte ativas", len(c.sessoes_label(a.t3iso, base_dir, OUTRA) or []) == 2)

        # instalação alfa (ponte-alfa) e beta (ponte-beta)
        ra = c.rodar_prova(a.prova, ["issue-operate"] + cfg_args(cli_real, ALFA)
                           + ["--estado-dir", arm_a, "--inv-dir", arm_a])
        cont.check("CONV: emissao inicial ponte-alfa rc=0", ra.returncode == 0, c.texto(ra)[:120])
        rb = c.rodar_prova(a.prova, ["issue-operate"] + cfg_args(cli_real, BETA)
                           + ["--estado-dir", arm_b, "--inv-dir", arm_b])
        cont.check("CONV: emissao inicial ponte-beta rc=0", rb.returncode == 0, c.texto(rb)[:120])
        op_a = os.path.join(arm_a, "armazem-t3-operate.json")
        old_a = os.path.join(arm_a, "anterior-t3-operate.json")
        op_b = os.path.join(arm_b, "armazem-t3-operate.json")
        old_b = os.path.join(arm_b, "anterior-t3-operate.json")
        sid_a = c.sessao_arquivo(op_a)
        sid_b = c.sessao_arquivo(op_b)
        cla = c.claims_de_token(c.segredo_arquivo(op_a))
        clb = c.claims_de_token(c.segredo_arquivo(op_b))
        cont.check("CONV: claims subject/label sao ponte-alfa e ponte-beta",
                   cla.get("sub") == ALFA and clb.get("sub") == BETA)
        va, _ = c.verificar_arquivo(a.prova, op_a)
        vb, _ = c.verificar_arquivo(a.prova, op_b)
        cont.check("CONV: tokens alfa e beta funcionam", va == "Accepted" and vb == "Accepted", f"{va}/{vb}")
        cont.check("CONV: listas alfa/beta veem so as proprias sessoes",
                   sess_ids(arm_a, ALFA) == [sid_a] and sess_ids(arm_b, BETA) == [sid_b])
        verificar_regs("inicial", hell_regs, 2)

        cenarios = [
            ("sucesso", "ok", False, False),
            ("falha_issue", "erro", False, True),
            ("falha_teste", "erro", False, False),
            ("falha_save", "erro", False, False),
            ("falha_revoke", "ok", True, False),
        ]
        for nome, tipo, revfail, failissue in cenarios:
            mid_old = os.path.join(arm_a, f"mid-old-{nome}.token")
            mid_b = os.path.join(arm_b, f"mid-beta-{nome}.token")
            for p in (mid_old, mid_b):
                if os.path.exists(p):
                    os.remove(p)
            cli_c = criar_wrapper_cenario(nome, mid_old, mid_b, principal=ALFA,
                                          criar_beta=True, revoke_fail=revfail, fail_issue=failissue)
            base_renew = "http://127.0.0.1:49219" if nome == "falha_teste" else base_url
            args = ["renew-operate", "--cli", cli_c, "--base", base_renew,
                    "--home", home, "--t3-home", t3home, "--tmp", tmp,
                    "--estado-dir", arm_a, "--nome-sessao", ALFA]
            if nome == "falha_save":
                args.append("--falha-salvar")
            sid_a_antes = c.sessao_arquivo(op_a)
            r = c.rodar_prova(a.prova, args)
            saida = c.texto(r)
            print(f"SAIDA CONV alfa_{nome}: {saida.strip().splitlines()[0] if saida.strip() else ''}", flush=True)
            # tokens criados no meio (outra ponte e beta)
            tok_old = ler_tok(mid_old)
            cont.check(f"CONV: alfa_{nome}: outra ponte criada no meio", bool(tok_old))
            if tok_old:
                c.anexar_segredo(arm_a, tok_old)
                p = os.path.join(arm_a, f"ext-old-{nome}.json")
                c.criar_registro_simples(p, tok_old, base_url)
                hell_regs.append(p)
                anotar(tok_old, hell_regs, hell_ids)
            tok_b = ler_tok(mid_b)
            cont.check(f"CONV: alfa_{nome}: sessao ponte-beta criada no meio", bool(tok_b))
            if tok_b:
                c.anexar_segredo(arm_b, tok_b)
                p = os.path.join(arm_b, f"ext-beta-mid-{nome}.json")
                c.criar_registro_simples(p, tok_b, base_url)
                b_mid_regs.append(p)
                anotar(tok_b, b_mid_regs, b_mid_ids)
            if nome == "sucesso":
                cont.check("CONV: alfa sucesso renova e revoga a antiga",
                           r.returncode == 0 and "revogacao=revoked" in saida)
                va_new, _ = c.verificar_arquivo(a.prova, op_a)
                va_old, _ = c.verificar_arquivo(a.prova, old_a)
                cont.check("CONV: alfa sucesso novo funciona, antigo falha", va_new == "Accepted" and va_old == "Rejected")
                ids_a = sess_ids(arm_a, ALFA)
                cont.check("CONV: alfa sucesso deixa 1 sessao alfa", ids_a == [c.sessao_arquivo(op_a)])
            elif nome == "falha_revoke":
                cont.check("CONV: alfa falha revoke deixa left_active",
                           r.returncode == 0 and "revogacao=left_active" in saida)
                ids_a = sess_ids(arm_a, ALFA)
                new_a = c.sessao_arquivo(op_a)
                cont.check("CONV: alfa falha revoke mantem antiga e nova",
                           len(ids_a) == 2 and sid_a_antes in ids_a and new_a in ids_a)
                rr = c.rodar_prova(a.prova, ["revogar-orfas"] + cfg_args(cli_real, ALFA) + ["--estado-dir", arm_a])
                rev = [l.split("=", 1)[1].strip() for l in (rr.stdout or "").splitlines() if l.startswith("REVOGADA_ORFA id=")]
                ids_a = sess_ids(arm_a, ALFA)
                cont.check("CONV: revogar_orfas alfa revoga so a antiga alfa e preserva beta/outra",
                           rr.returncode == 0 and rev == [sid_a_antes] and ids_a == [new_a], f"rev={rev} ids={ids_a}")
                va_new, _ = c.verificar_arquivo(a.prova, op_a)
                va_old, _ = c.verificar_arquivo(a.prova, old_a)
                cont.check("CONV: alfa falha revoke novo funciona e antigo foi revogado",
                           va_new == "Accepted" and va_old == "Rejected")
            else:
                cont.check(f"CONV: alfa {nome} mantem antigo e revoga so a nova alfa",
                           r.returncode == 1 and "token antigo mantido" in saida and "sessao nova revogada" in saida,
                           saida[:180])
                ids_a = sess_ids(arm_a, ALFA)
                cont.check(f"CONV: alfa {nome} deixa 1 sessao alfa salva", ids_a == [sid_a_antes])
                va_old, _ = c.verificar_arquivo(a.prova, op_a)
                cont.check(f"CONV: alfa {nome} token alfa salvo funciona", va_old == "Accepted")
            # beta e outra ponte continuam funcionando e fora das listas alfa
            ids_b = sess_ids(arm_b, BETA)
            ids_a = sess_ids(arm_a, ALFA)
            esperado_b = 1 + len(b_mid_regs)
            cont.check(f"CONV: alfa_{nome}: beta tem {esperado_b} sessoes, todas fora da lista alfa",
                       len(ids_b) == esperado_b and set(ids_a).isdisjoint(set(b_mid_ids))
                       and sid_b not in ids_a and set(ids_a).isdisjoint(set(hell_ids)), f"a={ids_a} b={len(ids_b)}")
            regs_b_atuais = [op_b] + b_mid_regs
            verificar_regs(f"alfa_{nome} beta", regs_b_atuais, esperado_b)
            verificar_regs(f"alfa_{nome} outra", hell_regs, len(hell_regs))
            cont.check(f"CONV: alfa_{nome}: token alfa salvo funciona",
                       c.verificar_arquivo(a.prova, op_a)[0] == "Accepted")
            imprimir_sessoes(f"alfa_{nome}", ALFA, ids_a)

        # renovação da beta, com outra ponte criada no meio; alfa intacta
        mid_old_b = os.path.join(arm_b, "mid-old-beta.json.token")
        if os.path.exists(mid_old_b):
            os.remove(mid_old_b)
        cli_b = criar_wrapper_cenario("beta_sucesso", mid_old_b, None, principal=BETA,
                                      criar_beta=False, revoke_fail=False, fail_issue=False)
        sid_b_antes = c.sessao_arquivo(op_b)
        cont.check("CONV: alfa antes da renovacao beta tem 1 sessao",
                   sess_ids(arm_a, ALFA) == [c.sessao_arquivo(op_a)])
        r = c.rodar_prova(a.prova, ["renew-operate", "--cli", cli_b, "--base", base_url,
                                    "--home", home, "--t3-home", t3home, "--tmp", tmp,
                                    "--estado-dir", arm_b, "--nome-sessao", BETA])
        saida = c.texto(r)
        print(f"SAIDA CONV beta_sucesso: {saida.strip().splitlines()[0] if saida.strip() else ''}", flush=True)
        tok_old_b = ler_tok(mid_old_b)
        cont.check("CONV: beta_sucesso: outra ponte criada no meio", bool(tok_old_b))
        if tok_old_b:
            c.anexar_segredo(arm_a, tok_old_b)
            p = os.path.join(arm_a, "ext-old-beta.json")
            c.criar_registro_simples(p, tok_old_b, base_url)
            hell_regs.append(p)
            anotar(tok_old_b, hell_regs, hell_ids)
        cont.check("CONV: beta renova e revoga a antiga beta",
                   r.returncode == 0 and "revogacao=revoked" in saida)
        vb_new, _ = c.verificar_arquivo(a.prova, op_b)
        vb_old, _ = c.verificar_arquivo(a.prova, old_b)
        cont.check("CONV: beta novo funciona, antigo falha", vb_new == "Accepted" and vb_old == "Rejected")
        sid_b_novo = c.sessao_arquivo(op_b)
        ids_b_pos = sess_ids(arm_b, BETA)
        cont.check("CONV: beta renovada nao mexe em alfa",
                   len(ids_b_pos) == 1 + len(b_mid_ids) and sid_b_novo in ids_b_pos
                   and sess_ids(arm_a, ALFA) == [c.sessao_arquivo(op_a)]
                   and c.verificar_arquivo(a.prova, op_a)[0] == "Accepted")
        verificar_regs("beta_sucesso alfa", [op_a], 1)
        verificar_regs("beta_sucesso beta", [op_b] + b_mid_regs, 1 + len(b_mid_regs))
        verificar_regs("beta_sucesso outra", hell_regs, len(hell_regs))

        # órfãs por nome: cria órfãs explícitas em alfa e mantém órfãs beta dos meios
        tok_extra_a = emitir_externa(ALFA, arm_a, [], [])
        cont.check("CONV: orfa explicita alfa emitida", bool(tok_extra_a))
        extra_a_path = os.path.join(arm_a, "ext-alfa-orfa.json")
        extra_a_sid = c.criar_registro_simples(extra_a_path, tok_extra_a, base_url)
        ids_a = sess_ids(arm_a, ALFA)
        cont.check("CONV: alfa tem salva + orfa", len(ids_a) == 2 and c.sessao_arquivo(op_a) in ids_a and extra_a_sid in ids_a)
        ra_o = c.rodar_prova(a.prova, ["orfas"] + cfg_args(cli_real, ALFA) + ["--estado-dir", arm_a])
        orfas_a = [l.split("=", 1)[1].strip() for l in (ra_o.stdout or "").splitlines() if l.startswith("ORFA id=")]
        cont.check("CONV: orfas_operate alfa lista so a orfa alfa (nao beta/outra)",
                   ra_o.returncode == 0 and orfas_a == [extra_a_sid], str(orfas_a))
        rb_o = c.rodar_prova(a.prova, ["orfas"] + cfg_args(cli_real, BETA) + ["--estado-dir", arm_b])
        orfas_b = [l.split("=", 1)[1].strip() for l in (rb_o.stdout or "").splitlines() if l.startswith("ORFA id=")]
        esperadas_b = list(b_mid_ids)
        cont.check("CONV: orfas_operate beta lista so as orfas beta (nao alfa/outra)",
                   rb_o.returncode == 0 and sorted(orfas_b) == sorted(esperadas_b), f"{orfas_b} vs {esperadas_b}")
        ra_r = c.rodar_prova(a.prova, ["revogar-orfas"] + cfg_args(cli_real, ALFA) + ["--estado-dir", arm_a])
        rev_a = [l.split("=", 1)[1].strip() for l in (ra_r.stdout or "").splitlines() if l.startswith("REVOGADA_ORFA id=")]
        cont.check("CONV: revogar_orfas alfa revoga so a orfa alfa",
                   ra_r.returncode == 0 and rev_a == [extra_a_sid] and sess_ids(arm_a, ALFA) == [c.sessao_arquivo(op_a)])
        vextra, _ = c.verificar_arquivo(a.prova, extra_a_path)
        cont.check("CONV: orfa alfa revogada; beta e outra ponte seguem funcionando",
                   vextra == "Rejected" and all(c.ler_ws_arquivo(a.prova, p)[0] for p in ([op_b] + b_mid_regs))
                   and all(c.ler_ws_arquivo(a.prova, p)[0] for p in hell_regs))
        rb_r = c.rodar_prova(a.prova, ["revogar-orfas"] + cfg_args(cli_real, BETA) + ["--estado-dir", arm_b])
        rev_b = [l.split("=", 1)[1].strip() for l in (rb_r.stdout or "").splitlines() if l.startswith("REVOGADA_ORFA id=")]
        cont.check("CONV: revogar_orfas beta revoga todas as orfas beta e mantem a salva",
                   rb_r.returncode == 0 and sorted(rev_b) == sorted(esperadas_b)
                   and sess_ids(arm_b, BETA) == [sid_b_novo], f"rev={rev_b}")
        cont.check("CONV: apos limpar orfas, alfa/beta/outra seguem com 1/1/%d sessoes" % len(hell_regs),
                   sess_ids(arm_a, ALFA) == [c.sessao_arquivo(op_a)]
                   and sess_ids(arm_b, BETA) == [sid_b_novo]
                   and len(c.sessoes_label(a.t3iso, base_dir, OUTRA) or []) == len(hell_regs)
                   and set(sess_ids(arm_a, ALFA)).isdisjoint(set(hell_ids)))
        imprimir_sessoes("alfa_final", ALFA, sess_ids(arm_a, ALFA))
        imprimir_sessoes("beta_final", BETA, sess_ids(arm_b, BETA))
    finally:
        c.parar_t3(t3)
        t3 = None
    cont.check("CONV: porta 49203 livre", c.esperar_porta_livre(a.port))

    if tem_relay:
        # =================================================================
        # C2. relay original copiado sem alterações, contra T3 isolado
        # =================================================================
        t3f = None
        try:
            baseF_url = f"http://127.0.0.1:{a.port_F}"
            baseF = os.path.join(a.work, "base-C2")
            armF = os.path.join(a.work, "arm-C2")
            os.makedirs(armF, exist_ok=True)
            os.chmod(armF, 0o700)
            wrapperF = c.criar_wrapper(os.path.join(armF, "cli-C2"), a.t3iso, baseF)
            t3f = c.iniciar_t3(a.t3iso, baseF, a.port_F, os.path.join(logs, "t3-C2.log"))
            cont.check("CONV: T3 isolado (porta 49204) pronto", c.esperar_t3(a.port_F))
            cont.check("CONV: CLI enxerga o T3 C2", c.esperar_cli(a.t3iso, baseF))

            origem_fixture = relay
            copia_dir = os.path.join(armF, "relay-copia")
            os.makedirs(copia_dir, exist_ok=True)
            copia = os.path.join(copia_dir, "relay_original.py")
            shutil.copyfile(origem_fixture, copia)
            os.chmod(copia, 0o755)
            h1 = hashlib.sha256(open(origem_fixture, "rb").read()).hexdigest()
            h2 = hashlib.sha256(open(copia, "rb").read()).hexdigest()
            cont.check("CONV: copia do relay original identica ao arquivo de referencia", h1 == h2)

            bridge_tok = c.emitir_token_cli(a.t3iso, baseF, OUTRA, OUTRA)
            cont.check("CONV: token da outra ponte emitido no T3 isolado", bool(bridge_tok))
            tok_path = os.path.join(copia_dir, ".hellt3a-token")
            fd = os.open(tok_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, bridge_tok.encode())
            finally:
                os.close(fd)
            os.chmod(tok_path, 0o600)
            c.anexar_segredo(armF, bridge_tok)
            rec_bridge = os.path.join(armF, "outra-antes.json")
            c.criar_registro_simples(rec_bridge, bridge_tok, baseF_url)
            vb, _ = c.verificar_arquivo(a.prova, rec_bridge)
            cont.check("CONV: token da outra ponte funciona antes do relay renew", vb == "Accepted", vb)

            rf = c.rodar_prova(a.prova, ["issue-operate", "--cli", wrapperF, "--base", baseF_url,
                                         "--home", os.path.join(baseF, "home"),
                                         "--t3-home", os.path.join(baseF, "base"),
                                         "--tmp", os.path.join(baseF, "tmp"),
                                         "--estado-dir", armF,
                                         "--inv-dir", armF, "--nome-sessao", ALFA])
            cont.check("CONV: emissao ponte-alfa no T3 do relay rc=0", rf.returncode == 0, c.texto(rf)[:120])
            nosso_path = os.path.join(armF, "armazem-t3-operate.json")
            nosso_sid = c.sessao_arquivo(nosso_path)
            vo, _ = c.verificar_arquivo(a.prova, nosso_path)
            cont.check("CONV: sessao ponte-alfa funciona antes do relay renew", vo == "Accepted", vo)

            env = os.environ.copy()
            env["HELLT3_T3CLI"] = wrapperF
            env["HELLT3_T3_HOME"] = os.path.join(baseF, "base")
            rh = c.rodar([c.PY, copia, "renew"], env=env, timeout=60)
            print(f"SAIDA CONV relay_renew: rc={rh.returncode}", flush=True)
            try:
                res = json.loads(rh.stdout)
            except Exception:
                res = {}
            cont.check("CONV: relay original renew rc=0 e revogou a sessao antiga da outra ponte",
                       rh.returncode == 0 and res.get("renewed") is True and res.get("old_session") == "revoked",
                       json.dumps({k: res.get(k) for k in ("renewed", "old_session")}))
            vo2, _ = c.verificar_arquivo(a.prova, nosso_path)
            lwo2, _ = c.ler_ws_arquivo(a.prova, nosso_path)
            cont.check("CONV: relay original renew nao toca na sessao ponte-alfa",
                       vo2 == "Accepted" and lwo2
                       and c.sessoes_label(a.t3iso, baseF, ALFA) == [nosso_sid], f"{vo2} {lwo2}")
            bridge_new = open(tok_path).read().strip()
            c.anexar_segredo(armF, bridge_new)
            rec_bridge_new = os.path.join(armF, "outra-depois.json")
            c.criar_registro_simples(rec_bridge_new, bridge_new, baseF_url)
            vb_new, _ = c.verificar_arquivo(a.prova, rec_bridge_new)
            vb_old, _ = c.verificar_arquivo(a.prova, rec_bridge)
            hids = c.sessoes_label(a.t3iso, baseF, OUTRA)
            cont.check("CONV: outra ponte renovada funciona; antiga revogada; 1 sessao",
                       vb_new == "Accepted" and vb_old == "Rejected" and len(hids or []) == 1,
                       f"novo={vb_new} antigo={vb_old} n={len(hids or [])}")
        finally:
            c.parar_t3(t3f)
        cont.check("CONV: porta 49204 livre", c.esperar_porta_livre(a.port_F))

    else:
        print("CONV: C2 (relay original) PULADO no Windows/POSIX sem fixture; checks C1 acima valem", flush=True)

    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
