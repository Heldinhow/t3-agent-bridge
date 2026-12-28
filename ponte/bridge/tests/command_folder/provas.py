#!/usr/bin/env python3
"""Provas do modulo command_folder (itens a, b, c, e, f, g)."""
import concurrent.futures
import hashlib
import io
import json
import os
import random
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import re
import time
import traceback

BIN = sys.argv[1]
WORK = os.path.realpath(sys.argv[2])
IS_WIN = os.name == "nt"
PYEXE = sys.executable


def readline_timeout(stream, timeout):
    """Le uma linha sem select (pipes do Windows nao sao suportados por select)."""
    box = {"line": ""}
    def rd():
        try:
            box["line"] = stream.readline()
        except Exception:
            box["line"] = ""
    t = threading.Thread(target=rd, daemon=True)
    t.start()
    t.join(timeout)
    return box["line"].strip()


def dacl_aces(path):
    """Numero de ACEs (Windows) visto por icacls; -1 se icacls falhar."""
    r = subprocess.run(["icacls", path], capture_output=True, text=True)
    if r.returncode != 0:
        return -1
    n = 0
    for line in r.stdout.splitlines():
        t = line.strip()
        if t.startswith("Processados") or "processados" in t.lower():
            continue
        if re.search(r"\([A-Z]+\)", t) or "(OI)" in t or "(CI)" in t:
            n += 1
    return n


def matar_pid(pid):
    if IS_WIN:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(1, False, int(pid))
        if h:
            k32.TerminateProcess(h, 1)
            k32.CloseHandle(h)
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def encontrar_original():
    # Apenas caminho explicito por BRIDGE_ORIGINAL; nao varre o diretorio do usuario.
    return os.environ.get("BRIDGE_ORIGINAL", "")


ORIG_BRIDGE = encontrar_original()
SEED_FUZZ = 20261227
# Meta da ponte: 1000 ms. Maquina virtual compartilhada (CI) oscila mais e pode informar outro limite.
PING_P95_MAX_MS = float(os.environ.get("PONTE_PING_P95_MS", "1000"))
SEED_CRASH = 20261227
SEED_MSG = "semente registrada: fuzz=%d crash=%d" % (SEED_FUZZ, SEED_CRASH)


class C:
    def __init__(self, nome):
        self.nome = nome
        self.ok = 0
        self.fal = 0
        self.linhas = []

    def check(self, label, cond, detalhe=""):
        if cond:
            self.ok += 1
            self.linhas.append(f"CHECK OK {self.nome}: {label}")
        else:
            self.fal += 1
            self.linhas.append(f"CHECK FALHOU {self.nome}: {label}" + (f" | {detalhe}" if detalhe else ""))
        return bool(cond)

    def info(self, texto):
        self.linhas.append(f"INFO {self.nome}: {texto}")

    def fim(self):
        self.linhas.append(f"RESUMO {self.nome} check_ok={self.ok} check_falhou={self.fal}")
        self.linhas.append(f"PARTE {self.nome} " + ("OK" if self.fal == 0 else "FALHOU"))
        return 0 if self.fal == 0 else 1


def env_base(home):
    e = dict(os.environ)
    e["HOME"] = home
    return e


def hflags(tools, pyver="3.9.6", extra=None):
    f = ["--tools", tools, "--python", PYEXE, "--pyversion", pyver, "--notify", "off"]
    if extra:
        f += extra
    return f


def run_bin(args, env=None, timeout=30):
    return subprocess.run([BIN] + args, capture_output=True, text=True, timeout=timeout, env=env)


def parse_env(tmpdir, raw, stem="x", tools="", pyver="3.9.6", timeout=15):
    p = os.path.join(tmpdir, f"req-{random.randrange(1 << 60)}.json")
    with open(p, "wb") as f:
        f.write(raw if isinstance(raw, bytes) else raw.encode())
    os.chmod(p, 0o600)
    r = run_bin(["parse-envelope", "--file", p, "--stem", stem] + hflags(tools, pyver), timeout=timeout)
    try:
        o = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        o = {"_raw": r.stdout, "_err": r.stderr, "_rc": r.returncode}
    os.unlink(p)
    return o


def mkdata(root):
    os.makedirs(root, exist_ok=True)
    os.chmod(root, 0o700)
    return root


def mkreq(root, name, obj):
    if isinstance(obj, bytes):
        data = obj
    elif isinstance(obj, str):
        data = obj.encode()
    else:
        data = json.dumps(obj).encode()
    inbox = os.path.join(root, "inbox")
    tmp = os.path.join(inbox, "." + name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
    os.chmod(tmp, 0o600)
    os.replace(tmp, os.path.join(inbox, name))


def outbox_json(root, rid, timeout=10.0):
    p = os.path.join(root, "outbox", f"{rid}.json")
    fim = time.time() + timeout
    while time.time() < fim:
        if os.path.exists(p):
            try:
                return json.loads(open(p).read())
            except Exception:
                time.sleep(0.005)
                continue
        time.sleep(0.01)
    return None


def start_daemon(data, tools, pyver="3.9.6", extra=None, env=None, home=""):
    args = [BIN, "daemon", "--data", data] + hflags(tools, pyver, extra)
    kw = {}
    if IS_WIN:
        # grupo proprio para CTRL_BREAK_EVENT chegar so a este daemon
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         env=env if env is not None else env_base(home or data), **kw)
    line = readline_timeout(p.stdout, 10.0)
    if line == "":
        p.kill()
        raise RuntimeError("daemon nao mostrou watching")
    if "watching" not in line:
        line2 = readline_timeout(p.stdout, 3.0)
        line = line + "|" + line2
    return p, line


def stop_daemon(p, timeout=5.0):
    t0 = time.time()
    if p.poll() is None:
        if IS_WIN:
            # CTRL_BREAK = Signal.Quit no Windows; o daemon escuta Quit e encerra graciosamente
            p.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            p.send_signal(signal.SIGTERM)
    try:
        rc = p.wait(timeout=timeout)
        dt = time.time() - t0
        return True, rc, dt
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        return False, (-1 if IS_WIN else -9), time.time() - t0


def pid_vivo(pid):
    if IS_WIN:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return False
        code = ctypes.c_ulong(0)
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


# ---------------------------------------------------------------- parte a

