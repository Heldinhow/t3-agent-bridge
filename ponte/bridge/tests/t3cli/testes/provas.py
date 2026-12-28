#!/usr/bin/env python3
"""Provas do modulo t3cli: vetores fixos de build_call/classify e CLI falso nativo."""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time

WIN = os.name == "nt"


class C:
    def __init__(self):
        self.ok = 0
        self.fal = 0

    def check(self, label, cond, detalhe=""):
        if cond:
            print(f"CHECK OK: {label}", flush=True)
            self.ok += 1
        else:
            print(f"CHECK FALHOU: {label}" + (f" | {detalhe}" if detalhe else ""), flush=True)
            self.fal += 1
        return bool(cond)

    def info(self, texto):
        print(f"INFO: {texto}", flush=True)

    def fim(self):
        print(f"RESUMO t3cli check_ok={self.ok} check_falhou={self.fal}", flush=True)
        if self.fal == 0:
            print("RESULTADO GERAL: TODOS OS CHECKS PASSARAM", flush=True)
            return 0
        print("RESULTADO GERAL: HA FALHAS", flush=True)
        return 1


def rodar(args, timeout=30, env=None):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)


def parse_result_line(line):
    line = line.strip()
    if line.startswith("RAN "):
        m = re.match(r"ok=(true|false) exit_code=(-?\d+|-) truncated=(true|false) error_b64=(\S*) stdout_b64=(\S*) stderr_b64=(\S*)$", line[4:])
        if not m:
            return {"kind": "ran", "raw": line}
        err = None if m.group(4) == "-" else base64.b64decode(m.group(4)).decode("utf-8", "replace")
        out = base64.b64decode(m.group(5)).decode("utf-8", "replace")
        serr = base64.b64decode(m.group(6)).decode("utf-8", "replace")
        code = None if m.group(2) == "-" else int(m.group(2))
        return {"kind": "ran", "ok": m.group(1) == "true", "exit_code": code,
                "truncated": m.group(3) == "true", "error": err,
                "stdout": out, "stderr": serr}
    if line.startswith("FAILED error="):
        return {"kind": "failed", "error": line[len("FAILED error="):]}
    return {"kind": "?", "raw": line}


def hexarg(s):
    b = s.encode("utf-8")
    return b.hex() if len(b) > 0 else "-"


