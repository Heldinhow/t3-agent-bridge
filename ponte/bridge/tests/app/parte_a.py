#!/usr/bin/env python3
"""Parte A: partida feliz, banco ausente/corrompido, config inválida, permissões,
segunda instância viva e logo após kill -9 (TerminateProcess no Windows)."""
import argparse
import os
import signal
import subprocess
import sys
import time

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
    os.makedirs(os.path.join(work, "a"), exist_ok=True)
    cont = c.Contador("A")
    base = a.base

    def novo(nome):
        parent = os.path.join(work, "a", nome)
        os.makedirs(parent, exist_ok=True)
        root, cli = c.preparar_raiz(os.path.join(parent, "t3base"), parent, 49290, base=base)
        return parent, root, cli

    def host(root):
        return ["--home", os.path.join(os.path.dirname(root), "home"),
                "--t3-home", os.path.join(os.path.dirname(root), "t3base"),
                "--tmp", os.path.join(os.path.dirname(root), "tmp"),
                "--name", "alpha"]

    # 1. partida feliz + permissões e encerramento limpo
    parent, root, _ = novo("feliz")
    r = c.rodar([base, "create", root], log_dir=logs, rotulo="a-create")
    cont.check("criar banco por comando explícito", r.returncode == 0 and "CREATE_OK" in r.stdout, c.texto(r))
    db = os.path.join(root, "ponte.sqlite")
    if c.WIN:
        cont.check("banco criado com DACL privada (3 ACEs)",
                   c.arquivo_privado(db), f"aces={c.dacl_aces(db)} priv={c.dacl_privada(db)}")
    else:
        cont.check("banco criado 0600", os.path.exists(db) and (os.stat(db).st_mode & 0o777) == 0o600)
    r = c.rodar([base, "start", root] + host(root), log_dir=logs, rotulo="a-start-ok")
    s = c.texto(r)
    cont.check("partida feliz rc=0 START_OK", r.returncode == 0 and "START_OK" in s, s)
    cont.check("partida feliz carrega tokens (ausentes)", "TOKENS mcp=Absent operate=Absent" in s, s)
    cont.check("partida feliz lista orfas sem registro", "ORPHANS status=no_saved_record" in s, s)
    cont.check("encerramento em ordem inversa informado", "SHUTDOWN_OK" in s, s)
    if c.WIN:
        cont.check("raiz com DACL privada e config com DACL privada (3 ACEs)",
                   c.pasta_privada(root) and c.arquivo_privado(os.path.join(root, "config.json")),
                   f"raiz={c.dacl_aces(root)} config={c.dacl_aces(os.path.join(root, 'config.json'))}")
    else:
        cont.check("raiz 0700 e config 0600",
                   (os.stat(root).st_mode & 0o777) == 0o700 and
                   (os.stat(os.path.join(root, "config.json")).st_mode & 0o777) == 0o600)

    # 2. banco ausente
    parent, root, _ = novo("ausente")
    r = c.rodar([base, "start", root] + host(root), log_dir=logs, rotulo="a-sem-banco")
    s = c.texto(r)
    cont.check("banco ausente é erro claro e não cria banco",
               r.returncode != 0 and "kind=database_missing" in s and not os.path.exists(os.path.join(root, "ponte.sqlite")), s)

    # 3. banco corrompido
    parent, root, _ = novo("corrompido")
    c.rodar([base, "create", root], log_dir=logs, rotulo="a-create-corrupt")
    db = os.path.join(root, "ponte.sqlite")
    for suf in ("", "-wal", "-shm"):
        try:
            os.remove(db + suf)
        except OSError:
            pass
    with open(db, "wb") as f:
        f.write(b"lixo-" * 40)
    os.chmod(db, 0o600)
    r = c.rodar([base, "start", root] + host(root), log_dir=logs, rotulo="a-corrupto")
    s = c.texto(r)
    cont.check("banco corrompido é erro tipado database_corrupt",
               r.returncode != 0 and "kind=database_corrupt" in s, s)

    # 4. configuração inválida
    parent, root, cli = novo("config")
    with open(os.path.join(root, "config.json"), "w") as f:
        f.write('{"t3":{"address":"ftp://fora"},"token_secreto":"x"}')
    os.chmod(os.path.join(root, "config.json"), 0o600)
    r = c.rodar([base, "start", root] + host(root), log_dir=logs, rotulo="a-config")
    s = c.texto(r)
    cont.check("configuração inválida é erro tipado e sem valor",
               r.returncode != 0 and "kind=config_invalid" in s and "token_secreto" in s and "x\n" not in s, s)
    c.criar_config(root, 49290, cli)
    cont.check("configuração inválida não deixa trava presa",
               c.rodar([base, "create", root] + host(root), log_dir=logs, rotulo="a-create-pos-config").returncode == 0)

    # 5. permissões erradas (no Windows: DACL aberta para Everyone)
    parent, root, cli = novo("perm-config")
    cfgp = os.path.join(root, "config.json")
    assert c.abrir_permissao(cfgp)
    r = c.rodar([base, "start", root] + host(root), log_dir=logs, rotulo="a-perm-config")
    if c.WIN:
        cont.check("config com DACL aberta (Everyone) recusada", r.returncode != 0 and "kind=config_invalid" in c.texto(r), c.texto(r))
    else:
        cont.check("config 0644 recusada", r.returncode != 0 and "kind=config_invalid" in c.texto(r), c.texto(r))

    parent, root, cli = novo("perm-db")
    c.rodar([base, "create", root], log_dir=logs, rotulo="a-create-perm-db")
    db = os.path.join(root, "ponte.sqlite")
    assert c.abrir_permissao(db)
    r = c.rodar([base, "start", root] + host(root), log_dir=logs, rotulo="a-perm-db")
    if c.WIN:
        # No Windows o store confere db/-wal/-shm logo ao abrir e devolve store_error/io.
        cont.check("banco com DACL aberta recusado ao abrir",
                   r.returncode != 0 and ("kind=store_error" in c.texto(r) or "kind=unsafe_file" in c.texto(r)), c.texto(r))
    else:
        cont.check("banco 0644 recusado por check_db_files",
                   r.returncode != 0 and "kind=unsafe_file" in c.texto(r), c.texto(r))

    parent, root, cli = novo("perm-raiz")
    assert c.abrir_permissao(root, pasta=True)
    r = c.rodar([base, "start", root] + host(root), log_dir=logs, rotulo="a-perm-raiz")
    if c.WIN:
        cont.check("pasta raiz com DACL aberta recusada", r.returncode != 0 and "kind=unsafe_file" in c.texto(r), c.texto(r))
    else:
        cont.check("pasta raiz 0755 recusada",
                   r.returncode != 0 and "kind=unsafe_file" in c.texto(r), c.texto(r))

    # 6. segunda instância enquanto a primeira vive e logo após kill -9 / TerminateProcess
    parent, root, cli = novo("lock")
    c.rodar([base, "create", root], log_dir=logs, rotulo="a-create-lock")
    db = os.path.join(root, "ponte.sqlite")
    log_hold = os.path.join(logs, "a-hold.log")
    logf = open(log_hold, "w")
    kw = {"stdout": logf, "stderr": subprocess.STDOUT}
    if c.WIN:
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen([base, "hold", root] + host(root) + ["--hold-ms", "60000"], **kw)
    pronto = False
    for _ in range(200):
        try:
            with open(log_hold, errors="replace") as f:
                if "READY" in f.read():
                    pronto = True
                    break
        except OSError:
            pass
        time.sleep(0.05)
    cont.check("primeira instância pronta com trava e banco aberto", pronto)
    st_antes = os.stat(db)
    # banco com permissão errada: a segunda ainda deve falhar pela trava, não abrir o banco
    assert c.abrir_permissao(db)
    cfg_bak = open(os.path.join(root, "config.json"), "rb").read()
    r2 = c.rodar([base, "start", root] + host(root), log_dir=logs, rotulo="a-segunda")
    s2 = c.texto(r2)
    cont.check("segunda instância falha already_locked antes de abrir banco",
               r2.returncode != 0 and "kind=already_locked" in s2 and "unsafe_file" not in s2, s2)
    # configuração inválida não pode ser atingida antes da trava
    with open(os.path.join(root, "config.json"), "w") as f:
        f.write("{invalido")
    os.chmod(os.path.join(root, "config.json"), 0o600)
    r3 = c.rodar([base, "start", root] + host(root), log_dir=logs, rotulo="a-segunda-config")
    cont.check("trava vem antes da configuração",
               r3.returncode != 0 and "kind=already_locked" in c.texto(r3), c.texto(r3))
    with open(os.path.join(root, "config.json"), "wb") as f:
        f.write(cfg_bak)
    os.chmod(os.path.join(root, "config.json"), 0o600)
    assert c.restaurar_permissao(db)
    cont.check("segunda instância não tocou o banco", os.stat(db).st_ino == st_antes.st_ino and os.stat(db).st_size == st_antes.st_size)
    if c.WIN:
        p.kill()
    else:
        os.killpg(p.pid, signal.SIGKILL)
    p.wait(timeout=5)
    logf.close()
    r4 = c.rodar([base, "start", root] + host(root), log_dir=logs, rotulo="a-pos-kill")
    if c.WIN:
        cont.check("logo após TerminateProcess a nova instância adquire a trava",
                   r4.returncode == 0 and "START_OK" in c.texto(r4), c.texto(r4))
    else:
        cont.check("logo após kill -9 a nova instância adquire a trava",
                   r4.returncode == 0 and "START_OK" in c.texto(r4), c.texto(r4))

    # 7. encerramento limpo curto e reabertura imediata
    r5 = c.rodar([base, "hold", root] + host(root) + ["--hold-ms", "100"],
                 log_dir=logs, rotulo="a-hold-curto")
    s5 = c.texto(r5)
    cont.check("hold sai limpo soltando banco e trava",
               r5.returncode == 0 and "START_OK" in s5 and "READY" in s5 and "SHUTDOWN_OK" in s5, s5)
    r6 = c.rodar([base, "start", root] + host(root), log_dir=logs, rotulo="a-pos-hold")
    cont.check("trava livre imediatamente após encerramento limpo",
               r6.returncode == 0 and "START_OK" in c.texto(r6), c.texto(r6))

    # 8. caminho com espaço e acento
    parent_esp = os.path.join(work, "a", "espaco e acento ç")
    os.makedirs(parent_esp, exist_ok=True)
    root_esp, _ = c.preparar_raiz(os.path.join(parent_esp, "t3base"), parent_esp, 49290, base=base)
    r = c.rodar([base, "create", root_esp], log_dir=logs, rotulo="a-create-acento")
    s = c.texto(r)
    ok_cria = r.returncode == 0 and "CREATE_OK" in s
    r = c.rodar([base, "start", root_esp] + host(root_esp), log_dir=logs, rotulo="a-start-acento")
    s2 = c.texto(r)
    cont.check("caminho com espaço e acento: create e start funcionam",
               ok_cria and r.returncode == 0 and "START_OK" in s2 and "SHUTDOWN_OK" in s2, f"create={s} start={s2}")

    # 9. (só Windows) parada limpa por CTRL_BREAK (Signal.Quit), além de CTRL_C
    if c.WIN:
        log_cb = os.path.join(logs, "a-ctrl-break.log")
        logf = open(log_cb, "w")
        p = subprocess.Popen([base, "hold", root] + host(root) + ["--hold-ms", "60000"],
                             stdout=logf, stderr=subprocess.STDOUT,
                             creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        pronto = False
        for _ in range(200):
            try:
                with open(log_cb, errors="replace") as f:
                    if "READY" in f.read():
                        pronto = True
                        break
            except OSError:
                pass
            time.sleep(0.05)
        p.send_signal(signal.CTRL_BREAK_EVENT)
        try:
            rc_cb = p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
            rc_cb = 999
        logf.close()
        with open(log_cb, errors="replace") as f:
            s_cb = f.read()
        r7 = c.rodar([base, "start", root] + host(root), log_dir=logs, rotulo="a-pos-ctrl-break")
        cont.check("CTRL_BREAK encerra hold limpo (rc=0, SHUTDOWN_OK) e libera a trava",
                   pronto and rc_cb == 0 and "SHUTDOWN_OK" in s_cb and r7.returncode == 0 and "START_OK" in c.texto(r7),
                   f"pronto={pronto} rc={rc_cb} saida={s_cb[-200:]} pos={c.texto(r7)[-160:]}")
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