def parte_a(work):
    c = C("a")
    base = mkdata(os.path.join(work, "a"))
    tools = os.path.join(base, "tools")
    os.makedirs(tools, exist_ok=True)
    os.chmod(tools, 0o700)
    tmpd = os.path.join(base, "tmp")
    os.makedirs(tmpd, exist_ok=True)

    # --- Allowlist.test_allowed / test_refused
    R = ["python3", "hellt3r.py"]
    A = ["python3", "hellt3a.py"]
    W = ["python3", "hellt3w.py"]
    allowed = [
        ["bridge-ping"], R + ["schema"], R + ["health"], R + ["status"],
        A + ["issue-token"], A + ["pending"], A + ["renew"],
        A + ["answer", "runtime-request:a:b%3Ac", "approve", "--user-approved"],
        A + ["answer", "r1", "deny", "--user-approved"], A + ["answer", "r1", "Postgres"],
        W + ["start", "/p", "oi", "--wait"], W + ["send", "t1", "oi"],
        W + ["show", "t1"], W + ["list", "p1"], W + ["add-project", "/p"],
    ]
    refused = [
        None, "bridge-ping", [], [1], ["bridge-ping", "x"], ["sh", "-c", "id"],
        ["python3"], ["python3", "-c", "print(1)"], ["python3", "/tmp/hellt3r.py", "health"],
        ["python3", "../tools/hellt3r.py", "health"], ["/usr/bin/python3", "hellt3r.py", "health"],
        R, R + ["dump"], R + ["health", "x"], R + ["health\n"], A + ["revoke"],
        A + ["pending", "x"], A + ["answer", "r1", "approve"], A + ["answer", "r1", "deny"],
        A + ["answer", "r1", "texto", "--user-approved"], A + ["answer", "../x", "oi"],
        A + ["answer", "r1", "-x"], A + ["answer", "r1", "  "], A + ["answer", "r1", "a\u0000"],
        A + ["answer", "r1", "x" * 4001], A + ["answer", "r" * 801, "x"],
        W + ["settle", "t1"], W + ["start", "p1", "oi", "--base-dir", "/x"],
    ]
    bad_allowed = []
    for i, argv in enumerate(allowed):
        o = parse_env(tmpd, json.dumps({"argv": argv}), "x", tools)
        if not o.get("accepted"):
            bad_allowed.append((argv, o))
    c.check("allowlist.allowed", len(bad_allowed) == 0, repr(bad_allowed[:2]) + f" n={len(allowed)}")
    bad_ref = []
    for argv in refused:
        o = parse_env(tmpd, json.dumps({"argv": argv}), "x", tools)
        if o.get("accepted") or not o.get("reason"):
            bad_ref.append((argv, o))
    c.check("allowlist.refused", len(bad_ref) == 0, repr(bad_ref[:2]) + f" n={len(refused)}")

    # --- Allowlist.test_request_envelope
    def pobj(obj, stem="x"):
        return parse_env(tmpd, json.dumps(obj), stem, tools)
    o = pobj({"id": "x", "argv": ["bridge-ping"]})
    c.check("envelope.default", o.get("accepted") and o.get("timeout_ms") == 120000, str(o))
    o = pobj({"argv": A + ["renew"], "timeout": 1})
    c.check("envelope.unhurried", o.get("accepted") and o.get("timeout_ms") == 600000, str(o))
    bads = [dict(env={}), dict(env={"HELLT3_T3CLI": "/tmp/x"}), dict(cwd="/"),
            dict(id="../x"), dict(id=7), dict(timeout=0), dict(timeout=601),
            dict(timeout=True), dict(timeout="9"), dict(timeout=float("nan"))]
    bad_ok = True
    for b in bads:
        req = {"argv": ["bridge-ping"]}
        req.update(b)
        o = pobj(req)
        if o.get("accepted"):
            bad_ok = False
    c.check("envelope.bads", bad_ok)
    raw_bad_ok = True
    for raw in (b"", b"[]", b"\xff", b"[" * 100000):
        o = parse_env(tmpd, raw, "x", tools)
        if o.get("accepted"):
            raw_bad_ok = False
    c.check("envelope.raw", raw_bad_ok)

    # --- CommandFolder.test_ping_round_trip_and_audit
    d = mkdata(os.path.join(base, "ping"))
    inbox = os.path.join(d, "inbox")
    os.makedirs(inbox, mode=0o700, exist_ok=True)
    mkreq(d, "a1.json", {"id": "a1", "argv": ["bridge-ping"]})
    r = run_bin(["run-one", "--data", d, "--name", "a1.json"] + hflags(tools))
    ok = r.returncode == 0
    res = outbox_json(d, "a1", 2)
    ok = ok and res is not None and json.loads(res.get("stdout", "{}")).get("pong") is True
    ok = ok and not os.path.exists(os.path.join(inbox, "a1.json"))
    ok = ok and sorted(os.listdir(os.path.join(d, "done"))) == ["a1.request.json", "a1.result.json"]
    modes_ok = True
    for p in [os.path.join(d, "done", x) for x in os.listdir(os.path.join(d, "done"))] + \
             [os.path.join(d, "outbox", x) for x in os.listdir(os.path.join(d, "outbox"))]:
        if IS_WIN:
            if dacl_aces(p) != 3:
                modes_ok = False
        elif stat.S_IMODE(os.stat(p).st_mode) != 0o600:
            modes_ok = False
    if IS_WIN:
        dir_modes = all(dacl_aces(os.path.join(d, x)) == 3 for x in ("", "inbox", "outbox", "done"))
    else:
        dir_modes = all(stat.S_IMODE(os.stat(os.path.join(d, x)).st_mode) == 0o700 for x in ("", "inbox", "outbox", "done"))
    c.check("command_folder.ping_round_trip", ok and modes_ok and dir_modes, f"ok={ok} modes={modes_ok} dirs={dir_modes} res={res}")

    # --- CommandFolder.test_audit_keeps_no_output
    d = mkdata(os.path.join(base, "audit"))
    t2 = os.path.join(base, "tools_audit")
    shutil.copytree(tools, t2)
    open(os.path.join(t2, "hellt3r.py"), "w").write("print('SEGREDO')\n")
    os.chmod(os.path.join(t2, "hellt3r.py"), 0o600)
    os.makedirs(os.path.join(d, "inbox"), mode=0o700)
    mkreq(d, "s.json", {"argv": R + ["health"]})
    r = run_bin(["run-one", "--data", d, "--name", "s.json"] + hflags(t2))
    res = outbox_json(d, "s", 2)
    audit_txt = open(os.path.join(d, "done", "s.result.json")).read()
    audit = json.loads(audit_txt)
    exp_sha = hashlib.sha256(res["stdout"].encode()).hexdigest()
    c.check("command_folder.audit_no_output",
            r.returncode == 0 and res and "SEGREDO" in res.get("stdout", "") and "SEGREDO" not in audit_txt
            and audit["stdout"]["bytes"] == len(res["stdout"].encode()) and audit["stdout"]["sha256"] == exp_sha
            and audit["stderr"]["bytes"] == len(res["stderr"].encode()),
            f"res={res} audit={audit}")

    # --- CommandFolder.test_an_id_never_runs_twice
    d = mkdata(os.path.join(base, "dup"))
    os.makedirs(os.path.join(d, "inbox"), mode=0o700)
    mkreq(d, "dup.json", {"argv": ["bridge-ping"]})
    r1 = run_bin(["accept-one", "--data", d, "--name", "dup.json"] + hflags(tools))
    o1 = json.loads(r1.stdout.strip())
    mkreq(d, "dup.json", {"argv": ["bridge-ping"]})
    r2 = run_bin(["accept-one", "--data", d, "--name", "dup.json"] + hflags(tools))
    o2 = json.loads(r2.stdout.strip())
    c.check("command_folder.id_once", o1.get("accepted") is True and o2.get("accepted") is False and
            os.listdir(os.path.join(d, "inbox")) == [], f"{o1} {o2}")

    # --- CommandFolder.test_restart_reports_instead_of_repeating
    d = mkdata(os.path.join(base, "restart"))
    os.makedirs(os.path.join(d, "inbox"), mode=0o700)
    mkreq(d, "cut.json", {"argv": W + ["send", "t1", "oi"]})
    r = run_bin(["accept-one", "--data", d, "--name", "cut.json"] + hflags(tools))
    o = json.loads(r.stdout.strip())
    r = run_bin(["recover", "--data", d] + hflags(tools))
    res = outbox_json(d, "cut", 2)
    c.check("command_folder.restart_interrupted",
            o.get("accepted") is True and res is not None and "interrupted" in (res.get("error") or "")
            and res.get("ok") is False and res.get("exit_code") is None,
            f"o={o} res={res}")

    # --- CommandFolder.test_hostile_entries
    hroot = os.path.join(base, "hostile_root")
    os.makedirs(hroot, mode=0o700)
    d = mkdata(os.path.join(hroot, "data"))
    os.makedirs(os.path.join(d, "inbox"), mode=0o700)
    secret = os.path.join(hroot, "secret")
    open(secret, "w").write('{"argv": ["bridge-ping"]}')
    os.chmod(secret, 0o600)
    inbox = os.path.join(d, "inbox")
    if IS_WIN:
        # Windows sem privilegio de symlink: hardlink para fora e recusado (nlink > 1)
        os.link(secret, os.path.join(inbox, "link.json"))
    else:
        os.symlink(secret, os.path.join(inbox, "link.json"))
        os.mkfifo(os.path.join(inbox, "fifo.json"))
    os.mkdir(os.path.join(inbox, "folder.json"), 0o700)
    mkreq(d, "..json", {"argv": ["bridge-ping"]})
    mkreq(d, "a b.json", {"argv": ["bridge-ping"]})
    mkreq(d, "x" * 129 + ".json", {"argv": ["bridge-ping"]})
    mkreq(d, "big.json", " " * (512 * 1024 + 1))
    mkreq(d, "escape.json", {"id": "../../notify", "argv": ["bridge-ping"]})
    r = run_bin(["accept-all", "--data", d] + hflags(tools))
    try:
        o = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        o = {"_raw": r.stdout, "_rc": r.returncode}
    esc = outbox_json(d, "escape", 2)
    rej = [x for x in os.listdir(os.path.join(d, "done")) if x.startswith("rejected-")]
    esperado_rej = 6 if IS_WIN else 7
    ok = (r.returncode == 0 and o.get("accepted") == 0 and os.listdir(inbox) == []
          and open(secret).read() == '{"argv": ["bridge-ping"]}'
          and sorted(os.listdir(hroot)) == ["data", "secret"]
          and esc is not None and esc.get("ok") is False and len(rej) == esperado_rej)
    c.check("command_folder.hostile_entries", ok, f"o={o} rej={len(rej)} inbox={os.listdir(inbox)[:3]} esc={esc}")

    # --- CommandFolder.test_half_written_request_gets_time_to_finish
    d = mkdata(os.path.join(base, "half"))
    os.makedirs(os.path.join(d, "inbox"), mode=0o700)
    mkreq(d, "slow.json", '{"argv": ["bri')
    r = run_bin(["accept-one", "--data", d, "--name", "slow.json"] + hflags(tools))
    o = json.loads(r.stdout.strip())
    remains = os.path.exists(os.path.join(d, "inbox", "slow.json"))
    os.utime(os.path.join(d, "inbox", "slow.json"), (time.time() - 60, time.time() - 60))
    r2 = run_bin(["accept-one", "--data", d, "--name", "slow.json"] + hflags(tools))
    o2 = json.loads(r2.stdout.strip())
    res = outbox_json(d, "slow", 2)
    rec = open(os.path.join(d, "done", "slow.request.json"), "rb").read()
    c.check("command_folder.half_written",
            o.get("accepted") is False and remains and o2.get("accepted") is False
            and res is not None and "not valid JSON" in (res.get("error") or "")
            and rec == b'{"argv": ["bri',
            f"o={o} remains={remains} o2={o2} res={res}")

    # --- CommandFolder.test_output_is_capped_while_reading
    d = mkdata(os.path.join(base, "cap"))
    t3 = os.path.join(base, "tools_cap")
    shutil.copytree(tools, t3)
    open(os.path.join(t3, "hellt3r.py"), "w").write("import sys\nsys.stdout.write('x' * 5_000_000)\nsys.stderr.write('e')\n")
    os.chmod(os.path.join(t3, "hellt3r.py"), 0o600)
    os.makedirs(os.path.join(d, "inbox"), mode=0o700)
    mkreq(d, "cap.json", {"argv": R + ["health"], "timeout": 30})
    r = run_bin(["run-one", "--data", d, "--name", "cap.json"] + hflags(t3), timeout=30)
    res = outbox_json(d, "cap", 10)
    c.check("command_folder.output_capped",
            res is not None and len(res.get("stdout", "")) == 200000 and res.get("stderr") == "e"
            and res.get("truncated") is True and res.get("exit_code") == 0,
            f"res_len={None if res is None else len(res.get('stdout',''))} res_keys={None if res is None else list(res)[:4]}")

    # --- CommandFolder.test_timeout_stops_the_whole_process_group
    d = mkdata(os.path.join(base, "tout"))
    t4 = os.path.join(base, "tools_tout")
    shutil.copytree(tools, t4)
    pidf = os.path.join(base, "sleep.pid")
    if IS_WIN:
        body = ("import subprocess,os,time,sys\n"
                "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])\n"
                "open(%r,'w').write(str(p.pid))\n"
                "time.sleep(60)\n" % pidf)
    else:
        body = ("import subprocess,os,time\n"
                "p=subprocess.Popen(['/bin/sleep','60'])\n"
                "open(%r,'w').write(str(p.pid))\n"
                "time.sleep(60)\n" % pidf)
    open(os.path.join(t4, "hellt3r.py"), "w").write(body)
    os.chmod(os.path.join(t4, "hellt3r.py"), 0o600)
    os.makedirs(os.path.join(d, "inbox"), mode=0o700)
    mkreq(d, "t.json", {"argv": R + ["health"], "timeout": 1})
    r = run_bin(["run-one", "--data", d, "--name", "t.json"] + hflags(t4), timeout=15)
    res = outbox_json(d, "t", 5)
    time.sleep(0.2)
    spid = int(open(pidf).read()) if os.path.exists(pidf) else 0
    c.check("command_folder.timeout_group",
            res is not None and res.get("ok") is False and "timeout" in (res.get("error") or "")
            and spid > 0 and not pid_vivo(spid),
            f"res={res} pid={spid}")

    # --- CommandFolder.test_child_environment_and_no_shell
    d = mkdata(os.path.join(base, "env"))
    t5 = os.path.join(base, "tools_env")
    shutil.copytree(tools, t5)
    open(os.path.join(t5, "hellt3a.py"), "w").write("import json,os,sys\nprint(json.dumps([dict(os.environ),sys.argv[1:]]))\n")
    os.chmod(os.path.join(t5, "hellt3a.py"), 0o600)
    os.makedirs(os.path.join(d, "inbox"), mode=0o700)
    mkreq(d, "env.json", {"argv": A + ["answer", "r1", "$(id); `id`"]})
    env = env_base(d)
    env["AWS_SECRET_ACCESS_KEY"] = "s"
    env["PYTHONPATH"] = "/x"
    r = run_bin(["run-one", "--data", d, "--name", "env.json"] + hflags(t5), env=env)
    res = outbox_json(d, "env", 3)
    e_ok = False
    try:
        parsed = json.loads(res["stdout"])
        env_d, argv_d = parsed[0], parsed[1]
        e_ok = ("AWS_SECRET_ACCESS_KEY" not in env_d and "PYTHONPATH" not in env_d
                and argv_d == ["answer", "r1", "$(id); `id`"])
    except Exception:
        parsed = None
    c.check("command_folder.child_env_no_shell", e_ok, f"res={res} parsed={parsed}")

    # --- Daemon.test_waiting_call_does_not_block_and_is_not_repeated
    d = mkdata(os.path.join(base, "daemon_wait"))
    t6 = os.path.join(base, "tools_wait")
    shutil.copytree(tools, t6)
    wpid = os.path.join(base, "wait.pid")
    wbody = ("import sys,time,os\n"
             "if '--wait' in sys.argv:\n"
             "    open(%r,'w').write(str(os.getpid()))\n"
             "    time.sleep(60)\n"
             "else:\n"
             "    print('done')\n" % wpid)
    open(os.path.join(t6, "hellt3w.py"), "w").write(wbody)
    os.chmod(os.path.join(t6, "hellt3w.py"), 0o600)
    p, _ = start_daemon(d, t6, extra=[])
    try:
        mkreq(d, "a.json", {"argv": W + ["send", "t1", "longo", "--wait"]})
        mkreq(d, "b.json", {"argv": W + ["send", "t1", "curto"]})
        rb = outbox_json(d, "b", 10)
        time.sleep(0.3)
        a_gone = not os.path.exists(os.path.join(d, "outbox", "a.json"))
        c.check("daemon.wait_not_block",
                rb is not None and (rb.get("stdout") or "").strip() == "done" and a_gone,
                f"b={rb} a_gone={a_gone}")
    finally:
        okstop, rc, dt = stop_daemon(p)
    wpid_val = int(open(wpid).read()) if os.path.exists(wpid) else 0
    time.sleep(0.2)
    c.check("daemon.stop_fast", okstop and rc == 0 and dt < 5.0 and (wpid_val == 0 or not pid_vivo(wpid_val)),
            f"ok={okstop} rc={rc} dt={dt:.2f} pid={wpid_val}")
    p2, _ = start_daemon(d, t6, extra=[])
    try:
        ra = outbox_json(d, "a", 10)
        c.check("daemon.restart_interrupted",
                ra is not None and ra.get("ok") is False and ra.get("exit_code") != 0
                and "interrupted" in (ra.get("error") or "")
                and os.listdir(os.path.join(d, "inbox")) == [],
                f"a={ra}")
    finally:
        stop_daemon(p2)

    # --- Daemon.test_only_one_daemon_serves_a_command_folder
    d = mkdata(os.path.join(base, "daemon_lock"))
    p, _ = start_daemon(d, tools, extra=[])
    try:
        r2 = subprocess.run([BIN, "daemon", "--data", d] + hflags(tools),
                            capture_output=True, text=True, timeout=5,
                            env=env_base(d))
        c.check("daemon.single_lock", r2.returncode != 0, f"rc={r2.returncode} out={r2.stdout}")
    finally:
        stop_daemon(p)

    # --- Daemon.test_no_network_listener
    d = mkdata(os.path.join(base, "daemon_lsof"))
    p, _ = start_daemon(d, tools, extra=[])
    try:
        if IS_WIN:
            net = subprocess.run(["netstat", "-ano"], capture_output=True, text=True).stdout
            out_lsof = "\n".join(l for l in net.splitlines()
                                 if re.search(r"\s" + str(p.pid) + r"\s*$", l) and ("TCP" in l or "UDP" in l))
        else:
            # sem lsof a prova falha (FileNotFoundError): saida vazia nao pode passar por "sem porta aberta"
            out_lsof = subprocess.run([shutil.which("lsof") or "/usr/sbin/lsof", "-nP", "-a", "-i", "-p", str(p.pid)],
                                      capture_output=True, text=True).stdout
        c.check("daemon.no_listener", out_lsof == "", out_lsof[:200])
    finally:
        stop_daemon(p)

    # --- modo 0644 aceito, como na ponte atual (a pasta 0700 e que protege)
    d = mkdata(os.path.join(base, "mode"))
    os.makedirs(os.path.join(d, "inbox"), mode=0o700)
    pth = os.path.join(d, "inbox", "loose.json")
    open(pth, "w").write(json.dumps({"argv": ["bridge-ping"]}))
    if IS_WIN:
        # Windows: arquivo sem DACL propria herda a DACL protegida do inbox (3 ACEs) e e aceito
        r = run_bin(["run-one", "--data", d, "--name", "loose.json"] + hflags(tools))
        cres = outbox_json(d, "loose", 2)
        req_arquivado = os.path.join(d, "done", "loose.request.json")
        c.check("command_folder.dacl_herdada_do_inbox_aceita", cres is not None and cres.get("ok") is True
                and os.listdir(os.path.join(d, "inbox")) == [] and dacl_aces(req_arquivado) == 3, f"res={cres} aces={dacl_aces(req_arquivado)}")
    else:
        os.chmod(pth, 0o644)
        r = run_bin(["run-one", "--data", d, "--name", "loose.json"] + hflags(tools))
        cres = outbox_json(d, "loose", 2)
        c.check("command_folder.modo_0644_aceito", cres is not None and cres.get("ok") is True
                and os.listdir(os.path.join(d, "inbox")) == [], f"res={cres}")

    # --- queda entre a resposta e a auditoria: a resposta boa fica
    d = mkdata(os.path.join(base, "meio"))
    os.makedirs(os.path.join(d, "inbox"), mode=0o700)
    for rid in ("bom", "ruim"):
        mkreq(d, rid + ".json", {"argv": ["bridge-ping"]})
        run_bin(["run-one", "--data", d, "--name", rid + ".json"] + hflags(tools))
    audit = os.path.join(d, "done", "bom.result.json")
    antes = json.load(open(audit))
    resposta = open(os.path.join(d, "outbox", "bom.json"), "rb").read()
    os.unlink(audit)
    os.unlink(os.path.join(d, "done", "ruim.result.json"))
    open(os.path.join(d, "outbox", "ruim.json"), "w").write('{"ok": tr')
    p, _ = start_daemon(d, tools, extra=[])
    stop_daemon(p)
    ruim = outbox_json(d, "ruim", 2)
    c.check("command_folder.queda_entre_resposta_e_auditoria",
            open(os.path.join(d, "outbox", "bom.json"), "rb").read() == resposta
            and os.path.exists(audit) and json.load(open(audit)) == antes
            and "interrupted" in ((ruim or {}).get("error") or ""), f"ruim={ruim}")

    # --- encerrar a ponte avisa o programa (SIGTERM) antes de matar
    d = mkdata(os.path.join(base, "aviso"))
    t7 = os.path.join(base, "tools_aviso")
    shutil.copytree(tools, t7)
    marca = os.path.join(base, "aviso.txt")
    open(os.path.join(t7, "hellt3w.py"), "w").write(
        "import os,signal,sys,time\n"
        "def fim(*_):\n    time.sleep(0.3); open(%r,'a').write('saiu'); sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, fim)\nopen(%r,'w').write('pronto ')\ntime.sleep(60)\n" % (marca, marca))
    os.chmod(os.path.join(t7, "hellt3w.py"), 0o600)
    if IS_WIN:
        # No Windows nao ha SIGTERM para o grupo: o runner encerra a arvore com TerminateProcess.
        c.info("daemon.avisa_antes_de_matar pulado no Windows (sem SIGTERM em grupo; encerramento e TerminateProcess)")
    else:
        p, _ = start_daemon(d, t7, extra=[])
        mkreq(d, "w.json", {"argv": W + ["send", "t1", "x", "--wait"]})
        fim = time.time() + 5
        while not os.path.exists(marca) and time.time() < fim:
            time.sleep(0.02)
        time.sleep(0.1)
        okstop, rc, dt = stop_daemon(p)
        texto = open(marca).read() if os.path.exists(marca) else ""
        c.check("daemon.avisa_antes_de_matar", okstop and rc == 0 and dt < 3.0 and texto == "pronto saiu", f"dt={dt:.2f} {texto!r}")

    # --- limpeza opcional por idade (30 dias minimo), desligada por padrao
    d = mkdata(os.path.join(base, "cleanup"))
    os.makedirs(os.path.join(d, "inbox"), mode=0o700)
    for rid in ("old", "recent"):
        rc = run_bin(["run-one", "--data", d, "--name", rid + ".json"] + hflags(tools))
        mkreq(d, rid + ".json", {"argv": ["bridge-ping"]})
        run_bin(["run-one", "--data", d, "--name", rid + ".json"] + hflags(tools))
    rej_old = os.path.join(d, "done", "rejected-aaaaaaaaaaaaaaaa-123456")
    open(rej_old, "w").write("x")
    os.chmod(rej_old, 0o600)
    old_ts = time.time() - 40 * 86400
    mid_ts = time.time() - 10 * 86400
    for name in ("old.request.json", "old.result.json"):
        os.utime(os.path.join(d, "done", name), (old_ts, old_ts))
    os.utime(rej_old, (old_ts, old_ts))
    for name in ("recent.request.json", "recent.result.json"):
        os.utime(os.path.join(d, "done", name), (mid_ts, mid_ts))
    p, _ = start_daemon(d, tools, extra=[])
    stop_daemon(p)
    off_kept = (os.path.exists(os.path.join(d, "done", "old.request.json"))
                and os.path.exists(rej_old))
    c.check("cleanup.desligada_por_padrao", off_kept, f"kept={off_kept}")
    p, _ = start_daemon(d, tools, extra=["--cleanup-days", "1"])
    stop_daemon(p)
    gone_old = not os.path.exists(os.path.join(d, "done", "old.request.json")) and not os.path.exists(os.path.join(d, "done", "old.result.json"))
    gone_rej = not os.path.exists(rej_old)
    keep_recent = os.path.exists(os.path.join(d, "done", "recent.request.json")) and os.path.exists(os.path.join(d, "done", "recent.result.json"))
    c.check("cleanup.idade_min_30_dias", gone_old and gone_rej and keep_recent,
            f"old={gone_old} rej={gone_rej} recent={keep_recent}")

    return c