def vetores():
    """(label, args, esperado_ok, esperado, wait) com vetores fixos do spec 3.4/6.4."""
    V = []
    def ok(label, args, argv, stdin=None, wait=False):
        V.append({"label": label, "args": args, "ok": True, "argv": argv,
                  "stdin": stdin, "wait": wait})
    def bad(label, args):
        V.append({"label": label, "args": args, "ok": False})

    ok("start_min", ["start", "p1", "oi"], ["thread", "start", "p1", "-", "--json"], "oi")
    ok("start_abs_title", ["start", "/p", "mensagem", "--title", "Titulo"],
       ["thread", "start", "/p", "-", "--title", "Titulo", "--json"], "mensagem")
    ok("start_worktree_branch_wait", ["start", "p1", "msg", "--worktree", "main", "--branch", "feature/x-1.2", "--wait"],
       ["thread", "start", "p1", "-", "--worktree", "main", "--branch", "feature/x-1.2", "--wait", "--json"], "msg", True)
    ok("start_todos", ["start", "p1", "msg", "--title", "t", "--worktree", "ref", "--branch", "br", "--wait"],
       ["thread", "start", "p1", "-", "--title", "t", "--worktree", "ref", "--branch", "br", "--wait", "--json"], "msg", True)
    ok("start_ordem_preservada", ["start", "p1", "msg", "--wait", "--title", "t"],
       ["thread", "start", "p1", "-", "--wait", "--title", "t", "--json"], "msg", True)
    ok("start_branch_antes_worktree", ["start", "p1", "msg", "--branch", "br", "--worktree", "ref"],
       ["thread", "start", "p1", "-", "--branch", "br", "--worktree", "ref", "--json"], "msg")
    ok("start_unicode", ["start", "p1", "olá café", "--title", "Título"],
       ["thread", "start", "p1", "-", "--title", "Título", "--json"], "olá café")
    ok("start_msg_dash", ["start", "p1", "--nao-e-flag"],
       ["thread", "start", "p1", "-", "--json"], "--nao-e-flag")
    ok("start.path_500", ["start", "p1", "oi", "--worktree", "r"],
       ["thread", "start", "p1", "-", "--worktree", "r", "--json"], "oi")
    p500 = "/" + "a" * 499
    ok("start_abs_500", ["start", p500, "oi"], ["thread", "start", p500, "-", "--json"], "oi")
    m20000 = "m" * 20000
    ok("start_msg_20000", ["start", "p1", m20000], ["thread", "start", "p1", "-", "--json"], m20000)
    t200 = "t" * 200
    ok("start_title_200", ["start", "p1", "oi", "--title", t200],
       ["thread", "start", "p1", "-", "--title", t200, "--json"], "oi")
    id200 = "a" * 200
    ok("start_id_200", ["start", id200, "oi"], ["thread", "start", id200, "-", "--json"], "oi")
    ok("start_project_chars", ["start", "p:1%2.3_4-5", "oi"], ["thread", "start", "p:1%2.3_4-5", "-", "--json"], "oi")
    ref100 = "a" * 100
    ok("start_ref_100", ["start", "p1", "oi", "--worktree", ref100],
       ["thread", "start", "p1", "-", "--worktree", ref100, "--json"], "oi")
    ok("start_ref_dots", ["start", "p1", "oi", "--worktree", "v1.0", "--branch", "a/b_c-d"],
       ["thread", "start", "p1", "-", "--worktree", "v1.0", "--branch", "a/b_c-d", "--json"], "oi")
    ok("send_min", ["send", "t1", "oi"], ["thread", "send", "t1", "-", "--json"], "oi")
    ok("send_wait", ["send", "t1", "oi", "--wait"], ["thread", "send", "t1", "-", "--wait", "--json"], "oi", True)
    ok("send_msg_wait", ["send", "t1", "--wait"], ["thread", "send", "t1", "-", "--json"], "--wait")
    ok("show", ["show", "t1"], ["thread", "show", "t1", "--json"])
    ok("show_id_chars", ["show", "a:b%c.d_e-f"], ["thread", "show", "a:b%c.d_e-f", "--json"])
    ok("list_id", ["list", "p1"], ["thread", "list", "--project", "p1", "--json"])
    ok("list_abs", ["list", "/proj/x"], ["thread", "list", "--project", "/proj/x", "--json"])
    ok("add_project", ["add-project", "/p"], ["project", "add", "/p"])
    ok("add_project_title", ["add-project", "/p x", "--title", "Meu Projeto"],
       ["project", "add", "/p x", "--title", "Meu Projeto"])
    p500b = "/" + "p" * 499
    ok("add_project_500", ["add-project", p500b], ["project", "add", p500b])

    bad("sem_args", [])
    bad("cmd_desconhecido", ["settle", "t1"])
    bad("start_so_projeto", ["start", "p1"])
    bad("start_sem_nada", ["start"])
    bad("start_projeto_relativo", ["start", "p/1", "oi"])
    bad("start_projeto_vazio", ["start", "", "oi"])
    bad("start_projeto_espaco", ["start", "p 1", "oi"])
    bad("start_projeto_201", ["start", "a" * 201, "oi"])
    bad("start_projeto_dash", ["start", "-p", "oi"])
    bad("start_abs_501", ["start", "/" + "a" * 500, "oi"])
    bad("start_abs_controle", ["start", "/p\nx", "oi"])
    bad("start_msg_vazia", ["start", "p1", ""])
    bad("start_msg_espacos", ["start", "p1", "   \t\n"])
    bad("start_msg_nul", ["start", "p1", "a\u0000b"])
    bad("start_msg_20001", ["start", "p1", "m" * 20001])
    bad("start_title_vazio", ["start", "p1", "oi", "--title", ""])
    bad("start_title_espacos", ["start", "p1", "oi", "--title", "  "])
    bad("start_title_dash", ["start", "p1", "oi", "--title", "-x"])
    bad("start_title_controle", ["start", "p1", "oi", "--title", "a\nb"])
    bad("start_title_201", ["start", "p1", "oi", "--title", "t" * 201])
    bad("start_title_sem_valor", ["start", "p1", "oi", "--title"])
    bad("start_worktree_dash", ["start", "p1", "oi", "--worktree", "-x"])
    bad("start_worktree_ponto", ["start", "p1", "oi", "--worktree", ".x"])
    bad("start_worktree_under", ["start", "p1", "oi", "--worktree", "_x"])
    bad("start_worktree_slash", ["start", "p1", "oi", "--worktree", "/x"])
    bad("start_worktree_fim_slash", ["start", "p1", "oi", "--worktree", "x/"])
    bad("start_worktree_fim_ponto", ["start", "p1", "oi", "--worktree", "x."])
    bad("start_worktree_lock", ["start", "p1", "oi", "--worktree", "x.lock"])
    bad("start_worktree_2pontos", ["start", "p1", "oi", "--worktree", "a..b"])
    bad("start_worktree_2barras", ["start", "p1", "oi", "--worktree", "a//b"])
    bad("start_worktree_espaco", ["start", "p1", "oi", "--worktree", "a b"])
    bad("start_worktree_101", ["start", "p1", "oi", "--worktree", "a" * 101])
    bad("start_worktree_vazio", ["start", "p1", "oi", "--worktree", ""])
    bad("start_worktree_sem_valor", ["start", "p1", "oi", "--worktree"])
    bad("start_branch_sem_worktree", ["start", "p1", "oi", "--branch", "br"])
    bad("start_branch_invalido", ["start", "p1", "oi", "--worktree", "r", "--branch", "a..b"])
    bad("start_branch_sem_valor", ["start", "p1", "oi", "--worktree", "r", "--branch"])
    bad("start_title_duplicado", ["start", "p1", "oi", "--title", "a", "--title", "b"])
    bad("start_worktree_duplicado", ["start", "p1", "oi", "--worktree", "a", "--worktree", "b"])
    bad("start_branch_duplicado", ["start", "p1", "oi", "--worktree", "a", "--branch", "b", "--branch", "c"])
    bad("start_wait_duplicado", ["start", "p1", "oi", "--wait", "--wait"])
    bad("start_arg_desconhecido", ["start", "p1", "oi", "--base-dir", "/x"])
    bad("start_json_recusado", ["start", "p1", "oi", "--json"])
    bad("start_extra_posicional", ["start", "p1", "oi", "extra"])
    bad("send_faltam_args", ["send", "t1"])
    bad("send_thread_relativo", ["send", "../x", "oi"])
    bad("send_thread_dash", ["send", "-x", "oi"])
    bad("send_thread_201", ["send", "a" * 201, "oi"])
    bad("send_thread_espaco", ["send", "a b", "oi"])
    bad("send_msg_vazia", ["send", "t1", ""])
    bad("send_msg_espacos", ["send", "t1", "  "])
    bad("send_msg_nul", ["send", "t1", "a\u0000b"])
    bad("send_msg_20001", ["send", "t1", "m" * 20001])
    bad("send_wait_duplicado", ["send", "t1", "oi", "--wait", "--wait"])
    bad("send_title_recusado", ["send", "t1", "oi", "--title", "t"])
    bad("send_extra_posicional", ["send", "t1", "oi", "extra"])
    bad("show_sem_id", ["show"])
    bad("show_2_ids", ["show", "t1", "t2"])
    bad("show_thread_invalido", ["show", "../x"])
    bad("show_wait_recusado", ["show", "t1", "--wait"])
    bad("show_json_recusado", ["show", "t1", "--json"])
    bad("list_sem_projeto", ["list"])
    bad("list_2", ["list", "p1", "p2"])
    bad("list_projeto_relativo", ["list", "p/1"])
    bad("list_wait_recusado", ["list", "p1", "--wait"])
    bad("add_sem_path", ["add-project"])
    bad("add_relativo", ["add-project", "rel"])
    bad("add_vazio", ["add-project", ""])
    bad("add_501", ["add-project", "/" + "p" * 500])
    bad("add_json_recusado", ["add-project", "/p", "--json"])
    bad("add_extra_posicional", ["add-project", "/p", "extra"])
    bad("add_worktree_recusado", ["add-project", "/p", "--worktree", "r"])
    bad("add_title_duplicado", ["add-project", "/p", "--title", "a", "--title", "b"])
    bad("add_title_sem_valor", ["add-project", "/p", "--title"])
    return V


