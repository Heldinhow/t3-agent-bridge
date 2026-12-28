#!/usr/bin/env python3
"""Parte C: kill -9 em cada etapa da renovação (antes de emitir, depois de emitir,
depois do commit, antes de revogar), 10 vezes por etapa e por token."""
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
    ap.add_argument("--t3iso", required=True)
    ap.add_argument("--aprovar", required=True)
    ap.add_argument("--port", type=int, default=49211)
    ap.add_argument("--token", choices=["operate", "mcp"], default="operate")
    a = ap.parse_args()
    os.umask(0o077)
    work = a.work
    tok = a.token
    logs = os.path.join(work, "logs")
    w = os.path.join(work, f"c-{tok}")
    os.makedirs(w, exist_ok=True)
    cont = c.Contador(f"C-{tok}")
    port = a.port
    base_url = f"http://127.0.0.1:{port}"
    base_dir = os.path.join(w, "t3base")
    root = os.path.join(w, "raiz")
    home = os.path.join(w, "home")
    tmp = os.path.join(w, "tmp")
    for d in (home, tmp):
        os.makedirs(d, exist_ok=True)
    c.preparar_pasta_privada(root, a.base)
    revoke_marker = os.path.join(w, "revoke-operate.marker")
    revoke_flag = os.path.join(w, "revoke-ativo")
    cli = c.criar_wrapper(os.path.join(w, "cli"), a.t3iso, base_dir,
                          pause_marker=revoke_marker, pause_flag_file=revoke_flag)
    c.criar_config(root, port, cli)
    db = os.path.join(root, "ponte.sqlite")
    nome = "killtest"
    args = c.args_base(root, home, base_dir, tmp, nome)
    base = a.base
    t3 = None
    try:
        t3 = c.iniciar_t3(a.t3iso, base_dir, port, os.path.join(logs, f"c-{tok}-t3.log"))
        cont.check("T3 isolado pronto", c.esperar_t3(port))
        cont.check("CLI enxerga o T3", c.esperar_cli(a.t3iso, base_dir))
        r = c.rodar([base, "create", root], log_dir=logs, rotulo=f"c-{tok}-create")
        cont.check("criar banco", r.returncode == 0, c.texto(r))
        rc, saida, apr, _ = c.executar_com_aprovacao(
            base, ["login-mcp"] + args, os.path.join(logs, f"c-{tok}-login-mcp.log"),
            a.aprovar, a.t3iso, base_dir, base_url)
        cont.check("login MCP inicial", rc == 0 and "SAVE_OK kind=mcp" in saida, f"rc={rc} apr={apr}")
        r = c.rodar([base, "issue-operate"] + args, log_dir=logs, rotulo=f"c-{tok}-issue-op")
        cont.check("emissão operação inicial", r.returncode == 0 and "SAVE_OK kind=operate" in r.stdout, c.texto(r))
        c.inventariar(work, db, f"c-{tok}")

        def esperar_marker(path, timeout=15.0):
            fim = time.time() + timeout
            while time.time() < fim:
                if os.path.exists(path):
                    return True
                time.sleep(0.02)
            return False

        def esperar_auth_url(log_path, timeout=15.0):
            fim = time.time() + timeout
            while time.time() < fim:
                try:
                    with open(log_path, errors="replace") as f:
                        for line in f:
                            if line.startswith("AUTH_URL "):
                                return line.strip().split(" ", 1)[1]
                except OSError:
                    pass
                time.sleep(0.05)
            return ""

        def verify():
            r = c.rodar([base, "verify-stored"] + args, log_dir=logs, rotulo=f"c-{tok}-verify")
            s = c.texto(r)
            return r.returncode == 0 and "VERIFY mcp=Accepted operate=Accepted operate_ws=ok" in s, s

        token_kinds = [tok]
        stages = ["before-issue", "after-issue", "after-commit", "before-revoke"]
        repeticoes = 10
        for kind in token_kinds:
            for stage in stages:
                kills = 0
                saved_ok = 0
                orphans_ok = 0
                for i in range(repeticoes):
                    marker = os.path.join(w, f"kill-{kind}-{stage}-{i}.marker")
                    if kind == "operate" and stage == "before-revoke":
                        marker = revoke_marker
                    try:
                        os.remove(marker)
                    except OSError:
                        pass
                    try:
                        os.remove(revoke_marker)
                    except OSError:
                        pass
                    if kind == "operate" and stage == "before-revoke":
                        open(revoke_flag, "w").write("1")
                    else:
                        try:
                            os.remove(revoke_flag)
                        except OSError:
                            pass
                    log_path = os.path.join(logs, f"c-{tok}-kill-{kind}-{stage}-{i}.log")
                    cmd = [base, "renew-" + ("mcp" if kind == "mcp" else "operate")] + args + [
                        "--pause", stage, "--marker", marker, "--pause-ms", "30000",
                    ]
                    logf = open(log_path, "w")
                    kw = {} if c.WIN else {"start_new_session": True}
                    p = subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT, **kw)
                    chegou = False
                    try:
                        if kind == "mcp" and stage != "before-issue":
                            url = esperar_auth_url(log_path, timeout=15.0)
                            if url:
                                subprocess.run(
                                    [sys.executable, a.aprovar, "--t3iso", a.t3iso,
                                     "--base-dir", base_dir, "--base", base_url,
                                     "--authorize-url", url],
                                    capture_output=True, text=True, timeout=30,
                                )
                        chegou = esperar_marker(marker, timeout=15.0)
                    finally:
                        if c.WIN:
                            try:
                                p.kill()
                            except Exception:
                                pass
                        else:
                            try:
                                os.killpg(p.pid, signal.SIGKILL)
                            except (ProcessLookupError, PermissionError):
                                try:
                                    p.kill()
                                except Exception:
                                    pass
                        if kind == "operate" and stage == "before-revoke":
                            try:
                                if c.WIN:
                                    # PID gravado é o winpid do shell da CLI; confere existência e hora
                                    # de criação antes de encerrar (nunca por nome).
                                    for _ in range(10):
                                        try:
                                            wp = int(open(revoke_marker).read().strip())
                                            break
                                        except Exception:
                                            wp = 0
                                            time.sleep(0.05)
                                    if wp > 0 and c.tok.pid_vivo_arquivo(revoke_marker, folga_s=30.0)[0]:
                                        c.tok.matar_pid(wp)
                                else:
                                    wpid = int(open(revoke_marker).read().strip())
                                    try:
                                        os.killpg(wpid, signal.SIGKILL)
                                    except (ProcessLookupError, PermissionError):
                                        try:
                                            os.kill(wpid, signal.SIGKILL)
                                        except OSError:
                                            pass
                            except Exception:
                                pass
                        try:
                            p.wait(timeout=5)
                        except Exception:
                            pass
                        logf.close()
                        try:
                            with open(log_path, "r", errors="replace") as _lf:
                                c.anunciar_list_failed(_lf.read(), os.path.basename(log_path))
                        except OSError:
                            pass
                        try:
                            os.remove(revoke_flag)
                        except OSError:
                            pass
                    if not chegou:
                        cont.check(f"kill {kind} {stage} #{i} alcançou o marco", False, log_path)
                        continue
                    kills += 1
                    ok_v, saida_v = verify()
                    if ok_v:
                        saved_ok += 1
                    else:
                        cont.check(f"kill {kind} {stage} #{i} token salvo funciona", False, saida_v[-300:])
                    status, ids = c.parse_orphans(saida_v)
                    if kind == "operate":
                        salva = c.sessao_arquivo_db(db).get("t3-operate")
                        if stage == "before-issue":
                            ok_o = status == "listed" and ids == []
                        else:
                            ok_o = status == "listed" and len(ids) == 1 and ids[0] != salva
                        if ok_o:
                            orphans_ok += 1
                        else:
                            cont.check(f"kill operate {stage} #{i} orfa identificada", False,
                                       f"status={status} ids={ids} salva={salva}")
                        for sid in ids:
                            if sid != salva and not c.revogar_sessao(a.t3iso, base_dir, sid):
                                cont.check(f"kill operate {stage} #{i} limpeza de orfa", False, sid)
                    else:
                        ok_o = status == "listed" and ids == []
                        if ok_o:
                            orphans_ok += 1
                        else:
                            cont.check(f"kill mcp {stage} #{i} sem orfa de operacao", False,
                                       f"status={status} ids={ids}")
                    c.inventariar(work, db, f"c-{tok}")
                cont.check(f"{kind} {stage}: {kills}/{repeticoes} kills alcançaram o marco",
                           kills == repeticoes, f"{kills}")
                cont.check(f"{kind} {stage}: {saved_ok}/{repeticoes} reinícios com token salvo funcionando",
                           saved_ok == repeticoes, f"{saved_ok}")
                cont.check(f"{kind} {stage}: {orphans_ok}/{repeticoes} checagens de órfã/sem órfã corretas",
                           orphans_ok == repeticoes, f"{orphans_ok}")
                print(f"KILL_STATS token={kind} stage={stage} kills={kills} saved_ok={saved_ok} orphan_ok={orphans_ok}", flush=True)
    finally:
        c.parar_t3(t3)
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