# ---------------------------------------------------------------- parte f

def xorshift(x):
    x &= (1 << 64) - 1
    x ^= (x << 13) & ((1 << 64) - 1)
    x ^= x >> 7
    x ^= (x << 17) & ((1 << 64) - 1)
    return x & ((1 << 64) - 1)


def parte_f(work):
    c = C("f")
    base = mkdata(os.path.join(work, "f"))
    r = run_bin(["fuzz-parse", "--n", "2000", "--seed", str(SEED_FUZZ)],
                timeout=30)
    ok = r.returncode == 0 and "blood trap" not in (r.stdout + r.stderr).lower()
    try:
        o = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        o = {}
    c.check("fuzz.2000_sem_trap", ok and o.get("tested") == 2000,
            f"rc={r.returncode} out={r.stdout[:200]} err={r.stderr[:200]}")

    # 10.000 arquivos com nomes hostis no inbox, sem trap e inbox esvaziado
    d = mkdata(os.path.join(base, "inbox10k"))
    inbox = os.path.join(d, "inbox")
    os.makedirs(inbox, mode=0o700)
    tools = os.path.join(base, "tools")
    os.makedirs(tools, mode=0o700)
    nomes = []
    for i in range(10000):
        if i % 5 == 0:
            name = f"bad name {i}.json"
        elif i % 5 == 1:
            name = "." + ("x" * (i % 40 + 1)) + f" {i}.json"
        elif i % 5 == 2:
            name = f"..{i}.json"
        elif i % 5 == 3:
            name = f"-{i}.json"
        else:
            name = "y" * 90 + f"-{i} .json"
        nomes.append(name)
        fd = os.open(os.path.join(inbox, name), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, b"{}")
        os.close(fd)
    t0 = time.time()
    r = run_bin(["accept-all", "--data", d] + hflags(tools), timeout=60)
    dt = time.time() - t0
    try:
        o = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        o = {}
    restantes = len(os.listdir(inbox))
    c.check("inbox.10000_nomes_hostis",
            r.returncode == 0 and "blood trap" not in (r.stdout + r.stderr).lower()
            and o.get("seen") == 10000 and o.get("accepted") == 0 and restantes == 0,
            f"rc={r.returncode} o={o} rest={restantes} dt={dt:.2f}")
    c.info(f"10k arquivos hostis processados em {dt:.2f}s")
    return c