def parte_vetores(binario, work, c):
    V = vetores()
    batch = os.path.join(work, "vetores.txt")
    with open(batch, "w", encoding="utf-8") as f:
        for v in V:
            campos = [v["label"]] + [hexarg(a) for a in v["args"]]
            f.write("|".join(campos) + "\n")
    r = rodar([binario, "build-batch", "--file", batch], timeout=30)
    linhas = [l for l in (r.stdout or "").splitlines() if l.strip()]
    resultados = {}
    for l in linhas:
        try:
            o = json.loads(l)
            resultados[o.get("label")] = o
        except Exception:
            pass
    erros_validos = []
    erros_recusados = []
    erros_class = []
    for v in V:
        got = resultados.get(v["label"])
        if got is None:
            erros_validos.append(f"{v['label']}:ausente")
            continue
        esperado_cl = "refused" if not v["ok"] else ("waiting" if v["wait"] else "quick")
        if got.get("classify") != esperado_cl:
            erros_class.append(f"{v['label']}:cl={got.get('classify')}")
        if v["ok"]:
            if not got.get("ok") or got.get("argv") != v["argv"] or got.get("stdin") != v["stdin"] or got.get("wait") != v["wait"]:
                erros_validos.append(f"{v['label']}:got={str(got)[:160]}")
        else:
            if got.get("ok") or got.get("classify") != "refused" or not got.get("refuse_reason"):
                erros_recusados.append(f"{v['label']}:got={str(got)[:120]}")
    nval = len([v for v in V if v["ok"]])
    nrec = len([v for v in V if not v["ok"]])
    c.check("build.validos", len(erros_validos) == 0, f"n={nval} erros={erros_validos[:3]}")
    c.check("build.recusados", len(erros_recusados) == 0, f"n={nrec} erros={erros_recusados[:3]}")
    c.check("classify.vetores", len(erros_class) == 0, f"erros={erros_class[:3]}")

    # prefixo antigo e recusas fora do padrao hellt3w.py
    def cl(argv):
        rr = rodar([binario, "classify-argv"] + argv, timeout=10)
        return (rr.stdout or "").strip()
    c.check("classify.argv_antigo_ok",
            cl(["python3", "hellt3w.py", "show", "t1"]) == "QUICK"
            and cl(["python3", "hellt3w.py", "start", "p1", "oi", "--wait"]) == "WAITING"
            and cl(["python3", "hellt3w.py", "send", "t1", "oi"]) == "QUICK", "classificacao")
    recusas = [
        ["sh", "-c", "id"], ["python3", "-c", "x"], ["python3", "/tmp/hellt3w.py", "show", "t1"],
        ["/usr/bin/python3", "hellt3w.py", "show", "t1"], ["python3", "../hellt3w.py", "show", "t1"],
        ["python3"], ["python3", "hellt3w.py"], ["python3", "hellt3w.py", "settle", "t1"],
        ["python3", "hellt3w.py", "start", "p1", "oi", "--base-dir", "/x"],
    ]
    ruins = [a for a in recusas if not cl(a).startswith("REFUSED")]
    c.check("classify.argv_antigo_recusado", len(ruins) == 0, str(ruins[:2]))
    c.info(f"vetores validos={nval} recusados={nrec}")


