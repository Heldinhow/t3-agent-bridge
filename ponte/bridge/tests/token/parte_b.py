#!/usr/bin/env python3
"""Parte B: prova 2 (falhas nas renovações e kill -9) e prova 3 (CLI maliciosa)."""
import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prova", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--t3iso", required=True)
    ap.add_argument("--aprovar", required=True)
    ap.add_argument("--port", type=int, default=49201)
    a = ap.parse_args()

    cont = c.Contador("B")
    base_url = f"http://127.0.0.1:{a.port}"
    base_dir = os.path.join(a.work, "base-B")
    arm = os.path.join(a.work, "arm-B")
    logs = os.path.join(a.work, "logs")
    os.makedirs(logs, exist_ok=True)
    os.makedirs(arm, exist_ok=True)
    os.chmod(arm, 0o700)
    home = os.path.join(base_dir, "home")
    t3home = os.path.join(base_dir, "base")
    tmp = os.path.join(base_dir, "tmp")
    real_cli = c.criar_wrapper(os.path.join(arm, "cli-real"), a.t3iso, base_dir)
    op_path = os.path.join(arm, "armazem-t3-operate.json")
    op_old = os.path.join(arm, "anterior-t3-operate.json")
    mcp_path = os.path.join(arm, "armazem-mcp-read.json")
    mcp_old = os.path.join(arm, "anterior-mcp-read.json")
    t3 = None

    def cfg_args(cli, prazo=30000):
        return ["--cli", cli, "--base", base_url, "--home", home,
                "--t3-home", t3home, "--tmp", tmp, "--prazo-ms", str(prazo)]

    def novo_script(nome, issue=None, revoke=None, lst=None):
        env_exp = c.t3_env_exports()
        linhas = [env_exp.rstrip("\n")] if env_exp else []
        if issue:
            linhas += ['if [ "$1 $2 $3" = "auth session issue" ]; then', issue, "fi"]
        if revoke:
            linhas += ['if [ "$1 $2 $3" = "auth session revoke" ]; then', revoke, "fi"]
        if lst:
            linhas += ['if [ "$1 $2 $3" = "auth session list" ]; then', lst, "fi"]
        linhas.append(f'exec {c.t3iso_bash(a.t3iso, base_dir)} "$@"')
        return c.criar_cli_script(os.path.join(arm, nome), "\n".join(linhas) + "\n")

    def real_issue():
        return f'out=$({c.t3iso_bash(a.t3iso, base_dir)} "$@")'

    def arquivo_sha(path):
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()

    def saver_sessao_esperada(path):
        return c.sessao_arquivo(path)

    def token_salvo_ok():
        v, _ = c.verificar_arquivo(a.prova, op_path)
        lw, _ = c.ler_ws_arquivo(a.prova, op_path)
        return v == "Accepted" and lw

    def rodar_renew(cli, prazo=30000, extra=(), timeout=30):
        args = ["renew-operate"] + cfg_args(cli, prazo) + ["--estado-dir", arm] + list(extra)
        return c.rodar_prova(a.prova, args, timeout=timeout)

    def rodar_renew_popen(cli, prazo=30000, extra=(), log_name="b-kill.log"):
        log_path = os.path.join(logs, log_name)
        log = open(log_path, "w")
        args = [a.prova, "renew-operate"] + cfg_args(cli, prazo) + ["--estado-dir", arm] + list(extra)
        p = c.abrir_processo(args, stdout=log, stderr=subprocess.STDOUT)
        return p, log, log_path

    def esperar_arquivo(path, timeout=10.0):
        fim = time.time() + timeout
        while time.time() < fim:
            if os.path.exists(path):
                return True
            time.sleep(0.05)
        return False

    def matar_grupo(p):
        c.matar_grupo(p)

    def matar_pid_arquivo(path):
        try:
            pid = int(open(path).read().strip())
        except Exception:
            return
        if c.WIN:
            c.matar_pid(pid)
        else:
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass

    def imprimir_ids(rotulo, ids):
        print(f"SESSOES {rotulo} n={len(ids)}", flush=True)
        for sid in sorted(ids):
            print(f"SESSAO {rotulo} id={sid}", flush=True)

    def rodar_orfas(nome, cli, estado_dir, prazo=30000):
        r = c.rodar_prova(a.prova, [nome] + cfg_args(cli, prazo) + ["--estado-dir", estado_dir])
        ids = []
        for line in (r.stdout or "").splitlines():
            if line.startswith("ORFA id=") or line.startswith("REVOGADA_ORFA id="):
                ids.append(line.split("=", 1)[1].strip())
        return r.returncode, ids, c.texto(r)

    def limpar_manual(rotulo, esperadas):
        for sid in esperadas:
            c.revogar_sessao_real(a.t3iso, base_dir, sid)
        salva = c.sessao_arquivo(op_path)
        ids = []
        for _ in range(12):
            ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
            if ids == [salva]:
                break
            time.sleep(0.1)
        ok = cont.check(f"B: limpeza manual ({rotulo}) deixa so a sessao salva",
                        ids == [salva] and token_salvo_ok(), f"ids={ids} salva={salva}")
        imprimir_ids(rotulo + "_depois", ids)
        return ok

    def limpar_com_orfas(rotulo, esperadas, estado_dir=None):
        d = arm if estado_dir is None else estado_dir
        rc2, rev, out2 = rodar_orfas("revogar-orfas", real_cli, d)
        ok2 = cont.check(f"B: revogar_orfas ({rotulo}) revoga e confirma exatamente a(s) esperada(s)",
                         rc2 == 0 and sorted(rev) == sorted(esperadas), f"revogadas={rev} esperadas={esperadas}")
        ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
        salva = c.sessao_arquivo(op_path)
        ok3 = cont.check(f"B: apos revogar_orfas ({rotulo}) sobra exatamente 1 sessao ativa e e a salva",
                         ids == [salva] and token_salvo_ok(), f"ids={ids} salva={salva}")
        imprimir_ids(rotulo + "_depois", ids)
        return bool(ok2 and ok3)

    def cenario_falha_cli(nome, cli_path, prazo, esperado_em, extra=(), print_saida=True):
        antes_ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
        sha_antes = arquivo_sha(op_path)
        t0 = time.monotonic()
        r = rodar_renew(cli_path, prazo, extra)
        el = time.monotonic() - t0
        saida = c.texto(r)
        if print_saida:
            print(f"SAIDA {nome}: {saida.strip().splitlines()[0] if saida.strip() else ''}", flush=True)
        cont.check(f"B: {nome} falha com rc=1", r.returncode == 1, f"rc={r.returncode}")
        cont.check(f"B: {nome} mensagem esperada", esperado_em in saida, saida.strip()[:160])
        cont.check(f"B: {nome} token antigo salvo intacto", arquivo_sha(op_path) == sha_antes)
        cont.check(f"B: {nome} token antigo ainda funciona", token_salvo_ok())
        depois_ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
        cont.check(f"B: {nome} sessao nova revogada (lista igual)",
                   sorted(antes_ids) == sorted(depois_ids), f"antes={antes_ids} depois={depois_ids}")
        imprimir_ids(nome, depois_ids)
        return el

    try:
        t3 = c.iniciar_t3(a.t3iso, base_dir, a.port, os.path.join(logs, "t3-B.log"))
        cont.check("B: T3 isolado pronto", c.esperar_t3(a.port))
        cont.check("B: CLI enxerga o T3", c.esperar_cli(a.t3iso, base_dir))

        # token inicial de operação
        r = c.rodar_prova(a.prova, ["issue-operate"] + cfg_args(real_cli)
                          + ["--estado-dir", arm, "--inv-dir", arm])
        cont.check("B: emissão inicial de operação rc=0", r.returncode == 0, c.texto(r)[:160])
        ids0, _ = c.sessoes(a.prova, cfg_args(real_cli))
        cont.check("B: uma sessao ativa inicial", len(ids0) == 1, str(ids0))
        sid0 = saver_sessao_esperada(op_path)
        cont.check("B: sessao inicial no registro", ids0 == [sid0])

        # 2a CLI ausente
        ausente = os.path.join(arm, "nao-existe.sh")
        cenario_falha_cli("cli_ausente", ausente, 30000, "token antigo mantido")

        # 2b CLI travada sem sessão, com neto no grupo de processos
        pid_file = os.path.join(arm, "pid-travada.txt")
        neto_file = os.path.join(arm, "pid-neto.txt")
        cli_trav = novo_script(
            "cli-travada",
            issue=f'{c.shell_pid_self(pid_file)}; sleep 30 & {c.shell_pid_last(neto_file)}; sleep 30; exit 0',
        )
        el = cenario_falha_cli("cli_travada_sem_sessao", cli_trav, 1800, "prazo esgotado")
        cont.check("B: cli_travada_sem_sessao respeitou prazo curto", el < 5.0, f"{el:.1f}s")
        time.sleep(0.2)
        def pid_vivo_arquivo(path):
            return c.pid_vivo_arquivo(path)
        vivo_pai, pid_p = pid_vivo_arquivo(pid_file)
        vivo_neto, pid_n = pid_vivo_arquivo(neto_file)
        cont.check("B: CLI travada e neto do grupo mortos apos prazo",
                   (not vivo_pai) and (not vivo_neto), f"cli={pid_p} vivo={vivo_pai} neto={pid_n} vivo={vivo_neto}")

        # 2c CLI travada depois de criar sessão
        cli_trav_s = novo_script(
            "cli-travada-sessao",
            issue=real_issue() + f' >/dev/null; sleep 30; exit 0',
        )
        # No Linux a CLI real pode passar de 1,8 s sob carga antes de criar a sessao; o prazo
        # curto continua provado em cli_travada_sem_sessao.
        prazo_com_sessao = 8000 if sys.platform.startswith("linux") else 1800
        cenario_falha_cli("cli_travada_com_sessao", cli_trav_s, prazo_com_sessao, "sessao nova revogada")

        # 2d saída lixo
        cli_lixo = novo_script(
            "cli-lixo",
            issue=real_issue() + ' >/dev/null 2>&1; echo "nao-e-token"; exit 0',
        )
        cenario_falha_cli("cli_lixo", cli_lixo, 30000, "sessao nova revogada")

        # 2e saída gigante
        cli_gig = novo_script(
            "cli-gigante",
            issue=real_issue() + ' >/dev/null 2>&1; head -c 2000000 /dev/zero | tr "\\0" "A"; exit 0',
        )
        cenario_falha_cli("cli_gigante", cli_gig, 30000, "excedeu o limite")

        # 2f exit != 0 depois de imprimir token
        cli_exit = novo_script(
            "cli-exit",
            issue=real_issue() + '; printf "%s\\n" "$out"; exit 1',
        )
        cenario_falha_cli("cli_exit_nao_zero", cli_exit, 30000, "sessao nova revogada")

        # 2g save falhando
        sha_antes = arquivo_sha(op_path)
        antes_ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
        r = rodar_renew(real_cli, 30000, ["--falha-salvar"])
        saida = c.texto(r)
        print(f"SAIDA save_falha: {saida.strip().splitlines()[0] if saida.strip() else ''}", flush=True)
        cont.check("B: save falhando rc=1", r.returncode == 1)
        cont.check("B: save falhando mantem antigo e revoga novo",
                   "token antigo mantido" in saida and "sessao nova revogada" in saida, saida[:180])
        cont.check("B: save falhando arquivo intacto", arquivo_sha(op_path) == sha_antes)
        cont.check("B: save falhando token antigo funciona", token_salvo_ok())
        depois_ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
        cont.check("B: save falhando lista de sessoes igual",
                   sorted(antes_ids) == sorted(depois_ids), f"{antes_ids} {depois_ids}")
        imprimir_ids("save_falha", depois_ids)

        # 2g2 token novo validado usa o sid (mesmo com outra sessao ponte-blood criada no meio)
        extra_tok_file = os.path.join(arm, "extra-ponte.token")
        if os.path.exists(extra_tok_file):
            os.remove(extra_tok_file)
        cli_extra = novo_script(
            "cli-extra-ponte",
            issue=real_issue() + f'; extra=$({c.t3iso_bash(a.t3iso, base_dir)} auth session issue --scope orchestration:read --scope orchestration:operate --ttl 90d --label ponte-blood --subject ponte-blood --token-only); printf "%s\\n" "$extra" > "{extra_tok_file}"; printf "%s\\n" "$out"; exit 0',
        )
        sha_antes = arquivo_sha(op_path)
        antes_ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
        r = rodar_renew(cli_extra, 30000, ["--falha-salvar"])
        saida = c.texto(r)
        print(f"SAIDA save_falha_sid: {saida.strip().splitlines()[0] if saida.strip() else ''}", flush=True)
        extra_tok = ""
        if os.path.exists(extra_tok_file):
            extra_tok = open(extra_tok_file).read().strip()
        cont.check("B: save falhando com sid revoga a sessao nova pelo id", r.returncode == 1 and "sessao nova revogada" in saida, saida[:180])
        cont.check("B: save falhando com sid mantem arquivo antigo", arquivo_sha(op_path) == sha_antes and token_salvo_ok())
        if extra_tok:
            c.anexar_segredo(arm, extra_tok)
            extra_sid = c.criar_registro_simples(os.path.join(arm, "extra-ponte.json"), extra_tok, base_url)
            c.anexar_segredo(arm, extra_tok)
            ve, _ = c.verificar_arquivo(a.prova, os.path.join(arm, "extra-ponte.json"))
            cont.check("B: sessao ponte-blood extra criada no meio continua funcionando", ve == "Accepted", ve)
            ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
            cont.check("B: sid revogou so a nossa nova (sobra antiga + extra)", len(ids) == 2 and set(ids) == {c.sessao_arquivo(op_path), extra_sid}, str(ids))
            limpar_manual("save_falha_sid", [extra_sid])
        else:
            cont.check("B: wrapper extra criou token extra", False)

        # 2h revogação falhando (exit != 0)
        cli_rev_fail = novo_script("cli-rev-fail", revoke="exit 2")
        old_before = c.sessao_arquivo(op_path)
        r = rodar_renew(cli_rev_fail, 30000)
        saida = c.texto(r)
        print(f"SAIDA revoke_falha_exit: {saida.strip().splitlines()[0] if saida.strip() else ''}", flush=True)
        cont.check("B: revoke falhando (exit!=0) salva novo e informa left_active",
                   r.returncode == 0 and "revogacao=left_active" in saida and "aviso=[]" not in saida)
        cont.check("B: revoke falhando novo funciona", token_salvo_ok())
        v_old, _ = c.verificar_arquivo(a.prova, op_old)
        cont.check("B: revoke falhando antigo continua ativo (left_active honesto)", v_old == "Accepted", v_old)
        ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
        cont.check("B: revoke falhando deixa duas sessoes ativas", len(ids) == 2, str(ids))
        imprimir_ids("revoke_falha_exit", ids)
        limpar_manual("revoke_falha_exit", [old_before])

        # 2h2 revogação fingindo sucesso (exit 0 sem revogar)
        cli_rev_noop = novo_script("cli-rev-noop", revoke="exit 0")
        old_before = c.sessao_arquivo(op_path)
        r = rodar_renew(cli_rev_noop, 30000)
        saida = c.texto(r)
        print(f"SAIDA revoke_noop: {saida.strip().splitlines()[0] if saida.strip() else ''}", flush=True)
        cont.check("B: revoke exit 0 sem efeito nao e acreditado (left_active)",
                   r.returncode == 0 and "revogacao=left_active" in saida)
        cont.check("B: revoke no-op novo funciona", token_salvo_ok())
        v_old, _ = c.verificar_arquivo(a.prova, op_old)
        cont.check("B: revoke no-op antigo continua ativo", v_old == "Accepted", v_old)
        ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
        cont.check("B: revoke no-op deixa duas sessoes ativas", len(ids) == 2, str(ids))
        imprimir_ids("revoke_noop", ids)
        limpar_manual("revoke_noop", [old_before])

        # 2i lista de sessões ilegível depois de salvar
        cli_list_fail = novo_script("cli-list-fail", lst='echo "lixo"; exit 1')
        old_before = c.sessao_arquivo(op_path)
        r = rodar_renew(cli_list_fail, 30000)
        saida = c.texto(r)
        print(f"SAIDA list_falha: {saida.strip().splitlines()[0] if saida.strip() else ''}", flush=True)
        cont.check("B: lista ilegivel apos salvar -> left_active com aviso",
                   r.returncode == 0 and "revogacao=left_active" in saida and "aviso=[]" not in saida)
        cont.check("B: lista ilegivel salva novo que funciona", token_salvo_ok())
        v_old, _ = c.verificar_arquivo(a.prova, op_old)
        cont.check("B: lista ilegivel nao revoga as cegas (antigo ativo)", v_old == "Accepted", v_old)
        ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
        cont.check("B: lista ilegivel deixa duas sessoes ativas", len(ids) == 2, str(ids))
        imprimir_ids("list_falha", ids)
        limpar_manual("list_falha", [old_before])

        # 2j sessão antiga já inativa -> none_active
        sid_atual = c.sessao_arquivo(op_path)
        c.revogar_sessao_real(a.t3iso, base_dir, sid_atual)
        v_ant, _ = c.verificar_arquivo(a.prova, op_path)
        cont.check("B: sessao antiga revogada externamente fica Rejected", v_ant == "Rejected", v_ant)
        r = rodar_renew(real_cli, 30000)
        saida = c.texto(r)
        print(f"SAIDA none_active: {saida.strip().splitlines()[0] if saida.strip() else ''}", flush=True)
        cont.check("B: sessao antiga ausente -> none_active",
                   r.returncode == 0 and "revogacao=none_active" in saida)
        cont.check("B: none_active salva novo que funciona", token_salvo_ok())
        ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
        cont.check("B: none_active deixa apenas a sessao nova", len(ids) == 1, str(ids))
        imprimir_ids("none_active", ids)
        sid_atual = c.sessao_arquivo(op_path)

        # 2k id guardado não confere com o token antigo -> não revoga, avisa
        old_before = c.sessao_arquivo(op_path)
        forjado = json.load(open(op_path))
        forjado["sessao"] = "00000000-0000-4000-8000-000000000000"
        fd = os.open(op_path, os.O_WRONLY | os.O_TRUNC)
        try:
            os.write(fd, json.dumps(forjado).encode())
        finally:
            os.close(fd)
        os.chmod(op_path, 0o600)
        r = rodar_renew(real_cli, 30000)
        saida = c.texto(r)
        print(f"SAIDA sessao_forjada: {saida.strip().splitlines()[0] if saida.strip() else ''}", flush=True)
        cont.check("B: id guardado divergente -> nao revoga e avisa left_active",
                   r.returncode == 0 and "revogacao=left_active" in saida and "aviso=[]" not in saida)
        cont.check("B: id divergente salva novo que funciona", token_salvo_ok())
        v_old, _ = c.verificar_arquivo(a.prova, op_old)
        cont.check("B: id divergente mantem token antigo ativo", v_old == "Accepted", v_old)
        ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
        cont.check("B: id divergente deixa duas sessoes ativas", len(ids) == 2, str(ids))
        imprimir_ids("sessao_forjada", ids)
        limpar_manual("sessao_forjada", [old_before])

        # 2l kill -9 antes de salvar
        sid_antes = c.sessao_arquivo(op_path)
        marker = os.path.join(arm, "marco-antes")
        if os.path.exists(marker):
            os.remove(marker)
        p, logf, logp = rodar_renew_popen(real_cli, 30000, ["--pausa-antes-ms", "10000"], "b-kill-antes.log")
        cont.check("B: kill antes de salvar chegou ao marco", esperar_arquivo(marker))
        matar_grupo(p)
        p.wait(timeout=5)
        c.fechar_grupo(p)
        logf.close()
        if os.path.exists(marker):
            os.remove(marker)
        cont.check("B: kill antes de salvar mantem token antigo funcionando",
                   c.sessao_arquivo(op_path) == sid_antes and token_salvo_ok())
        ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
        cont.check("B: kill antes de salvar deixa duas sessoes ativas", len(ids) == 2, str(ids))
        imprimir_ids("kill_antes_salvar", ids)
        esperadas_ka = [x for x in ids if x != sid_antes]
        cont.check("B: kill antes de salvar - orfa e a sessao nova", len(esperadas_ka) == 1)
        limpar_com_orfas("kill_antes_salvar", esperadas_ka)

        # 2m kill -9 depois de salvar, antes de revogar
        sid_antes = c.sessao_arquivo(op_path)
        marker = os.path.join(arm, "marco-depois")
        if os.path.exists(marker):
            os.remove(marker)
        p, logf, logp = rodar_renew_popen(real_cli, 30000, ["--pausa-depois-ms", "10000"], "b-kill-depois.log")
        cont.check("B: kill depois de salvar chegou ao marco", esperar_arquivo(marker))
        matar_grupo(p)
        p.wait(timeout=5)
        c.fechar_grupo(p)
        logf.close()
        if os.path.exists(marker):
            os.remove(marker)
        sid_depois = c.sessao_arquivo(op_path)
        cont.check("B: kill depois de salvar guardou o token novo", sid_depois != sid_antes and token_salvo_ok())
        v_old, _ = c.verificar_arquivo(a.prova, op_old)
        cont.check("B: kill depois de salvar manteve antigo ativo (sem revogar)", v_old == "Accepted", v_old)
        ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
        cont.check("B: kill depois de salvar deixa duas sessoes ativas", len(ids) == 2, str(ids))
        imprimir_ids("kill_depois_salvar", ids)
        limpar_com_orfas("kill_depois_salvar", [sid_antes])

        # 2n kill -9 depois de a CLI emitir o token, antes de o Blood receber EOF
        pid_marker = os.path.join(arm, "pid-emissao.txt")
        if os.path.exists(pid_marker):
            os.remove(pid_marker)
        cli_pausa_issue = novo_script(
            "cli-pausa-emissao",
            issue=real_issue() + f'; printf "%s\\n" "$out"; {c.shell_pid_self(pid_marker)}; sleep 10; exit 0',
        )
        sid_antes = c.sessao_arquivo(op_path)
        p, logf, logp = rodar_renew_popen(cli_pausa_issue, 30000, [], "b-kill-emissao.log")
        cont.check("B: kill durante emissao chegou ao marco", esperar_arquivo(pid_marker))
        matar_grupo(p)
        p.wait(timeout=5)
        matar_pid_arquivo(pid_marker)
        logf.close()
        cont.check("B: kill durante emissao mantem token antigo funcionando",
                   c.sessao_arquivo(op_path) == sid_antes and token_salvo_ok())
        ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
        cont.check("B: kill durante emissao deixa duas sessoes ativas", len(ids) == 2, str(ids))
        imprimir_ids("kill_durante_emissao", ids)
        esperadas_ke = [x for x in ids if x != sid_antes]
        cont.check("B: kill durante emissao - orfa e a sessao nova", len(esperadas_ke) == 1)
        limpar_com_orfas("kill_durante_emissao", esperadas_ke)

        # 2o kill -9 durante a revogação da sessão antiga
        rmarker = os.path.join(arm, "pid-revoke.txt")
        if os.path.exists(rmarker):
            os.remove(rmarker)
        cli_rev_pausa = novo_script(
            "cli-pausa-revoke",
            revoke=f'{c.shell_pid_self(rmarker)}; sleep 10; exit 0',
        )
        sid_antes = c.sessao_arquivo(op_path)
        p, logf, logp = rodar_renew_popen(cli_rev_pausa, 30000, [], "b-kill-revoke.log")
        cont.check("B: kill durante revoke chegou ao marco", esperar_arquivo(rmarker))
        matar_grupo(p)
        p.wait(timeout=5)
        matar_pid_arquivo(rmarker)
        logf.close()
        sid_depois = c.sessao_arquivo(op_path)
        cont.check("B: kill durante revoke guardou token novo funcionando",
                   sid_depois != sid_antes and token_salvo_ok())
        v_old, _ = c.verificar_arquivo(a.prova, op_old)
        cont.check("B: kill durante revoke manteve antigo ativo", v_old == "Accepted", v_old)
        ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
        cont.check("B: kill durante revoke deixa duas sessoes ativas", len(ids) == 2, str(ids))
        imprimir_ids("kill_durante_revoke", ids)
        limpar_com_orfas("kill_durante_revoke", [sid_antes])

        # orfas/revogar_orfas: sem registro salvo legivel nao faz nada
        salva_atual = c.sessao_arquivo(op_path)
        ids_antes, _ = c.sessoes(a.prova, cfg_args(real_cli))
        vazio = os.path.join(a.work, "arm-B-vazio")
        os.makedirs(vazio, exist_ok=True)
        os.chmod(vazio, 0o700)
        rc_o, ids_o, _ = rodar_orfas("orfas", real_cli, vazio)
        cont.check("B: orfas sem registro salvo devolve vazio", rc_o == 0 and ids_o == [], str(ids_o))
        rc_r, rev_r, _ = rodar_orfas("revogar-orfas", real_cli, vazio)
        ids_dep, _ = c.sessoes(a.prova, cfg_args(real_cli))
        cont.check("B: revogar_orfas sem registro salvo nao revoga nada",
                   rc_r == 0 and rev_r == [] and ids_dep == ids_antes and salva_atual in ids_dep, str(ids_dep))
        corr = os.path.join(a.work, "arm-B-corrompido")
        os.makedirs(corr, exist_ok=True)
        os.chmod(corr, 0o700)
        with open(os.path.join(corr, "armazem-t3-operate.json"), "w") as f:
            f.write("{corrompido")
        os.chmod(os.path.join(corr, "armazem-t3-operate.json"), 0o600)
        rc_o2, ids_o2, _ = rodar_orfas("orfas", real_cli, corr)
        rc_r2, rev_r2, _ = rodar_orfas("revogar-orfas", real_cli, corr)
        ids_dep2, _ = c.sessoes(a.prova, cfg_args(real_cli))
        cont.check("B: orfas/revogar_orfas com registro corrompido nao age",
                   rc_o2 == 0 and ids_o2 == [] and rc_r2 == 0 and rev_r2 == [] and ids_dep2 == ids_antes, str(ids_dep2))
        # orfas com sessao ponte-blood extra
        extra_tok2 = c.emitir_token_cli(a.t3iso, base_dir, "ponte-blood", "ponte-blood")
        cont.check("B: emissao externa de sessao ponte-blood para teste de orfas", bool(extra_tok2))
        if extra_tok2:
            c.anexar_segredo(arm, extra_tok2)
            extra2_path = os.path.join(arm, "extra2-ponte.json")
            extra2_sid = c.criar_registro_simples(extra2_path, extra_tok2, base_url)
            vx, _ = c.verificar_arquivo(a.prova, extra2_path)
            cont.check("B: sessao ponte-blood extra funciona antes da limpeza", vx == "Accepted", vx)
            rc_o3, ids_o3, _ = rodar_orfas("orfas", real_cli, arm)
            cont.check("B: orfas lista a sessao extra e nao a salva",
                       rc_o3 == 0 and ids_o3 == [extra2_sid] and extra2_sid != salva_atual, f"{ids_o3} salva={salva_atual}")
            rc_r3, rev_r3, _ = rodar_orfas("revogar-orfas", real_cli, arm)
            ids_dep3, _ = c.sessoes(a.prova, cfg_args(real_cli))
            vx2, _ = c.verificar_arquivo(a.prova, extra2_path)
            cont.check("B: revogar_orfas revoga a extra, confirma e mantem a salva",
                       rc_r3 == 0 and rev_r3 == [extra2_sid] and ids_dep3 == [salva_atual] and vx2 == "Rejected" and token_salvo_ok(),
                       f"rev={rev_r3} ids={ids_dep3} extra={vx2}")
        ult_ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
        imprimir_ids("orfas_geral", ult_ids)

        # 3. CLI maliciosa imprime o segredo em stderr
        cli_mal = novo_script(
            "cli-maliciosa",
            issue=real_issue() + '; printf "%s\\n" "$out" >&2; printf "%s\\n" "$out" >&2; printf "%s\\n" "$out"; exit 0',
        )
        seg_old = c.segredo_arquivo(op_path)
        r = rodar_renew(cli_mal, 30000)
        saida_mal = c.texto(r)
        seg_new = c.segredo_arquivo(op_path)
        vazou = (seg_old in saida_mal) or (seg_new in saida_mal)
        cont.check("B: CLI maliciosa (stderr com segredo) renova com rc=0",
                   r.returncode == 0 and "revogacao=revoked" in saida_mal)
        cont.check("B: segredo da CLI maliciosa nao aparece na saida",
                   (not vazou) and seg_old != seg_new)
        if not vazou:
            print(f"SAIDA cli_maliciosa: {saida_mal.strip().splitlines()[0]}", flush=True)
        cont.check("B: token novo da CLI maliciosa funciona", token_salvo_ok())
        v_old, _ = c.verificar_arquivo(a.prova, op_old)
        cont.check("B: CLI maliciosa revogou o antigo", v_old == "Rejected", v_old)
        ids, _ = c.sessoes(a.prova, cfg_args(real_cli))
        cont.check("B: CLI maliciosa deixou uma sessao ativa", len(ids) == 1, str(ids))
        c.imprimir_sessoes("cli_maliciosa", a.prova, cfg_args(real_cli))

    finally:
        c.parar_t3(t3)
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