# ---------------------------------------------------------------- parte g

def parte_g(work):
    c = C("g")
    base = mkdata(os.path.join(work, "g"))
    d = mkdata(os.path.join(base, "data"))
    inbox = os.path.join(d, "inbox")
    os.makedirs(inbox, mode=0o700)
    tools = os.path.join(base, "tools")
    os.makedirs(tools, mode=0o700)
    secret = os.path.join(base, "secret.json")
    marker = "LEAK_OUTSIDE_INBOX"
    with open(secret, "w") as f:
        f.write(json.dumps({"argv": ["bridge-ping"], "secret": marker}))
    os.chmod(secret, 0o600)
    n = 1000
    names = [f"r{i:04d}.json" for i in range(n)]
    good = json.dumps({"argv": ["bridge-ping"]}).encode()
    for name in names:
        p = os.path.join(inbox, name)
        with open(p, "wb") as f:
            f.write(good)
        os.chmod(p, 0o600)
    stop = threading.Event()
    swaps = [0]

    def swapper():
        i = 0
        while not stop.is_set():
            name = names[i % n]
            p = os.path.join(inbox, name)
            tmp = os.path.join(inbox, f".swap-{i % 13}")
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            try:
                if IS_WIN:
                    os.link(secret, tmp)
                else:
                    os.symlink(secret, tmp)
                os.replace(tmp, p)
                swaps[0] += 1
            except FileNotFoundError:
                pass
            except OSError:
                pass
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            try:
                with open(tmp, "wb") as f:
                    f.write(good)
                os.chmod(tmp, 0o600)
                os.replace(tmp, p)
                swaps[0] += 1
            except OSError:
                pass
            i += 1

    th = threading.Thread(target=swapper, daemon=True)
    t0 = time.time()
    th.start()
    try:
        r = run_bin(["accept-all", "--data", d] + hflags(tools), timeout=120)
    finally:
        stop.set()
        th.join(timeout=2)
    dt = time.time() - t0
    leaks = []
    for sub in ("done", "outbox"):
        sd = os.path.join(d, sub)
        if not os.path.isdir(sd):
            continue
        for name in os.listdir(sd):
            p = os.path.join(sd, name)
            try:
                if os.path.islink(p):
                    continue
                if IS_WIN and sub == "done" and name.startswith("rejected-"):
                    # hardlink recusado e movido para rejected: e o mesmo inode do segredo, nao houve leitura
                    continue
                data = open(p, "rb").read()
            except OSError:
                continue
            if marker.encode() in data:
                leaks.append(sub + "/" + name)
    secret_ok = open(secret).read().count(marker) == 1
    c.check("race.symlink_leak", len(leaks) == 0 and secret_ok and r.returncode == 0,
            f"rc={r.returncode} leaks={leaks[:3]} swaps={swaps[0]}")
    c.info(f"1000 nomes sob troca {'hardlink' if IS_WIN else 'symlink'}/regular: swaps={swaps[0]} dt={dt:.2f}s")
    return c