def b64(s):
    return base64.b64encode(s.encode("utf-8")).decode("ascii")


def escrever_cfg(cfg_path, record, exit_code=0, stdout="", stderr="", sleep_ms=0, big_stdout=0, marker=False):
    with open(cfg_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"record={record}\n")
        f.write(f"exit={exit_code}\n")
        f.write(f"stdout_b64={b64(stdout)}\n")
        f.write(f"stderr_b64={b64(stderr)}\n")
        f.write(f"sleep_ms={sleep_ms}\n")
        f.write(f"big_stdout={big_stdout}\n")
        if marker:
            f.write("marker=1\n")


def parte_execucao(binario, work, c):
    base = os.path.join(work, "tc")
    home = os.path.join(base, "home")
    t3home = os.path.join(base, "t3home")
    tmp = os.path.join(base, "tmp")
    cwd = os.path.join(base, "cwd")
    for d in (home, t3home, tmp, cwd):
        os.makedirs(d, exist_ok=True)
    fake = os.path.join(base, "fake_cli.exe" if WIN else "fake_cli")
    shutil.copy2(binario, fake)
    if not WIN:
        os.chmod(fake, 0o755)
    cfg_path = fake + ".cfg"
    rec_path = os.path.join(base, "record.json")

    def norm(p):
        return os.path.normcase(os.path.realpath(p))

    def hpaths():
        if WIN:
            return dict(home=home.replace("\\", "/"), t3home=t3home.replace("\\", "/"),
                        tmp=tmp.replace("\\", "/"), cwd=cwd.replace("\\", "/"))
        return dict(home=home, t3home=t3home, tmp=tmp, cwd=cwd)

    hp = hpaths()

    def env_esperado():
        if WIN:
            return {
                "HOME": hp["home"], "USERPROFILE": hp["home"],
                "APPDATA": hp["home"] + "/AppData/Roaming",
                "LOCALAPPDATA": hp["home"] + "/AppData/Local",
                "TEMP": hp["tmp"], "TMP": hp["tmp"], "T3CODE_HOME": hp["t3home"],
                "SystemRoot": "C:\\Windows", "windir": "C:\\Windows", "SystemDrive": "C:",
                "OS": "Windows_NT", "ComSpec": "C:\\Windows\\System32\\cmd.exe",
                "PATHEXT": ".COM;.EXE;.BAT;.CMD",
                "PATH": "C:\\Windows\\System32;C:\\Windows",
                "XDG_CACHE_HOME": hp["tmp"] + "/cache",
            }
        return {
            "HOME": hp["home"], "T3CODE_HOME": hp["t3home"], "PATH": "/usr/bin:/bin",
            "TMPDIR": hp["tmp"], "LANG": "C",
        }

    def rodar_run(cli, raw_argv, timeout_ms=5000, max_output=200000, timeout_outer=15, extra_env=None):
        args = [binario, "run", "--cli", cli, "--home", hp["home"], "--t3-home", hp["t3home"],
                "--tmp", hp["tmp"], "--cwd", hp["cwd"], "--timeout-ms", str(timeout_ms),
                "--max-output", str(max_output), "--"] + raw_argv
        env = dict(os.environ)
        env["T3CLI_PROVA_SEGREDO"] = "valor-que-nao-pode-vazar"
        if extra_env:
            env.update(extra_env)
        r = rodar(args, timeout=timeout_outer, env=env)
        line = [l for l in (r.stdout or "").splitlines() if l.strip()]
        return parse_result_line(line[-1] if line else ""), r

    def ler_registro():
        try:
            with open(rec_path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    # 1. start com metacaracteres de shell, ambiente minimo, stdin exato, stdout/stderr
    marker_path = os.path.join(cwd, "cwd_marker.txt")
    if os.path.exists(marker_path):
        os.remove(marker_path)
    escrever_cfg(cfg_path, rec_path, 0, "saida-ok\n", "aviso-ok\n", marker=True)
    msg = "alpha; $(id); `id`; $HOME & | > <\nlinha 2 café"
    res, r = rodar_run(fake, ["python3", "hellt3w.py", "start", "p1", msg, "--title", "Alpha", "--wait"])
    rec = ler_registro()
    c.check("exec.start_ok", res.get("kind") == "ran" and res.get("ok") is True and res.get("exit_code") == 0
            and res.get("truncated") is False and res.get("error") is None
            and res.get("stdout") == "saida-ok\n" and res.get("stderr") == "aviso-ok\n",
            f"res={str(res)[:220]} rc={r.returncode}")
    c.check("exec.start_argv_stdin", rec is not None
            and rec.get("argv") == ["thread", "start", "p1", "-", "--title", "Alpha", "--wait", "--json"]
            and base64.b64decode(rec.get("stdin_b64", "")).decode("utf-8") == msg
            and msg not in " ".join(rec.get("argv", [])),
            str(rec.get("argv") if rec else None))
    env_rec = dict(x.split("=", 1) for x in (rec or {}).get("env", []) if "=" in x)
    c.check("exec.ambiente_minimo", env_rec == env_esperado() and "T3CLI_PROVA_SEGREDO" not in env_rec,
            f"chaves={sorted(env_rec.keys())} esperado={sorted(env_esperado().keys())}")
    c.check("exec.cwd_neutro", os.path.isfile(marker_path), "cwd_marker.txt nao apareceu no cwd configurado")
    c.check("exec.sem_shell", "valor-que-nao-pode-vazar" not in (r.stdout or "") + (r.stderr or "")
            and "$(id)" not in json.dumps((rec or {}).get("env", [])), "segredo/shell")

    # 2. send --wait com exit 7 e saida/erro repassados
    escrever_cfg(cfg_path, rec_path, 7, "s7-saida", "e7-erro")
    res, _ = rodar_run(fake, ["python3", "hellt3w.py", "send", "t1", "oi", "--wait"])
    rec = ler_registro()
    c.check("exec.exit_code_repassado", res.get("kind") == "ran" and res.get("ok") is False
            and res.get("exit_code") == 7 and res.get("error") is None
            and res.get("stdout") == "s7-saida" and res.get("stderr") == "e7-erro"
            and rec is not None and rec.get("argv") == ["thread", "send", "t1", "-", "--wait", "--json"]
            and base64.b64decode(rec.get("stdin_b64", "")).decode("utf-8") == "oi",
            f"res={str(res)[:200]} argv={(rec or {}).get('argv')}")

    # 3. show/list/add-project: sem stdin (DEVNULL), argv corretos
    for label, raw, argv_esp in [
        ("show", ["python3", "hellt3w.py", "show", "t1"], ["thread", "show", "t1", "--json"]),
        ("list", ["python3", "hellt3w.py", "list", "p1"], ["thread", "list", "--project", "p1", "--json"]),
        ("add_project", ["python3", "hellt3w.py", "add-project", "/p", "--title", "T"],
         ["project", "add", "/p", "--title", "T"]),
    ]:
        escrever_cfg(cfg_path, rec_path, 0, "ok-" + label, "")
        res, _ = rodar_run(fake, raw)
        rec = ler_registro()
        c.check(f"exec.{label}", res.get("ok") is True and res.get("exit_code") == 0
                and rec is not None and rec.get("argv") == argv_esp
                and base64.b64decode(rec.get("stdin_b64", "")) == b"",
                f"argv={(rec or {}).get('argv')} stdin={(rec or {}).get('stdin_b64')} res={str(res)[:120]}")

    # 4. saida grande: trunca no limite da command_folder e marca truncated
    escrever_cfg(cfg_path, rec_path, 0, "", "e", big_stdout=300000)
    res, _ = rodar_run(fake, ["python3", "hellt3w.py", "show", "t1"], max_output=1000)
    c.check("exec.limite_saida", res.get("ok") is True and res.get("exit_code") == 0
            and res.get("truncated") is True and len(res.get("stdout", "")) == 1000
            and res.get("stdout") == "x" * 1000 and res.get("stderr") == "e",
            f"len={len(res.get('stdout',''))} trunc={res.get('truncated')} err={res.get('error')}")

    # 5. timeout: mata o processo, nao pendura, erro claro
    escrever_cfg(cfg_path, rec_path, 0, "nunca", "", sleep_ms=5000)
    t0 = time.time()
    res, _ = rodar_run(fake, ["python3", "hellt3w.py", "start", "p1", "oi"], timeout_ms=300, timeout_outer=10)
    dt = time.time() - t0
    rec = ler_registro()
    c.check("exec.timeout", res.get("kind") == "ran" and res.get("ok") is False
            and res.get("error") is not None and "T3CLI_TIMEOUT" in res.get("error", "")
            and "timeout" in res.get("error", "") and dt < 3.0 and rec is not None,
            f"dt={dt:.2f} res={str(res)[:200]}")

    # 6. executavel ausente ou caminho relativo
    ausente = os.path.join(base, "nao_existe_t3.exe" if WIN else "nao_existe_t3")
    res, _ = rodar_run(ausente, ["python3", "hellt3w.py", "show", "t1"])
    c.check("exec.nao_encontrado", res.get("kind") == "failed"
            and "T3CLI_NOT_FOUND" in res.get("error", ""), str(res)[:200])
    res, _ = rodar_run("relativo/t3.exe", ["python3", "hellt3w.py", "show", "t1"])
    c.check("exec.caminho_relativo_recusado", res.get("kind") == "failed"
            and "T3CLI_REFUSED" in res.get("error", ""), str(res)[:200])

    # 7. classificacao de bytes de controle e caminho .cmd no Windows
    if WIN:
        cmd_path = os.path.join(base, "t3.cmd").replace("\\", "/")
        bat_path = os.path.join(base, "t3.bat").replace("\\", "/")
        open(cmd_path, "w").write("@echo off\r\n")
        open(bat_path, "w").write("@echo off\r\n")
        exe_ok = os.path.join(base, "t3.exe").replace("\\", "/")
        def val(p):
            rr = rodar([binario, "validate", "--cli", p], timeout=10)
            return (rr.stdout or "").strip()
        vcmd = val(cmd_path)
        vbat = val(bat_path)
        vexe = val(exe_ok)
        c.check("windows.cmd_bat_recusados_puro",
                vcmd.startswith("INVALID") and ("batch" in vcmd or ".cmd" in vcmd)
                and vbat.startswith("INVALID") and ("batch" in vbat or ".bat" in vbat)
                and vexe == "VALID", f"cmd={vcmd} bat={vbat} exe={vexe}")
        res, _ = rodar_run(cmd_path, ["python3", "hellt3w.py", "start", "p1", "oi"])
        c.check("windows.cmd_recusado_execucao", res.get("kind") == "failed"
                and "T3CLI_REFUSED" in res.get("error", "")
                and ("batch" in res.get("error", "") or ".cmd" in res.get("error", "")),
                str(res)[:220])
    else:
        c.info("windows.cmd_recusado: pulado fora do Windows")
        rr = rodar([binario, "validate", "--cli", "/usr/bin/true"], timeout=10)
        rr2 = rodar([binario, "validate", "--cli", "relativo/x"], timeout=10)
        c.check("posix.validate_program",
                (rr.stdout or "").strip() == "VALID" and (rr2.stdout or "").strip().startswith("INVALID"),
                (rr.stdout or "").strip() + " / " + (rr2.stdout or "").strip())

    # 8. constantes e canal de segredo
    rc = rodar([binario, "consts"], timeout=10)
    c.check("constantes", (rc.stdout or "").strip().startswith("TIMEOUT_MS=560000"), (rc.stdout or "").strip()[:120])


def main():
    binario = os.path.abspath(sys.argv[1])
    work = os.path.abspath(sys.argv[2])
    os.makedirs(work, exist_ok=True)
    c = C()
    parte_vetores(binario, work, c)
    parte_execucao(binario, work, c)
    return c.fim()


if __name__ == "__main__":
    sys.exit(main())
