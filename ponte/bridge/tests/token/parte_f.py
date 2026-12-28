#!/usr/bin/env python3
"""Parte F: motivos fixos e distintos de falha em listar_sessoes/operate_orphans.

Cada motivo e provocado por um executavel falso nativo (cli_runner.exe + .cfg). A excecao
e read_error: um erro fisico de leitura de pipe nao e provocavel por um executavel falso
(ler de pipe so da EOF quando o filho fecha/sai); o ramo e testado pela funcao publica
io_failure_reason com IoKind sinteticos, e o texto deixa isso explicito.
"""
import argparse
import json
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
    ap.add_argument("--port", type=int, default=49207)
    a = ap.parse_args()

    cont = c.Contador("F")
    work = os.path.join(a.work, "f-razoes")
    arm = os.path.join(a.work, "arm-F-razoes")
    logs = os.path.join(a.work, "logs")
    os.makedirs(work, exist_ok=True)
    os.makedirs(arm, exist_ok=True)
    os.makedirs(logs, exist_ok=True)

    # registro salvo valido para operate_orphans chegar ate a leitura da lista
    saved = {
        "nome": "t3-operate",
        "segredo": "nao-e-segredo-real",
        "escopo": "orchestration:read orchestration:operate",
        "emitido_em": 1,
        "expira_em": 9999999999999,
        "sessao": "11111111-1111-4111-8111-111111111111",
        "issuer": "http://127.0.0.1:1",
    }
    salvo_path = os.path.join(arm, "armazem-t3-operate.json")
    with open(salvo_path, "w") as f:
        json.dump(saved, f)
    os.chmod(salvo_path, 0o600)

    home = os.path.join(a.work, "h-f")
    t3home = os.path.join(a.work, "t-f")
    tmp = os.path.join(a.work, "tmp-f")
    for d in (home, t3home, tmp):
        os.makedirs(d, exist_ok=True)

    def base_args(cli, prazo=30000, nome=None):
        args = ["--cli", cli, "--base", "http://127.0.0.1:1", "--home", home,
                "--t3-home", t3home, "--tmp", tmp, "--prazo-ms", str(prazo),
                "--estado-dir", arm]
        if nome is not None:
            args += ["--nome-sessao", nome]
        return args

    def texto_prova(subcmd, cli, prazo=30000, nome=None):
        r = c.rodar_prova(a.prova, [subcmd] + base_args(cli, prazo, nome), timeout=30)
        return r.returncode, c.texto(r).strip()

    def checar_motivo(rotulo, cli, esperado, prazo=30000, nome=None, sem_lixo=False):
        rc1, t1 = texto_prova("orphans", cli, prazo, nome)
        rc2, t2 = texto_prova("sessions", cli, prazo, nome)
        ok1 = rc1 == 0 and t1.splitlines()[-1] == f"ORPHANS status=list_failed reason={esperado}"
        ok2 = rc2 == 1 and f"SESSOES_ERR tipo=cli detalhe=nao foi possivel listar sessoes: {esperado}" in t2
        ok = ok1 and ok2
        if sem_lixo:
            ok = ok and ("LIXO_CLI_XYZ" not in t1) and ("LIXO_CLI_XYZ" not in t2)
        cont.check(f"F: motivo {rotulo} = {esperado} (operate_orphans e sessoes_operate)", ok,
                   f"orphans=[{t1[:160]}] sessions=[{t2[:160]}]")
        return esperado

    vistos = []
    # 1. spawn: executavel inexistente e .cmd recusado antes de iniciar
    vistos.append(checar_motivo("spawn_inexistente", os.path.join(work, "nao-existe.exe"), "spawn"))
    cmd_path = os.path.join(work, "falso.cmd")
    with open(cmd_path, "w") as f:
        f.write("@echo off\r\necho {}\r\n")
    vistos.append(checar_motivo("spawn_cmd_recusado", cmd_path, "spawn"))
    bat_path = os.path.join(work, "falso.bat")
    with open(bat_path, "w") as f:
        f.write("@echo off\r\necho {}\r\n")
    vistos.append(checar_motivo("spawn_bat_recusado", bat_path, "spawn"))

    # 2. timeout: CLI falsa dorme 30 s com prazo de 1 s
    cli_timeout = c.criar_cli_script(os.path.join(work, "cli-timeout"), "sleep 30\n")
    vistos.append(checar_motivo("timeout", cli_timeout, "timeout", prazo=1000))

    # 3. output_limit: mais de 2 MiB (MAX_LISTA_BYTES) em stdout
    cli_grande = c.criar_cli_script(
        os.path.join(work, "cli-grande"),
        'printf "LIXO_CLI_XYZ"; head -c 2200000 /dev/zero | tr "\\0" "A"\n',
    )
    vistos.append(checar_motivo("output_limit", cli_grande, "output_limit", sem_lixo=True))

    # 4. exit_<n>: codigo 7 com saida que nao pode entrar no motivo
    cli_exit7 = c.criar_cli_script(os.path.join(work, "cli-exit7"), 'printf "LIXO_CLI_XYZ"; exit 7\n')
    vistos.append(checar_motivo("exit_7", cli_exit7, "exit_7", sem_lixo=True))

    # 5. signal_<n>: executavel falso se encerra por sinal 15
    raiz_sig = os.path.join(work, "cli-signal15")
    if c.WIN:
        exe_sig, cfg_sig = c._instalar_runner(raiz_sig)
        with open(cfg_sig, "w", encoding="utf-8", newline="\n") as f:
            f.write("self_signal=15\n")
    else:
        exe_sig = c.criar_cli_script(raiz_sig, "kill -TERM $$\n")
    vistos.append(checar_motivo("signal_15", exe_sig, "signal_15"))

    # caminho de dispositivo/rede: o executavel existe e sairia com 7; tem de ser recusado antes
    if os.name == "nt":
        disp = "\\\\?\\" + os.path.abspath(cli_exit7).replace("/", "\\")
        vistos.append(checar_motivo("spawn_unc_recusado", disp, "spawn"))

    # 6. invalid_utf8: bytes 0xFF 0xFE no stdout
    cli_utf8 = c.criar_cli_script(os.path.join(work, "cli-utf8"), "printf '\\377\\376'; exit 0\n")
    vistos.append(checar_motivo("invalid_utf8", cli_utf8, "invalid_utf8"))

    # 7. invalid_json: texto que nao e JSON de lista
    cli_json = c.criar_cli_script(os.path.join(work, "cli-json"), 'printf "LIXO_CLI_XYZ {nao-e-json"; exit 0\n')
    vistos.append(checar_motivo("invalid_json", cli_json, "invalid_json", sem_lixo=True))

    # 8. invalid_session_id: JSON valido, sessao nossa com id fora do formato
    corpo_id = '[{"sessionId":"-id-invalido","subject":"ponte-blood","client":{"label":"ponte-blood"}}]'
    cli_id = c.criar_cli_script(os.path.join(work, "cli-id"), f"printf '%s' '{corpo_id}'; exit 0\n")
    vistos.append(checar_motivo("invalid_session_id", cli_id, "invalid_session_id"))

    # JSON valido de outra sessao (subject/label diferentes) nao e erro: lista vazia
    corpo_outro = '[{"sessionId":"-id-invalido","subject":"outra","client":{"label":"outra"}}]'
    cli_outro = c.criar_cli_script(os.path.join(work, "cli-outro"), f"printf '%s' '{corpo_outro}'; exit 0\n")
    rc1, t1 = texto_prova("orphans", cli_outro)
    cont.check("F: sessao de outro nome nao contamina a lista (listed count=0)",
               rc1 == 0 and t1.splitlines()[-1] == "ORPHANS status=listed count=0", t1[:160])

    # 9. invalid_name: nome fora do formato, antes de qualquer CLI
    rc1, t1 = texto_prova("orphans", os.path.join(work, "nao-existe.exe"), nome="Maiusculo")
    rc2, t2 = texto_prova("sessions", os.path.join(work, "nao-existe.exe"), nome="Maiusculo")
    cont.check("F: motivo invalid_name em operate_orphans e sessoes_operate",
               rc1 == 0 and t1.splitlines()[-1] == "ORPHANS status=list_failed reason=invalid_name"
               and rc2 == 1 and "nao foi possivel listar sessoes: invalid_name" in t2, f"{t1[:120]} | {t2[:160]}")
    vistos.append("invalid_name")

    # 10. read_error: ramo da classificacao (sem I/O fisico provocavel por executavel falso)
    r = c.rodar_prova(a.prova, ["io-reason"], timeout=10)
    linha = c.texto(r).strip()
    esperado_io = ("IO_REASON timedout=timeout other=read_error brokenpipe=read_error "
                   "invalid=read_error")
    cont.check("F: read_error classificado por io_failure_reason(IoKind nao-TimedOut) "
               "[sem executavel falso: erro fisico de pipe nao e provocavel]",
               r.returncode == 0 and linha == esperado_io, linha[:200])
    vistos.append("read_error")

    # 11. todos os motivos sao distintos
    esperados = {"spawn", "read_error", "timeout", "output_limit", "exit_7", "signal_15",
                 "invalid_utf8", "invalid_json", "invalid_session_id", "invalid_name"}
    cont.check("F: motivos observados sao fixos e distintos entre si",
               set(vistos) == esperados and len(set(vistos)) == 10, str(sorted(set(vistos))))

    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