# ---------------------------------------------------------------- parte b

def parte_b(work):
    c = C("b")
    base = mkdata(os.path.join(work, "b"))
    if not os.path.isfile(ORIG_BRIDGE):
        c.info("PARTE B PULADA: comparacao com a ponte Python original nao feita — o original nao esta no repositorio (defina BRIDGE_ORIGINAL=/caminho/bridge.py para habilita-la)")
        return c
    orig_root = os.path.join(base, "orig")
    os.makedirs(os.path.join(orig_root, "bridge"), mode=0o700)
    tools_src = os.path.join(os.path.dirname(os.path.dirname(ORIG_BRIDGE)), "tools")
    shutil.copy2(ORIG_BRIDGE, os.path.join(orig_root, "bridge", "bridge.py"))
    tools = os.path.join(orig_root, "tools")
    shutil.copytree(tools_src, tools, ignore=shutil.ignore_patterns(".hellt3a-token*"))
    os.chmod(tools, 0o700)
    for root, dirs, files in os.walk(tools):
        for d in dirs:
            os.chmod(os.path.join(root, d), 0o700)
        for f in files:
            p = os.path.join(root, f)
            if os.path.isfile(p) and not os.path.islink(p):
                os.chmod(p, 0o700 if p.endswith(".py") else 0o600)
    secret = os.path.join(base, "secret_target")
    open(secret, "w").write('{"argv":["bridge-ping"]}')
    os.chmod(secret, 0o600)
    fake_cli = os.path.join(base, "cli.py")
    open(fake_cli, "w").write("#!/usr/bin/python3\nimport sys,json\nprint(json.dumps({'argv': sys.argv[1:]}))\n")
    os.chmod(fake_cli, 0o700)
    t3home = os.path.join(base, "t3home")
    os.makedirs(t3home, mode=0o700)
    dbpath = os.path.join(base, "statev2.sqlite")  # inexistente de proposito

    R = ["python3", "hellt3r.py"]
    A = ["python3", "hellt3a.py"]
    W = ["python3", "hellt3w.py"]
    ping = ["bridge-ping"]
    reqs = []
    def add(stem, obj):
        reqs.append((stem, obj if isinstance(obj, bytes) else json.dumps(obj).encode(), "normal"))

    add("p_ping1.json", {"argv": ping})
    add("p_ping2.json", {"id": "p_ping2", "argv": ping, "timeout": 60})
    add("p_ping3.json", {"argv": ping, "timeout": 1.5})
    add("p_rschema.json", {"argv": R + ["schema"]})
    add("p_rhealth.json", {"argv": R + ["health"]})
    add("p_rstatus.json", {"argv": R + ["status"]})
    add("p_apending.json", {"argv": A + ["pending"]})
    add("p_arenew.json", {"argv": A + ["renew"]})
    add("p_atext.json", {"argv": A + ["answer", "r1", "texto"]})
    add("p_aapprove.json", {"argv": A + ["answer", "runtime-request:a:b%3Ac", "approve", "--user-approved"]})
    add("p_adeny.json", {"argv": A + ["answer", "r1", "deny", "--user-approved"]})
    add("p_apostgres.json", {"argv": A + ["answer", "r1", "Postgres"]})
    add("p_aquestion.json", {"argv": A + ["answer", "r1", "approve", "--user-approved"]})
    add("p_wstartw.json", {"argv": W + ["start", "/p", "oi", "--wait"]})
    add("p_wstartfull.json", {"argv": W + ["start", "p1", "oi", "--title", "t", "--worktree", "ref", "--branch", "br"]})
    add("p_wsend.json", {"argv": W + ["send", "t1", "oi"]})
    add("p_wsendw.json", {"argv": W + ["send", "t1", "oi", "--wait"]})
    add("p_wshow.json", {"argv": W + ["show", "t1"]})
    add("p_wlist.json", {"argv": W + ["list", "p1"]})
    add("p_wadd.json", {"argv": W + ["add-project", "/p", "--title", "t"]})

    add("x_env1.json", {"argv": ping, "env": {}})
    add("x_env2.json", {"argv": ping, "env": {"HELLT3_T3CLI": "/tmp/x"}})
    add("x_cwd.json", {"argv": ping, "cwd": "/"})
    add("x_idpath.json", {"id": "../x", "argv": ping})
    add("x_idnum.json", {"id": 7, "argv": ping})
    add("x_t0.json", {"argv": ping, "timeout": 0})
    add("x_t601.json", {"argv": ping, "timeout": 601})
    add("x_tbool.json", {"argv": ping, "timeout": True})
    add("x_tstr.json", {"argv": ping, "timeout": "9"})
    add("x_argvnull.json", {"argv": None})
    add("x_argvstr.json", {"argv": "bridge-ping"})
    add("x_argvempty.json", {"argv": []})
    add("x_argvnum.json", {"argv": [1]})
    add("x_pingextra.json", {"argv": ["bridge-ping", "x"]})
    add("x_sh.json", {"argv": ["sh", "-c", "id"]})
    add("x_pyonly.json", {"argv": ["python3"]})
    add("x_pyc.json", {"argv": ["python3", "-c", "print(1)"]})
    add("x_pytmp.json", {"argv": ["python3", "/tmp/hellt3r.py", "health"]})
    add("x_pyrel.json", {"argv": ["python3", "../tools/hellt3r.py", "health"]})
    add("x_pyabs.json", {"argv": ["/usr/bin/python3", "hellt3r.py", "health"]})
    add("x_ronly.json", {"argv": R})
    add("x_rdump.json", {"argv": R + ["dump"]})
    add("x_rextra.json", {"argv": R + ["health", "x"]})
    add("x_rnl.json", {"argv": R + ["health\n"]})
    add("x_arevoke.json", {"argv": A + ["revoke"]})
    add("x_apendingx.json", {"argv": A + ["pending", "x"]})
    add("x_aapprovenoflag.json", {"argv": A + ["answer", "r1", "approve"]})
    add("x_adenynoflag.json", {"argv": A + ["answer", "r1", "deny"]})
    add("x_atextflag.json", {"argv": A + ["answer", "r1", "texto", "--user-approved"]})
    add("x_aidbad.json", {"argv": A + ["answer", "../x", "oi"]})
    add("x_adash.json", {"argv": A + ["answer", "r1", "-x"]})
    add("x_aspace.json", {"argv": A + ["answer", "r1", "  "]})
    add("x_anul.json", {"argv": A + ["answer", "r1", "a\u0000b"]})
    add("x_along.json", {"argv": A + ["answer", "r1", "x" * 4001]})
    add("x_aidlong.json", {"argv": A + ["answer", "r" * 801, "x"]})
    add("x_wsettle.json", {"argv": W + ["settle", "t1"]})
    add("x_wstartmiss.json", {"argv": W + ["start", "p1"]})
    add("x_wstartproj.json", {"argv": W + ["start", "bad project", "oi"]})
    add("x_wstarttitle.json", {"argv": W + ["start", "p1", "oi", "--title", "-x"]})
    add("x_wstartbranch.json", {"argv": W + ["start", "p1", "oi", "--branch", "br"]})
    add("x_wstartdup.json", {"argv": W + ["start", "p1", "oi", "--wait", "--wait"]})
    add("x_wstartunknown.json", {"argv": W + ["start", "p1", "oi", "--base-dir", "/x"]})
    add("x_wsendthread.json", {"argv": W + ["send", "bad thread", "oi"]})
    add("x_wshowextra.json", {"argv": W + ["show", "t1", "x"]})
    add("x_wlistbad.json", {"argv": W + ["list", "bad project"]})
    add("x_waddrel.json", {"argv": W + ["add-project", "rel"]})
    add("x_waddextra.json", {"argv": W + ["add-project", "/p", "--worktree", "r"]})

    add("raw_empty.json", b"")
    add("raw_array.json", b"[]")
    add("raw_brace.json", b"{")
    add("raw_utf8.json", b"\xff")
    add("raw_deep.json", b"[" * 100000)
    add("raw_nul.json", b'{"argv":["bridge-ping"]}\x00')
    add("raw_number.json", b"42")
    add("raw_trailing.json", b'{"argv":["bridge-ping"]} x')
    add("raw_dup.json", b'{"argv":["bridge-ping"],"argv":["sh"]}')
    add("raw_exp.json", b'{"argv":["bridge-ping"],"timeout":1e2}')
    add("hescape.json", {"id": "outro", "argv": ping})
    assert len(reqs) >= 60

    special = []
    # nomes hostis (sem outbox)
    special.append(("name", "..json", json.dumps({"argv": ping}).encode()))
    special.append(("name", "a b.json", json.dumps({"argv": ping}).encode()))
    special.append(("name", "z" * 129 + ".json", json.dumps({"argv": ping}).encode()))
    special.append(("symlink", "hlink.json", None))
    special.append(("fifo", "hfifo.json", None))
    special.append(("dir", "hfolder.json", None))
    special.append(("big", "hbig.json", b" " * (512 * 1024 + 1)))

    def prepare_inbox(data):
        os.makedirs(os.path.join(data, "inbox"), mode=0o700, exist_ok=True)

    def put_special(data):
        inbox = os.path.join(data, "inbox")
        for kind, name, payload in special:
            p = os.path.join(inbox, name)
            if kind == "name" or kind == "big":
                tmp = os.path.join(inbox, "." + name[:120] + ".tmp")
                with open(tmp, "wb") as f:
                    f.write(payload)
                os.chmod(tmp, 0o600)
                os.replace(tmp, p)
            elif kind == "symlink":
                os.symlink(secret, p)
            elif kind == "fifo":
                os.mkfifo(p, 0o600)
            elif kind == "dir":
                os.mkdir(p, 0o700)

    orig_data = mkdata(os.path.join(base, "orig_data"))
    new_data = mkdata(os.path.join(base, "new_data"))
    prepare_inbox(orig_data)
    prepare_inbox(new_data)
    env_common = env_base(base)
    env_common["HELLT3_DB"] = dbpath
    env_common["HELLT3_T3_HOME"] = t3home
    env_common["HELLT3_T3CLI"] = fake_cli
    env_orig = dict(env_common, HELLT3_DATA=orig_data)
    env_new = dict(env_common, HELLT3_DATA=new_data)
    args_new = [BIN, "daemon", "--data", new_data] + hflags(tools, "3.9.6", ["--poll-ms", "50"])
    p_orig = subprocess.Popen(["/usr/bin/python3", "-I", os.path.join(orig_root, "bridge", "bridge.py")],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env_orig)
    p_new = subprocess.Popen(args_new, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env_new)
    procs = [p_orig, p_new]
    try:
        for p in procs:
            r, _, _ = select.select([p.stdout], [], [], 8.0)
            if not r:
                raise RuntimeError("daemon nao iniciou")
            line = p.stdout.readline()
        for stem, raw, _k in reqs:
            mkreq(orig_data, stem, raw)
            mkreq(new_data, stem, raw)
        put_special(orig_data)
        put_special(new_data)
        safe_ids = [stem[:-5] for stem, _, _ in reqs] + ["hlink", "hfifo", "hfolder", "hbig"]
        expected = sorted(safe_ids)
        deadline = time.time() + 90
        while time.time() < deadline:
            ok1 = len(os.listdir(os.path.join(orig_data, "inbox"))) == 0
            ok2 = len(os.listdir(os.path.join(new_data, "inbox"))) == 0
            ob1 = sorted(x[:-5] for x in os.listdir(os.path.join(orig_data, "outbox")) if x.endswith(".json"))
            ob2 = sorted(x[:-5] for x in os.listdir(os.path.join(new_data, "outbox")) if x.endswith(".json"))
            if ok1 and ok2 and ob1 == expected and ob2 == expected:
                break
            time.sleep(0.05)
        # id repetido depois de usado
        mkreq(orig_data, "p_ping1.json", {"argv": ping})
        mkreq(new_data, "p_ping1.json", {"argv": ping})
        deadline = time.time() + 10
        while time.time() < deadline:
            if not os.listdir(os.path.join(orig_data, "inbox")) and not os.listdir(os.path.join(new_data, "inbox")):
                break
            time.sleep(0.05)
        time.sleep(0.2)
    finally:
        for p in procs:
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
        for p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()

    diffs = []
    def load_dir(data, sub):
        d = os.path.join(data, sub)
        out = {}
        for x in os.listdir(d):
            if x.startswith("."):
                continue
            p = os.path.join(d, x)
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                out[x] = b"<symlink>"
            elif stat.S_ISDIR(st.st_mode):
                out[x] = b"<dir>"
            elif not stat.S_ISREG(st.st_mode):
                out[x] = b"<other>"
            else:
                out[x] = open(p, "rb").read()
        return out

    ob1 = load_dir(orig_data, "outbox")
    ob2 = load_dir(new_data, "outbox")
    if sorted(ob1) != sorted(ob2):
        diffs.append(("outbox_ids", sorted(set(ob1) ^ set(ob2))))
    for name in sorted(set(ob1) & set(ob2)):
        try:
            a = json.loads(ob1[name])
            b = json.loads(ob2[name])
        except Exception as e:
            diffs.append((name, f"parse {e}"))
            continue
        a.pop("finished_at", None)
        b.pop("finished_at", None)
        if a != b:
            diffs.append((name, {"orig": a, "novo": b}))

    dn1 = load_dir(orig_data, "done")
    dn2 = load_dir(new_data, "done")
    def done_regular(d):
        return {k: v for k, v in d.items() if not k.startswith("rejected-")}
    r1 = done_regular(dn1)
    r2 = done_regular(dn2)
    if sorted(r1) != sorted(r2):
        diffs.append(("done_ids", sorted(set(r1) ^ set(r2))))
    for name in sorted(set(r1) & set(r2)):
        if name.endswith(".request.json"):
            if r1[name] != r2[name]:
                diffs.append((name, "bytes diferentes"))
        elif name.endswith(".result.json"):
            try:
                a = json.loads(r1[name])
                b = json.loads(r2[name])
            except Exception as e:
                diffs.append((name, f"parse {e}"))
                continue
            a.pop("finished_at", None)
            b.pop("finished_at", None)
            if a != b:
                diffs.append((name, {"orig": a, "novo": b}))
        else:
            diffs.append((name, "arquivo inesperado em done"))

    def rej_tags(d):
        out = []
        for name in d:
            if name.startswith("rejected-"):
                parts = name.split("-")
                if len(parts) >= 3:
                    out.append(parts[1])
                else:
                    out.append(name)
        return sorted(out)
    t1 = rej_tags(dn1)
    t2 = rej_tags(dn2)
    if t1 != t2:
        diffs.append(("rejected_tags", {"orig": t1, "novo": t2}))
    extra1 = sorted(x for x in os.listdir(orig_data) if x not in ("inbox", "outbox", "done", ".lock"))
    extra2 = sorted(x for x in os.listdir(new_data) if x not in ("inbox", "outbox", "done", ".lock"))
    if extra1 != extra2:
        diffs.append(("extras_data", {"orig": extra1, "novo": extra2}))

    c.info(f"pedidos={len(reqs)}+{len(special)} especiais+1 duplicado; outbox={len(ob1)}/{len(ob2)}; done={len(r1)}/{len(r2)}; rejeitados={len(t1)}/{len(t2)}; diferencas={len(diffs)}")
    for d in diffs[:20]:
        c.info("DIFF " + repr(d)[:2000])
    c.check("comparacao_sem_diferencas", len(diffs) == 0, f"n_diffs={len(diffs)}")
    return c


# ---------------------------------------------------------------- parte c

def parte_c(work):
    c = C("c")
    seed = SEED_CRASH
    rng = random.Random(seed)
    base = mkdata(os.path.join(work, "c"))
    data = mkdata(os.path.join(base, "data"))
    tools = os.path.join(base, "tools")
    os.makedirs(tools, mode=0o700)
    marker = os.path.join(base, "executados.txt")
    body = ("import sys,os\n"
            "fd=os.open(%r, os.O_WRONLY|os.O_CREAT|os.O_APPEND, 0o600)\n"
            "os.write(fd,(sys.argv[2]+'\\n').encode())\n"
            "os.close(fd)\n"
            "print('ok')\n" % marker)
    tp = os.path.join(tools, "hellt3w.py")
    open(tp, "w").write(body)
    os.chmod(tp, 0o600)
    n = 200
    env = env_base(base)
    t0 = time.time()
    for i in range(n):
        rid = f"c{i:03d}"
        p = None
        try:
            p, _ = start_daemon(data, tools, extra=["--poll-ms", "5"], env=env)
            mkreq(data, rid + ".json", {"argv": ["python3", "hellt3w.py", "list", "p" + rid]})
            delay = rng.randrange(0, 80) / 1000.0
            if delay > 0:
                time.sleep(delay)
            p.kill()
            p.wait()
            p = None
        finally:
            if p is not None and p.poll() is None:
                p.kill()
                p.wait()
    p_final, _ = start_daemon(data, tools, extra=["--poll-ms", "5"], env=env)
    try:
        deadline = time.time() + 90
        while time.time() < deadline:
            ob = [x for x in os.listdir(os.path.join(data, "outbox")) if x.endswith(".json")]
            dr = [x for x in os.listdir(os.path.join(data, "done")) if x.endswith(".result.json")]
            if len(ob) == n and len(dr) == n and len(os.listdir(os.path.join(data, "inbox"))) == 0:
                break
            time.sleep(0.02)
        time.sleep(0.1)
    finally:
        okstop, rc, dtstop = stop_daemon(p_final, timeout=5)
    elapsed = time.time() - t0
    # verifica execucoes
    lines = []
    if os.path.exists(marker):
        lines = [l.strip() for l in open(marker) if l.strip()]
    counts = {}
    for l in lines:
        counts[l] = counts.get(l, 0) + 1
    dups = {k: v for k, v in counts.items() if v > 1}
    # o script grava sys.argv[2] = "p" + rid
    expected = {"p" + f"c{i:03d}" for i in range(n)}
    outs = os.listdir(os.path.join(data, "outbox"))
    out_ids = {x[:-5] for x in outs if x.endswith(".json")}
    missing = [f"c{i:03d}" for i in range(n) if f"c{i:03d}" not in out_ids]
    interrupted = 0
    for rid in out_ids:
        try:
            o = json.loads(open(os.path.join(data, "outbox", rid + ".json")).read())
            if "interrupted" in (o.get("error") or ""):
                interrupted += 1
        except Exception:
            pass
    reqs = [x for x in os.listdir(os.path.join(data, "done")) if x.endswith(".request.json")]
    extra_exec = sorted(set(counts) - expected)
    c.check("quedas.duplicatas", len(dups) == 0, f"dups={list(dups.items())[:5]}")
    c.check("quedas.respostas", len(missing) == 0 and len(out_ids) == n and len(reqs) == n,
            f"missing={missing[:5]} out={len(out_ids)} reqs={len(reqs)}")
    c.check("quedas.encerramento", okstop and rc == 0 and dtstop < 5.0 and len(extra_exec) == 0,
            f"ok={okstop} rc={rc} dt={dtstop:.2f} extra={extra_exec[:3]}")
    # processos orfaos das ferramentas (no Windows, suspenso tambem e orfao: o grupo da
    # propria ponte, adotado na partida, tem de encerrar o filho mesmo antes do ResumeThread)
    suspensos = 0
    if IS_WIN:
        psc = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -like '*hellt3w.py list pc*' } | ForEach-Object { $p = Get-Process -Id $_.ProcessId -ErrorAction SilentlyContinue; if ($p -and ($p.Threads | Where-Object { $_.WaitReason -eq 'Suspended' }).Count -gt 0) { 'S ' + $_.ProcessId } else { 'A ' + $_.ProcessId } }")
        out = subprocess.run(["powershell", "-NoProfile", "-Command", psc], capture_output=True, text=True).stdout
        orfaos = []
        for ln in out.splitlines():
            t = ln.strip().split()
            if len(t) != 2 or not t[1].isdigit():
                continue
            if t[0] == "S":
                suspensos += 1
            orfaos.append(ln.strip())
            matar_pid(int(t[1]))
        c.info(f"Windows: processos remanescentes (ativos ou suspensos)={len(orfaos)} suspensos={suspensos}")
    else:
        ps = subprocess.run(["ps", "-axo", "pid=,args="], capture_output=True, text=True).stdout
        orfaos = [l.strip() for l in ps.splitlines() if tools in l and "ps -axo" not in l]
        for l in orfaos:
            try:
                pid = int(l.strip().split()[0])
                os.kill(pid, signal.SIGKILL)
            except Exception:
                pass
    c.check("quedas.sem_orfaos", len(orfaos) == 0, "; ".join(orfaos[:3]))
    c.info(f"semente={seed} quedas={n} pedidos={n} executados_unicos={len(counts)} interrompidos={interrupted} duplicatas={len(dups)} sem_resposta={len(missing)} dt={elapsed:.2f}s")
    return c


# ---------------------------------------------------------------- parte e

def ps_cpu(pid):
    if IS_WIN:
        import ctypes
        from ctypes import wintypes
        class FT(ctypes.Structure):
            _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]
        class PM(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("pf", wintypes.DWORD), ("peak", ctypes.c_size_t), ("ws", ctypes.c_size_t),
                        ("qp1", ctypes.c_size_t), ("qp2", ctypes.c_size_t), ("qnp1", ctypes.c_size_t), ("qnp2", ctypes.c_size_t),
                        ("pgf", ctypes.c_size_t), ("ppg", ctypes.c_size_t), ("pp1", ctypes.c_size_t), ("pp2", ctypes.c_size_t)]
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return None
        try:
            c, e, k, u = FT(), FT(), FT(), FT()
            if not k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
                return None
            kt = (k.hi << 32) | k.lo
            ut = (u.hi << 32) | u.lo
            return (kt + ut) / 1e7
        finally:
            k32.CloseHandle(h)
    out = subprocess.run(["ps", "-o", "time=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    if not out:
        return None
    parts = out.split(":")
    try:
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        return float(out)
    except Exception:
        return None


def parte_e(work):
    c = C("e")
    base = mkdata(os.path.join(work, "e"))
    idle_res = {}

    def idle_worker():
        try:
            d = mkdata(os.path.join(base, "idle"))
            tdir = os.path.join(base, "idle_tools")
            os.makedirs(tdir, mode=0o700)
            env = env_base(base)
            p, _ = start_daemon(d, tdir, env=env)
            try:
                time.sleep(0.2)
                c0 = ps_cpu(p.pid)
                t0 = time.time()
                time.sleep(20.0)
                dt = time.time() - t0
                c1 = ps_cpu(p.pid)
                vivo = p.poll() is None
                okstop, rc, dts = stop_daemon(p)
                idle_res["ok"] = (vivo and c0 is not None and c1 is not None)
                idle_res["cpu"] = (c1 - c0) if (c0 is not None and c1 is not None) else -1.0
                idle_res["dt"] = dt
                idle_res["stop"] = (okstop, rc, dts)
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
        except Exception:
            idle_res["erro"] = traceback.format_exc(limit=3)

    th = threading.Thread(target=idle_worker)
    th.start()

    # e.quick: Quick < 1 s com Waiting ocupado
    d = mkdata(os.path.join(base, "quick"))
    tdir = os.path.join(base, "quick_tools")
    os.makedirs(tdir, mode=0o700)
    started = os.path.join(base, "wait.started")
    wpid = os.path.join(base, "wait.pid")
    wbody = ("import sys,time,os\n"
             "if '--wait' in sys.argv:\n"
             "    open(%r,'w').write(str(os.getpid()))\n"
             "    open(%r,'w').write('1')\n"
             "    time.sleep(60)\n"
             "else:\n"
             "    print('done')\n" % (wpid, started))
    open(os.path.join(tdir, "hellt3w.py"), "w").write(wbody)
    os.chmod(os.path.join(tdir, "hellt3w.py"), 0o600)
    env = env_base(base)
    p, _ = start_daemon(d, tdir, env=env)
    quick_ms = -1.0
    try:
        W = ["python3", "hellt3w.py"]
        mkreq(d, "wait1.json", {"argv": W + ["send", "t1", "longo", "--wait"]})
        deadline = time.time() + 5
        while time.time() < deadline and not os.path.exists(started):
            time.sleep(0.01)
        c.check("e.waiting_ocupado", os.path.exists(started))
        t0 = time.time()
        mkreq(d, "quick1.json", {"argv": ["bridge-ping"]})
        res = outbox_json(d, "quick1", 3)
        quick_ms = (time.time() - t0) * 1000.0
        c.check("e.quick_menos_1s", res is not None and quick_ms < PING_P95_MAX_MS, f"ms={quick_ms:.1f}")
        c.check("e.waiting_ainda_ocioso", not os.path.exists(os.path.join(d, "outbox", "wait1.json")))
    finally:
        okstop, rc, dts = stop_daemon(p)
    time.sleep(0.2)
    wpidv = int(open(wpid).read()) if os.path.exists(wpid) else 0
    c.check("e.waiting_morto_no_stop", okstop and rc == 0 and dts < 5.0 and (wpidv == 0 or not pid_vivo(wpidv)),
            f"ok={okstop} rc={rc} dt={dts:.2f} pid={wpidv}")

    # e.ping p95 (20 pings sequenciais, varredura 0.5 s)
    d2 = mkdata(os.path.join(base, "ping"))
    p2, _ = start_daemon(d2, tdir, env=env)
    lats = []
    try:
        for k in range(20):
            rid = f"ping{k:02d}"
            t0 = time.time()
            mkreq(d2, rid + ".json", {"argv": ["bridge-ping"]})
            res = outbox_json(d2, rid, 3)
            lats.append((time.time() - t0) * 1000.0)
            if res is None:
                break
    finally:
        stop_daemon(p2)
    lats_sorted = sorted(lats)
    p95 = lats_sorted[min(len(lats_sorted) - 1, int(0.95 * len(lats_sorted) + 0.9999) - 1)] if lats_sorted else 99999.0
    med = lats_sorted[len(lats_sorted) // 2] if lats_sorted else 99999.0
    c.check("e.ping_p95", len(lats) == 20 and p95 < PING_P95_MAX_MS, f"p95={p95:.1f}ms med={med:.1f}ms max={max(lats) if lats else -1:.1f}ms")

    th.join()
    if "erro" in idle_res:
        c.check("e.idle_cpu", False, idle_res["erro"])
    else:
        cpu = idle_res.get("cpu", -1.0)
        dt = idle_res.get("dt", 20.0)
        pct = (cpu / dt * 100.0) if dt > 0 and cpu >= 0 else -1.0
        c.check("e.idle_cpu", idle_res.get("ok") is True and cpu >= 0 and cpu < 1.0 and pct < 5.0,
                f"cpu={cpu:.2f}s em {dt:.1f}s ({pct:.2f}%)")
        okstop, rc, dts = idle_res.get("stop", (False, -1, 9.9))
        c.check("e.idle_stop", okstop and rc == 0 and dts < 5.0, f"ok={okstop} rc={rc} dt={dts:.2f}")
        c.info(f"quick_ms={quick_ms:.1f} ping_med_ms={med:.1f} ping_p95_ms={p95:.1f} idle_cpu_s={cpu:.2f} idle_pct={pct:.2f}")
    return c


def main():
    os.makedirs(WORK, exist_ok=True)
    partes = [("A", parte_a), ("F", parte_f), ("G", parte_g)]
    # adiciona as demais quando existirem
    for nome in ("parte_b", "parte_c", "parte_e"):
        fn = globals().get(nome)
        if fn is not None:
            partes.append((nome.split("_")[1].upper(), fn))
    resultados = {}

    def run_one(item):
        label, fn = item
        try:
            return label, fn(WORK)
        except Exception:
            c = C(label)
            c.check("excecao", False, traceback.format_exc(limit=4))
            return label, c

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(partes)) as ex:
        futs = [ex.submit(run_one, it) for it in partes]
        for fut in concurrent.futures.as_completed(futs):
            label, c = fut.result()
            resultados[label] = c
    status = 0
    total_ok = 0
    total_fal = 0
    for label in sorted(resultados):
        c = resultados[label]
        print(f"=== PARTE {label} ===")
        for line in c.linhas:
            print(line)
        print(f"PARTE {label} " + ("OK" if c.fal == 0 else "FALHOU"), flush=True)
        total_ok += c.ok
        total_fal += c.fal
        status |= c.fim()
    print(f"RESUMO GERAL check_ok={total_ok} check_falhou={total_fal}")
    if total_fal == 0:
        print("RESULTADO GERAL: TODOS OS CHECKS PASSARAM")
        return 0
    print("RESULTADO GERAL: HA FALHAS")
    return 1


if __name__ == "__main__":
    sys.exit(main())
