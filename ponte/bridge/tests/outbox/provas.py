#!/usr/bin/env python3
# Provas do modulo outbox + http_out (Blood 0.0.23). Servidores HTTP locais em
# 127.0.0.1 e porta efemera. Nao imprime segredos nem caminhos pessoais.
import argparse
import base64
import hashlib
import hmac
import http.server
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse

ROOT = os.path.dirname(os.path.abspath(__file__))
IS_WIN = os.name == "nt"
BIN = os.path.join(ROOT, "outbox_prova.exe" if IS_WIN else "outbox_prova")
FAKE = os.path.join(ROOT, "fake_curl.exe" if IS_WIN else "fake_curl")
WORK = ""
ALL_SERVERS = []
ALL_PORTS = []
ALL_PROCS = []
CHECKS = {"ok": 0, "fail": 0}


def bpath(p):
    p = os.path.abspath(p)
    if IS_WIN:
        return p.replace("\\", "/")
    return p


def san(msg):
    s = str(msg)
    if WORK:
        s = s.replace(bpath(WORK), "<work>").replace(WORK, "<work>")
    home = os.path.expanduser("~")
    if home:
        s = s.replace(home, "<home>").replace(home.replace("\\", "/"), "<home>")
    return s


def check_ok(label):
    CHECKS["ok"] += 1
    print("CHECK OK " + label, flush=True)


def need(cond, msg):
    if not cond:
        raise AssertionError(san(msg))


def write_file(path, data, mode=0o600):
    if isinstance(data, str):
        data = data.encode("utf-8")
    if IS_WIN:
        with open(path, "wb") as f:
            f.write(data)
        return
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    os.chmod(path, mode)


def read_text(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def run_bin(args, timeout=60, env=None):
    r = subprocess.run([BIN] + args, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout, env=env)
    return r


def must_bin(args, timeout=60, env=None):
    r = run_bin(args, timeout, env)
    need(r.returncode != 101, f"trap 101 em {args[:1]}: {r.stderr}")
    need(r.returncode == 0, f"comando {args[:1]} rc={r.returncode} out={r.stdout[:300]} err={r.stderr[:300]}")
    return r


def prepare_dir(path):
    r = run_bin(["prepare-dir", bpath(path)])
    need(r.returncode == 0 and r.stdout.startswith("OK:"),
         f"prepare-dir falhou rc={r.returncode} out={r.stdout.strip()}")


def write_secret(root, cid, value, work):
    os.makedirs(os.path.join(work, "secrets"), exist_ok=True)
    src = os.path.join(work, "secrets", "src-" + secrets.token_hex(6) + ".txt")
    write_file(src, value, 0o600)
    r = must_bin(["write-secret", bpath(root), f"secrets/{cid}.output", bpath(src)])
    need("OK" in r.stdout, f"write-secret {cid}: {r.stdout}")
    try:
        os.unlink(src)
    except OSError:
        pass


def write_config(root, cfg):
    p = os.path.join(root, "config.json")
    if os.path.exists(p):
        os.unlink(p)
    write_file(p, json.dumps(cfg, ensure_ascii=False), 0o600)


def base_config(channels):
    return {
        "version": 2,
        "t3": {"address": "http://127.0.0.1:3773"},
        "channels": channels,
        "paths": {"t3_cli": "/usr/local/bin/t3"},
    }


def out_channel(cid, url, auth="bearer", fmt="canonical", enabled=True, level="all"):
    return {
        "id": cid,
        "enabled": enabled,
        "level": level,
        "output": {"adapter": "webhook", "url": url, "auth": auth, "format": fmt},
    }


def make_env(work, name, cfg, secret_map):
    base = os.path.join(work, name)
    os.makedirs(base, exist_ok=True)
    root = os.path.join(base, "root")
    prepare_dir(root)
    prepare_dir(os.path.join(root, "secrets"))
    write_config(root, cfg)
    for cid, val in secret_map.items():
        write_secret(root, cid, val, work)
    db = os.path.join(base, "ponte.sqlite")
    tmp = os.path.join(base, "tmp")
    os.makedirs(tmp, exist_ok=True)
    return base, root, db, tmp


def allocate_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def esperar_tentativa_recusada():
    # A parada termina a entrega em andamento. No Windows a recusa de uma porta sem servidor
    # pode demorar ate o --connect-timeout de 2 s; espera ela acabar antes de medir a parada.
    time.sleep(3.0 if IS_WIN else 0.25)


class App:
    def __init__(self, responder):
        self.responder = responder
        self.requests = []
        self.lock = threading.Lock()
        self.big_sent = 0


class Server:
    def __init__(self, responder, port=0):
        self.app = App(responder)
        app = self.app

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def do_POST(self):
                try:
                    n = int(self.headers.get("Content-Length", "0") or "0")
                    body = self.rfile.read(n) if n > 0 else b""
                except Exception:
                    body = b""
                rec = {
                    "method": "POST",
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                    "t": time.monotonic(),
                }
                with app.lock:
                    app.requests.append(rec)
                try:
                    resp = app.responder(rec, self)
                except Exception:
                    resp = None
                if resp is None:
                    return
                status, headers, payload = resp
                try:
                    self.send_response(status)
                    for k, v in (headers or {}).items():
                        self.send_header(k, v)
                    if isinstance(payload, tuple) and payload and payload[0] == "stream":
                        total = int(payload[1])
                        self.send_header("Content-Length", str(total))
                        self.end_headers()
                        chunk = b"z" * 65536
                        sent = 0
                        while sent < total:
                            part = chunk if total - sent >= len(chunk) else chunk[: total - sent]
                            self.wfile.write(part)
                            sent += len(part)
                            with app.lock:
                                app.big_sent += len(part)
                    else:
                        if isinstance(payload, str):
                            payload = payload.encode("utf-8")
                        if payload is None:
                            payload = b""
                        self.send_header("Content-Length", str(len(payload)))
                        self.end_headers()
                        if payload:
                            self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass

            def log_message(self, *a):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        ALL_SERVERS.append(self)
        ALL_PORTS.append(self.port)

    def count(self, path=None):
        with self.app.lock:
            if path is None:
                return len(self.app.requests)
            return sum(1 for r in self.app.requests if r["path"] == path)

    def reqs(self, path=None):
        with self.app.lock:
            if path is None:
                return list(self.app.requests)
            return [r for r in self.app.requests if r["path"] == path]

    def clear(self):
        with self.app.lock:
            self.app.requests.clear()

    def stop(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass
        try:
            self.thread.join(2.0)
        except Exception:
            pass


def wait_for(cond, timeout=6.0, step=0.01):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if cond():
            return True
        time.sleep(step)
    return cond()


def start_outbox(root, db, stop_file, extra=None, env_extra=None, tmp_base=None):
    args = [BIN, "run", "--root", bpath(root), "--db", bpath(db), "--stop-file", bpath(stop_file)]
    if tmp_base:
        args += ["--tmp-base", bpath(tmp_base)]
    args += extra or []
    env = os.environ.copy()
    env.pop("BLOOD_THREADS", None)
    if env_extra:
        env.update(env_extra)
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         encoding="utf-8", errors="replace", env=env,
                         start_new_session=not IS_WIN)
    ALL_PROCS.append(p)
    return p


def parse_stats(out):
    stats = {}
    stop_req = None
    stopped = None
    started = False
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("RUN_START"):
            started = True
        elif line.startswith("STOP_REQUEST ms="):
            try:
                stop_req = int(line.split("ms=", 1)[1].split()[0])
            except Exception:
                pass
        elif line.startswith("STOPPED ms="):
            try:
                stopped = int(line.split("ms=", 1)[1].split()[0])
            except Exception:
                pass
        elif line.startswith("STATS "):
            m = re.match(r"STATS id=(\S+) delivered=(\d+) failed=(\d+) paused=(\d+) reason=(.*)$", line)
            if m:
                stats[m.group(1)] = {
                    "delivered": int(m.group(2)),
                    "failed": int(m.group(3)),
                    "paused": int(m.group(4)),
                    "reason": m.group(5),
                }
    return {"started": started, "stop_req": stop_req, "stopped": stopped, "stats": stats}


def stop_outbox(proc, stop_file, timeout=10.0):
    t0 = time.monotonic()
    with open(stop_file, "w", encoding="utf-8") as f:
        f.write("stop\n")
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        raise AssertionError("outbox nao parou no prazo")
    ext_ms = (time.monotonic() - t0) * 1000.0
    parsed = parse_stats(out)
    parsed["rc"] = proc.returncode
    parsed["out"] = out
    parsed["err"] = err
    parsed["ext_ms"] = ext_ms
    if parsed["stop_req"] is not None and parsed["stopped"] is not None:
        parsed["internal_ms"] = parsed["stopped"] - parsed["stop_req"]
    else:
        parsed["internal_ms"] = None
    return parsed


def kill_proc(proc):
    try:
        if IS_WIN:
            proc.kill()
        else:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass


def db_summary(db, ch):
    r = must_bin(["db-summary", bpath(db), ch])
    line = ""
    for ln in r.stdout.splitlines():
        if ln.startswith("DB "):
            line = ln
    need(line, f"db-summary sem linha DB: {r.stdout}")
    out = {}
    for tok in line.split()[1:]:
        if "=" in tok:
            k, v = tok.split("=", 1)
            if k in ("channel", "head_fact"):
                out[k] = v
            else:
                try:
                    out[k] = int(v)
                except ValueError:
                    out[k] = v
    return out


def make_stub(work, name, status="200", exit_code=0, raw_stdout=None):
    fdir = os.path.join(work, "secrets", "fake-" + name)
    os.makedirs(fdir, exist_ok=True)
    exe = os.path.join(fdir, "curl.exe" if IS_WIN else "curl")
    shutil.copy2(FAKE, exe)
    if not IS_WIN:
        os.chmod(exe, 0o755)
    rec = os.path.join(fdir, "rec")
    os.makedirs(rec, exist_ok=True)
    cfg_path = (exe[:-4] + ".cfg") if IS_WIN and exe.lower().endswith(".exe") else (exe + ".cfg")
    lines = [f"record_dir={bpath(rec)}", f"status={status}", f"exit={exit_code}"]
    if raw_stdout is not None:
        lines.append(f"raw_stdout={raw_stdout}")
    write_file(cfg_path, "\n".join(lines) + "\n", 0o600)
    return bpath(exe), rec


def stub_info(rec):
    p = os.path.join(rec, "info.txt")
    if not os.path.isfile(p):
        return None
    out = {}
    for ln in read_text(p).splitlines():
        if "=" in ln:
            k, v = ln.split("=", 1)
            out[k] = v
    return out


def stub_argv(rec):
    p = os.path.join(rec, "argv.txt")
    return read_text(p).splitlines() if os.path.isfile(p) else []


def stub_stdin(rec):
    p = os.path.join(rec, "stdin.txt")
    return read_text(p) if os.path.isfile(p) else ""


def seed_spec(db, spec_text):
    spec = os.path.join(os.path.dirname(db), "seed-" + secrets.token_hex(4) + ".txt")
    write_file(spec, spec_text, 0o600)
    r = must_bin(["seed", bpath(db), bpath(spec)])
    payloads = {}
    for ln in r.stdout.splitlines():
        if ln.startswith("PAYLOAD "):
            _, fid, canon = ln.split(" ", 2)
            payloads[fid] = canon
    need("SEEDED" in r.stdout and "failures=0" in r.stdout, f"seed falhou: {r.stdout}")
    return payloads


def hmac_sig(key_bytes, wid, ts, body_bytes):
    msg = (wid + "." + ts + ".").encode("ascii") + body_bytes
    mac = hmac.new(key_bytes, msg, hashlib.sha256).digest()
    return "v1," + base64.b64encode(mac).decode("ascii")


def rss_kb(pid):
    try:
        if IS_WIN:
            import ctypes
            from ctypes import wintypes

            class PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x0400 | 0x0010, False, int(pid))
            if not h:
                return 0
            try:
                pmc = PMC()
                pmc.cb = ctypes.sizeof(PMC)
                ok = ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb)
                if not ok:
                    return 0
                return int(pmc.WorkingSetSize // 1024)
            finally:
                k32.CloseHandle(h)
        else:
            with open(f"/proc/{int(pid)}/status") as f:
                for ln in f:
                    if ln.startswith("VmRSS:"):
                        return int(ln.split()[1])
    except Exception:
        return 0
    return 0


# ---------------------------------------------------------------------------
# Parte A: funcoes puras
# ---------------------------------------------------------------------------

def part_a(ck):
    work = WORK
    cand = os.path.join(work, "secrets", "candidates.txt")
    lines = [
        "b_ok|bearer|tok_Alpha-1.2_3/4+5=~",
        "b_eol|bearer|\\n\\rtok_Alpha-1=\\r\\n",
        "b_bad|bearer|tok alpha",
        "b_empty|bearer|\\n\\r",
        "b_long|bearer|" + ("a" * 16385),
        "w_ok|standard-webhooks|whsec_YWJjZGVmZ2hpamtsbW5vcA==",
        "w_eol|standard-webhooks|whsec_YWJjZGVmZ2hpamtsbW5vcA==\\n",
        "w_nopfx|standard-webhooks|YWJjZGVmZ2hpamtsbW5vcA==",
        "w_bad|standard-webhooks|whsec_not-base64!!",
        "w_empty|standard-webhooks|whsec_",
        "w_pad|standard-webhooks|whsec_YWJ",
    ]
    write_file(cand, "\n".join(lines) + "\n", 0o600)
    r = must_bin(["unit", bpath(cand)])
    urls = {}
    sec = {}
    backoffs = []
    classes = {}
    fmt = {}
    canon_eq = {}
    fmt_id = {}
    fmt_err = {}
    fmt_req = {}
    flags = {}
    for ln in r.stdout.splitlines():
        if ln.startswith("URL "):
            _, label, v = ln.split(" ", 2)
            urls[label] = int(v)
        elif ln.startswith("SECRET "):
            _, label, st, val = ln.split(" ", 3)
            sec[label] = (st, val)
        elif ln.startswith("BACKOFF "):
            m = re.search(r"a=(\d+) d=(\d+) ok=(\d+)", ln)
            if m:
                backoffs.append((int(m.group(1)), int(m.group(2)), int(m.group(3))))
        elif ln.startswith("CLASS "):
            parts = ln.split(" ")
            classes[(parts[1], parts[2])] = parts[3]
        elif ln.startswith("FMT "):
            parts = ln.split(" ", 3)
            fmt[(parts[1], parts[2])] = parts[3]
        elif ln.startswith("CANON_EQ "):
            _, case, v = ln.split(" ")
            canon_eq[case] = int(v)
        elif ln.startswith("FMT_ID "):
            _, case, v = ln.split(" ")
            fmt_id[case] = v
        elif ln.startswith("FMT_ERR "):
            parts = ln.split(" ")
            fmt_err[parts[1] + "_" + parts[2]] = parts[-1]
        elif ln.startswith("FMT_BAD"):
            parts = ln.split(" ")
            fmt_err[parts[0]] = parts[-1]
        elif ln.startswith("FMT_REQ "):
            parts = ln.split(" ", 2)
            fmt_req[parts[1]] = parts[2]
        elif ln.startswith("FMT_REQ_ERR "):
            parts = ln.split(" ", 2)
            fmt_err["FMT_REQ_" + parts[1]] = parts[2]
        elif ln.startswith("CURLCFG_"):
            k, v = ln.split(" ")
            flags[k] = int(v)
    print("A unit: urls=%d segredos=%d backoffs=%d classes=%d formatos=%d" % (
        len(urls), len(sec), len(backoffs), len(classes), len(fmt)), flush=True)

    exp_urls = {
        "https_ok": 1, "https_port_query": 1, "http_loopback": 1, "http_loopback_sem_porta": 1,
        "http_ipv6": 1, "http_remoto": 0, "https_userinfo": 0, "http_userinfo": 0, "fragmento": 0,
        "crlf": 0, "sem_host": 0, "porta_zero": 0, "porta_alta": 0, "host_mentira": 0,
        "ftp": 0, "vazia": 0, "espaco": 0, "localhost_http": 0,
    }
    for k, v in exp_urls.items():
        need(urls.get(k) == v, f"url {k}: {urls.get(k)} != {v}")
    ck.ok("A1 url_validacao casos=18 aceitos=5 recusados=13")

    need(flags.get("CURLCFG_CRLF") == 1 and flags.get("CURLCFG_LF") == 1 and flags.get("CURLCFG_NUL") == 1,
         f"curl cfg controle: {flags}")
    need(flags.get("CURLCFG_ESCAPE") == 1, f"curl cfg escape: {flags}")
    ck.ok("A2 curl_config crlf=recusado lf=recusado nul=recusado escape=ok")

    exp_sec = {
        "b_ok": ("ok", "bearer"), "b_eol": ("ok", "bearer"),
        "b_bad": ("err", "secret_invalid"), "b_empty": ("err", "secret_empty"),
        "b_long": ("err", "secret_too_large"),
        "w_ok": ("ok", "webhooks"), "w_eol": ("ok", "webhooks"),
        "w_nopfx": ("err", "secret_invalid"), "w_bad": ("err", "secret_invalid"),
        "w_empty": ("err", "secret_invalid"), "w_pad": ("err", "secret_invalid"),
    }
    for k, v in exp_sec.items():
        need(sec.get(k) == v, f"segredo {k}: {sec.get(k)} != {v}")
    ck.ok("A3 validacao_segredo casos=11 aceitos=3 recusados=8 sem_eco=1")

    need(len(backoffs) == 13 and all(b[2] == 1 for b in backoffs), f"backoff: {backoffs}")
    seq1 = [b[1] for b in backoffs[:8]]
    seq2 = [b[1] for b in backoffs[8:]]
    need(seq1 == [1000, 2000, 4000, 8000, 16000, 32000, 60000, 60000], f"backoff1: {seq1}")
    need(seq2 == [100, 200, 400, 400, 400], f"backoff2: {seq2}")
    ck.ok("A4 backoff crescente seq=1000,2000,4000,8000,16000,32000,60000,60000 teto=ok fracionado=100,200,400,400,400")

    codes_ok = {200, 201, 202, 204, 301, 302, 400, 401, 403, 404, 408, 422, 429, 500, 503}
    for auth in ("bearer", "standard-webhooks"):
        for code in sorted(codes_ok):
            got = classes.get((auth, f"status_{code}"))
            if auth == "bearer":
                exp = "success" if code == 200 else ("retry" if code in (408, 429) or 500 <= code <= 599 else "pause")
            else:
                exp = "success" if code == 202 else ("retry" if code in (408, 429) or 500 <= code <= 599 else "pause")
            need(got == exp, f"classe {auth} {code}: {got} != {exp}")
    fails = {
        "fail_timeout": "retry", "fail_spawn": "retry", "fail_no_status": "retry",
        "fail_curl_exit_7": "retry", "fail_temp_error": "retry",
        "fail_bad_url": "pause", "fail_body_too_large": "pause",
    }
    for k, exp in fails.items():
        got = classes.get(("bearer", k)) or classes.get(("standard-webhooks", k))
        need(got == exp, f"classe {k}: {got} != {exp}")
    ck.ok("A5 classificacao status=30 falhas=7 200_bearer=success 202_sw=success 2xx_errado=pause 4xx=pause 408/429/5xx=retry")

    text = "Texto com \"aspas\", barra \\ e ação\nsegunda linha"
    titles = {
        "run_completed": "Relatório \"ação\"\nlinha — café",
        "run_failed": "Relatório \"ação\"\nlinha — café",
        "run_cancelled": None,
        "req_open_approval": "Relatório \"ação\"\nlinha — café",
        "req_open_question": "Relatório \"ação\"\nlinha — café",
        "req_resolved": None,
        "bridge_alert": None,
    }
    types = {
        "run_completed": "run.completed", "run_failed": "run.failed", "run_cancelled": "run.cancelled",
        "req_open_approval": "request.opened", "req_open_question": "request.opened",
        "req_resolved": "request.resolved", "bridge_alert": "bridge.alert",
    }
    fact_ids = {
        "run_completed": "fmt-run-completed", "run_failed": "fmt-run-failed",
        "run_cancelled": "fmt-run-cancelled", "req_open_approval": "fmt-open-approval",
        "req_open_question": "fmt-open-question", "req_resolved": "fmt-resolved",
        "bridge_alert": "fmt-alert",
    }
    muse = {
        "run_completed": ("run", "completed"), "run_failed": ("run", "failed"),
        "run_cancelled": ("run", "cancelled"), "req_open_approval": ("request", "approval"),
        "req_open_question": ("request", "question"), "req_resolved": ("request", "resolved"),
        "bridge_alert": ("run", "alert"),
    }
    for case, typ in types.items():
        need(canon_eq.get(case) == 1, f"canonical nao igual em {case}")
        canon = fmt[(case, "canonical")]
        cj = json.loads(canon)
        need(cj["type"] == typ, f"canonical type {case}: {cj['type']}")
        need(cj["text"] == text, f"canonical text {case}: {cj['text']!r}")
        cid = fmt_id.get(case, "")
        need(cid == cj["id"] and len(cid) == 64, f"id {case}: {cid!r}")
        m = json.loads(fmt[(case, "muse")])
        need(set(m.keys()) == {"type", "text", "event", "state", "title"}, f"muse chaves {case}: {m.keys()}")
        need(m["type"] == "event" and m["text"] == text and m["title"] == titles[case],
             f"muse campos {case}: {m}")
        need((m["event"], m["state"]) == muse[case], f"muse evento {case}: {m['event']}/{m['state']}")
        mx = json.loads(fmt[(case, "max")])
        need(list(mx.keys()) == ["type", "title", "content", "numbers", "tags", "media_url", "timestamp"],
             f"max chaves {case}: {list(mx.keys())}")
        need(mx["type"] == typ and mx["title"] == titles[case] and mx["content"] == text,
             f"max campos {case}: {mx}")
        need(mx["numbers"] == [] and mx["tags"] == [] and mx["media_url"] is None
             and mx["timestamp"] == "2026-12-27T12:34:56.789Z", f"max fixos {case}: {mx}")
        raw_m = fmt[(case, "muse")]
        raw_x = fmt[(case, "max")]
        fid = fact_ids[case]
        need(cid not in raw_m and cid not in raw_x, f"id canonico vazou em {case}")
        need(fid not in raw_m and fid not in raw_x, f"id do fato vazou em {case}")
        need("thread" not in m and "id" not in m and "thread" not in mx and "id" not in mx,
             f"chave interna em {case}")
    need(fmt_err.get("FMT_BAD_JSON") == "bad_payload", f"bad json: {fmt_err}")
    need(fmt_err.get("FMT_BAD_FORMAT") == "unknown_format", f"bad format: {fmt_err}")
    need(fmt_err.get("FMT_BAD_MUSE_TYPE") == "bad_payload", f"bad muse type: {fmt_err}")
    need("FMT_REQ_canonical" not in fmt_err and "FMT_REQ_muse" not in fmt_err and "FMT_REQ_max" not in fmt_err, f"FMT_REQ erro: {fmt_err}")
    rc = json.loads(fmt_req["canonical"])
    need(rc["request"] == {"kind": "approval", "ref": "r_1234abcd", "code": "ABCD2345",
                           "choices": ["approve", "deny"], "expires_at": "2026-12-28T12:34:56.789Z"},
         f"canonical request: {rc['request']}")
    rm = json.loads(fmt_req["muse"])
    need(list(rm.keys()) == ["type", "text", "event", "state", "title"], f"muse req chaves: {rm}")
    need("r_1234abcd" not in fmt_req["muse"] and "ABCD2345" not in fmt_req["muse"] and "request" not in rm,
         f"muse vazou ref/code: {fmt_req['muse']}")
    rx = json.loads(fmt_req["max"])
    need(list(rx.keys()) == ["type", "title", "content", "numbers", "tags", "media_url", "timestamp"], f"max req chaves: {rx}")
    need(rx["tags"] == ["ref:r_1234abcd", "code:ABCD2345"], f"max tags ref/code: {rx['tags']}")
    need(rx["content"] == "Aprovação pedida", f"max content req: {rx['content']}")
    ck.ok("A6 formatos canonical_byte_igual=7 muse=7 max=7 escape_aspas_quebras_acentos=ok sem_id_interno=ok erros=3 req_ref_code=canal_e_max_sem_vazar_muse")


# ---------------------------------------------------------------------------
# Parte B: http_out com curl real e falso
# ---------------------------------------------------------------------------

def part_b(ck):
    work = WORK
    # B1 bearer via outbox / curl real
    srv_a = Server(lambda rec, h: (200, {"Content-Type": "text/plain"}, b"ok"))
    token = "tok_alpha-" + secrets.token_hex(8)
    cfg = base_config([out_channel("alpha", f"http://127.0.0.1:{srv_a.port}/hook", "bearer", "canonical")])
    base, root, db, tmp = make_env(work, "b1", cfg, {"alpha": token + "\n"})
    must_bin(["init", bpath(db), "alpha"])
    payloads = seed_spec(db, "b1fact|run.completed|T||corpo b1|alpha\n")
    canon = payloads["b1fact"]
    stopf = os.path.join(base, "stop")
    proc = start_outbox(root, db, stopf, ["--poll-ms", "10", "--max-time", "5", "--connect-timeout", "2"], tmp_base=tmp)
    okw = wait_for(lambda: srv_a.count() >= 1, 4.0)
    res = stop_outbox(proc, stopf)
    need(okw and srv_a.count() == 1, f"B1 nao recebeu: {srv_a.count()}")
    rec = srv_a.reqs()[0]
    need(rec["headers"].get("authorization") == "Bearer " + token, "B1 Authorization errado")
    need(rec["headers"].get("content-type") == "application/json", f"B1 content-type: {rec['headers'].get('content-type')}")
    need(rec["headers"].get("user-agent") == "ponte-blood", f"B1 user-agent: {rec['headers'].get('user-agent')}")
    need(rec["body"].decode("utf-8") == canon, "B1 corpo diferente do canonico")
    need(res["stats"]["alpha"]["delivered"] == 1 and res["stats"]["alpha"]["failed"] == 0, f"B1 stats {res['stats']}")
    need(token not in res["out"] and token not in res["err"], "B1 segredo na saida")
    ck.ok("B1 bearer_post header=Bearer corpo_byte_igual=1 status=200 delivered=1 ua=ponte-blood")
    srv_a.stop()

    # B2 fake curl: segredo fora do argv, cabecalhos por stdin, corpo 0600/DACL e apagado
    curl_path, recdir = make_stub(work, "b2", status="200")
    token2 = "tok_beta-" + secrets.token_hex(8)
    cfg = base_config([out_channel("alpha", "https://example.invalid/hook", "bearer", "canonical")])
    base, root, db, tmp = make_env(work, "b2", cfg, {"alpha": token2})
    must_bin(["init", bpath(db), "alpha"])
    payloads = seed_spec(db, "b2fact|run.completed|T||corpo b2|alpha\n")
    canon = payloads["b2fact"]
    stopf = os.path.join(base, "stop")
    proc = start_outbox(root, db, stopf,
                        ["--poll-ms", "10", "--curl-path", curl_path, "--max-time", "7", "--connect-timeout", "3"],
                        tmp_base=tmp)
    okw = wait_for(lambda: stub_info(recdir) is not None, 4.0)
    res = stop_outbox(proc, stopf)
    need(okw, "B2 fake curl nao foi chamado")
    info = stub_info(recdir)
    argv = stub_argv(recdir)
    stdin_txt = stub_stdin(recdir)
    body_txt = read_text(os.path.join(recdir, "body.txt"))
    need(info.get("has_L") == "0" and info.get("config_stdin") == "1" and info.get("has_data_binary") == "1",
         f"B2 flags: {info}")
    need(info.get("body_read") == "1" and info.get("body_safe") == "1" and info.get("dir_safe") == "1",
         f"B2 seguranca do corpo: {info}")
    need(info.get("status_out") == "200" and info.get("exit") == "0", f"B2 saida: {info}")
    need(all(token2 not in a for a in argv), "B2 segredo apareceu no argv")
    need("Authorization: Bearer " + token2 in stdin_txt, "B2 Authorization ausente no stdin")
    need("Content-Type: application/json" in stdin_txt, "B2 Content-Type ausente no stdin")
    pairs = list(zip(argv, argv[1:]))
    for pair in (("--noproxy", "*"), ("--proto", "=https,http"), ("--write-out", "%{http_code}"),
                 ("--output", "NUL" if IS_WIN else "/dev/null"), ("--user-agent", "ponte-blood"),
                 ("--connect-timeout", "3"), ("--max-time", "7"), ("--config", "-")):
        need(pair in pairs, f"B2 argv falta {pair}: {argv}")
    need(argv[-1] == "https://example.invalid/hook", f"B2 url no fim: {argv[-1]}")
    need(not any(a in ("-L", "--location") for a in argv), "B2 -L presente")
    need(body_txt == canon, "B2 corpo do arquivo diferente")
    need("ponte-http-" in info.get("body_path", "") and info.get("body_path", "").endswith("body"),
         f"B2 caminho temporario fora do padrao: {info.get('body_path')}")
    need(len(os.listdir(tmp)) == 0, f"B2 temporarios sobraram: {os.listdir(tmp)}")
    need(res["stats"]["alpha"]["delivered"] == 1, f"B2 stats: {res['stats']}")
    need(token2 not in res["out"] and token2 not in res["err"], "B2 segredo na saida")
    ck.ok("B2 segredo_fora_argv=1 cabecalho_stdin=1 body_safe=1 dir_safe=1 temporarios_restantes=0 argv_n=%d" % len(argv))
    shutil.rmtree(os.path.dirname(recdir), ignore_errors=True)

    # B3 URL remota http / userinfo recusadas sem chamar curl
    curl3, rec3 = make_stub(work, "b3", status="200")
    tmp3 = os.path.join(work, "b3tmp")
    os.makedirs(tmp3, exist_ok=True)
    for u in ("http://example.invalid/hook", "https://user@example.invalid/hook",
              "http://user:pass@127.0.0.1:1/hook"):
        r = must_bin(["http-send", "--url", u, "--body", "{}", "--tmp-base", bpath(tmp3), "--curl-path", curl3])
        need("SEND error=bad_url" in r.stdout, f"B3 {u}: {r.stdout}")
    need(not os.path.exists(os.path.join(rec3, "argv.txt")), "B3 curl foi chamado")
    need(len(os.listdir(tmp3)) == 0, "B3 temporarios sobraram")
    ck.ok("B3 url http_remoto/userinfo recusadas=3 curl_chamado=0 temporarios=0")

    # B4 302 nao seguido
    srv_r = Server(lambda rec, h: ((302, {"Location": "/target"}, b"") if rec["path"] == "/redirect"
                                   else (200, {}, b"target")))
    tmp4 = os.path.join(work, "b4tmp")
    os.makedirs(tmp4, exist_ok=True)
    r = must_bin(["http-send", "--url", f"http://127.0.0.1:{srv_r.port}/redirect", "--body", "{}",
                  "--tmp-base", bpath(tmp4), "--max-time", "5"])
    need("SEND status=302" in r.stdout, f"B4 status: {r.stdout}")
    need(srv_r.count("/redirect") == 1 and srv_r.count("/target") == 0,
         f"B4 requisicoes redirect={srv_r.count('/redirect')} target={srv_r.count('/target')}")
    need(len(os.listdir(tmp4)) == 0, "B4 temporarios sobraram")
    ck.ok("B4 redirect status=302 seguido=0 requisicoes=1")
    srv_r.stop()

    # B5 timeout em servidor lento > max-time
    slow_release = threading.Event()
    def slow_responder(rec, h):
        slow_release.wait(2.2)
        return (200, {}, b"tarde")
    srv_s = Server(slow_responder)
    tmp5 = os.path.join(work, "b5tmp")
    os.makedirs(tmp5, exist_ok=True)
    t0 = time.monotonic()
    r = must_bin(["http-send", "--url", f"http://127.0.0.1:{srv_s.port}/slow", "--body", "{}",
                  "--tmp-base", bpath(tmp5), "--max-time", "1", "--connect-timeout", "1"], timeout=20)
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    need("SEND error=timeout" in r.stdout, f"B5 saida: {r.stdout}")
    need(600 <= elapsed_ms <= 3000, f"B5 tempo {elapsed_ms:.0f}ms")
    slow_release.set()
    need(len(os.listdir(tmp5)) == 0, "B5 temporarios sobraram")
    ck.ok("B5 slow_max_time error=timeout elapsed_ms=%d" % int(elapsed_ms))
    srv_s.stop()

    # B6 conexao recusada (o Windows do CI leva mais de 1 s para devolver a recusa)
    dead_port = allocate_port()
    tmp6 = os.path.join(work, "b6tmp")
    os.makedirs(tmp6, exist_ok=True)
    r = must_bin(["http-send", "--url", f"http://127.0.0.1:{dead_port}/hook", "--body", "{}",
                  "--tmp-base", bpath(tmp6), "--max-time", "15", "--connect-timeout", "10"])
    need("SEND error=curl_exit_7" in r.stdout, f"B6 saida: {r.stdout}")
    ck.ok("B6 conexao_recusada error=curl_exit_7")

    # B7 status invalido e status HTTP de erro
    curl7, rec7 = make_stub(work, "b7", status="200", raw_stdout="abc", exit_code=0)
    tmp7 = os.path.join(work, "b7tmp")
    os.makedirs(tmp7, exist_ok=True)
    r = must_bin(["http-send", "--url", "https://example.invalid/hook", "--body", "{}",
                  "--tmp-base", bpath(tmp7), "--curl-path", curl7])
    need("SEND error=no_status" in r.stdout, f"B7 saida invalida: {r.stdout}")
    srv_e = Server(lambda rec, h: (500, {}, b"erro"))
    r = must_bin(["http-send", "--url", f"http://127.0.0.1:{srv_e.port}/err", "--body", "{}",
                  "--tmp-base", bpath(tmp7), "--max-time", "5"])
    need("SEND status=500" in r.stdout, f"B7 status 500: {r.stdout}")
    ck.ok("B7 status_invalido error=no_status status_http=500")
    srv_e.stop()
    shutil.rmtree(os.path.dirname(rec7), ignore_errors=True)

    # B8 corpo > limite recusado antes do curl; limite exato aceito
    curl8, rec8 = make_stub(work, "b8", status="200")
    tmp8 = os.path.join(work, "b8tmp")
    os.makedirs(tmp8, exist_ok=True)
    r = must_bin(["http-send", "--url", "https://example.invalid/hook", "--body", "0123456789X",
                  "--max-body", "10", "--tmp-base", bpath(tmp8), "--curl-path", curl8])
    need("SEND error=body_too_large" in r.stdout, f"B8 limite: {r.stdout}")
    need(not os.path.exists(os.path.join(rec8, "argv.txt")), "B8 curl chamado com corpo grande")
    r = must_bin(["http-send", "--url", "https://example.invalid/hook", "--body", "0123456789",
                  "--max-body", "10", "--tmp-base", bpath(tmp8), "--curl-path", curl8])
    need("SEND status=200" in r.stdout, f"B8 limite exato: {r.stdout}")
    need(os.path.exists(os.path.join(rec8, "argv.txt")), "B8 curl nao chamado no limite exato")
    ck.ok("B8 body_limit grande=recusado_antes_do_curl=1 limite_exato=aceito")
    shutil.rmtree(os.path.dirname(rec8), ignore_errors=True)

    # B9 resposta grande nao estoura memoria
    big_size = 16 * 1024 * 1024
    srv_big = Server(lambda rec, h: (200, {"Content-Type": "application/octet-stream"}, ("stream", big_size)))
    tmp9 = os.path.join(work, "b9tmp")
    os.makedirs(tmp9, exist_ok=True)
    args = [BIN, "http-send", "--url", f"http://127.0.0.1:{srv_big.port}/big", "--body", "{}",
            "--tmp-base", bpath(tmp9), "--max-time", "15", "--connect-timeout", "2"]
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         encoding="utf-8", errors="replace")
    base_rss = rss_kb(p.pid)
    peak_rss = base_rss
    t0 = time.monotonic()
    while p.poll() is None and time.monotonic() - t0 < 20:
        cur = rss_kb(p.pid)
        if cur > peak_rss:
            peak_rss = cur
        time.sleep(0.01)
    out9, err9 = p.communicate(timeout=10)
    need(p.returncode == 0 and "SEND status=200" in out9, f"B9 saida: rc={p.returncode} out={out9} err={err9}")
    need(srv_big.app.big_sent == big_size, f"B9 servidor enviou {srv_big.app.big_sent} de {big_size}")
    need(len(out9.strip().splitlines()) == 1, f"B9 saida inesperada: {out9!r}")
    delta_kb = peak_rss - base_rss
    need(base_rss == 0 or delta_kb < 60 * 1024, f"B9 rss cresceu {delta_kb} kB (base={base_rss} pico={peak_rss})")
    ck.ok("B9 resposta_grande mb=16 status=200 rss_base_kb=%d rss_pico_kb=%d saida_linhas=1" % (base_rss, peak_rss))
    srv_big.stop()

    # B10 cabecalho com aspas/barra chega igual; CR/LF recusado antes do curl
    srv_h = Server(lambda rec, h: (200, {}, b"ok"))
    tmp10 = os.path.join(work, "b10tmp")
    os.makedirs(tmp10, exist_ok=True)
    r = must_bin(["http-send", "--url", f"http://127.0.0.1:{srv_h.port}/echo", "--body", "{}",
                  "--header", 'X-Quoted: a"b\\c', "--tmp-base", bpath(tmp10), "--max-time", "5"])
    need("SEND status=200" in r.stdout, f"B10 status: {r.stdout}")
    got_h = srv_h.reqs()[0]["headers"].get("x-quoted")
    need(got_h == 'a"b\\c', f"B10 cabecalho chegou {got_h!r}")
    curl10, rec10 = make_stub(work, "b10", status="200")
    r = must_bin(["http-send", "--url", "https://example.invalid/hook", "--body", "{}",
                  "--header", "X-Test: a\rb", "--tmp-base", bpath(tmp10), "--curl-path", curl10])
    need("SEND error=bad_header" in r.stdout, f"B10 crlf: {r.stdout}")
    need(not os.path.exists(os.path.join(rec10, "argv.txt")), "B10 crlf chamou curl")
    ck.ok("B10 header_escape igual=1 crlf_recusado=1 curl_chamado=0")
    srv_h.stop()
    shutil.rmtree(os.path.dirname(rec10), ignore_errors=True)


# ---------------------------------------------------------------------------
# Parte C: standard-webhooks
# ---------------------------------------------------------------------------

def part_c(ck):
    work = WORK
    key = secrets.token_bytes(24)
    whsec = "whsec_" + base64.b64encode(key).decode("ascii")
    state = {"signatures_ok": 0, "bad_sig": 0, "ids": [], "ts": []}

    def responder(rec, h):
        body = rec["body"]
        wid = rec["headers"].get("webhook-id", "")
        ts = rec["headers"].get("webhook-timestamp", "")
        sig = rec["headers"].get("webhook-signature", "")
        exp = hmac_sig(key, wid, ts, body)
        if sig == exp:
            state["signatures_ok"] += 1
        else:
            state["bad_sig"] += 1
        state["ids"].append(wid)
        state["ts"].append(ts)
        if len([r for r in srv.app.requests if r["path"] == "/hook"]) == 1:
            return (500, {}, b"retry")
        return (202, {}, b"ok")

    srv = Server(responder)
    cfg = base_config([out_channel("beta", f"http://127.0.0.1:{srv.port}/hook", "standard-webhooks", "canonical")])
    base, root, db, tmp = make_env(work, "c1", cfg, {"beta": whsec + "\n"})
    must_bin(["init", bpath(db), "beta"])
    payloads = seed_spec(db, "c1fact|request.opened|T|question|Pergunta \"x\"|beta\n")
    canon = payloads["c1fact"]
    stopf = os.path.join(base, "stop")
    proc = start_outbox(root, db, stopf,
                        ["--poll-ms", "10", "--backoff-base-ms", "1200", "--backoff-max-ms", "1200",
                         "--max-time", "5", "--connect-timeout", "2"], tmp_base=tmp)
    okw = wait_for(lambda: srv.count() >= 2, 6.0)
    res = stop_outbox(proc, stopf)
    need(okw and srv.count() == 2, f"C1 tentativas: {srv.count()}")
    need(state["bad_sig"] == 0 and state["signatures_ok"] == 2, f"C1 assinaturas: {state}")
    reqs = srv.reqs()
    need(reqs[0]["headers"].get("content-type") == "application/json", "C1 content-type")
    need(state["ids"][0] == state["ids"][1] and state["ids"][0].startswith("evt_"), f"C1 webhook-id: {state['ids']}")
    cj = json.loads(canon)
    need(state["ids"][0] == "evt_" + cj["id"], "C1 webhook-id nao veio do id canonico")
    need(all(r["body"].decode("utf-8") == canon for r in reqs), "C1 corpo diferente")
    need(int(state["ts"][1]) > int(state["ts"][0]), f"C1 timestamp nao mudou: {state['ts']}")
    need(res["stats"]["beta"]["delivered"] == 1 and res["stats"]["beta"]["failed"] == 1,
         f"C1 stats: {res['stats']}")
    need(whsec not in res["out"] and whsec not in res["err"], "C1 segredo na saida")
    ck.ok("C1 standard_webhooks assinatura_ok=%d assinatura_ruim=0 id_estavel=1 id=%s... tentativas=2 ts_mudou=%d->%d delivered=1 failed=1" % (
        state["signatures_ok"], state["ids"][0][:12], int(state["ts"][0]), int(state["ts"][1])))
    srv.stop()

    # C2 segredo ausente/invalido pausa so o canal; outro segue
    srv_b = Server(lambda rec, h: (202, {}, b"ok"))
    srv_g = Server(lambda rec, h: (202, {}, b"ok"))
    alpha_dead = allocate_port()
    cfg = base_config([
        out_channel("alpha", f"http://127.0.0.1:{alpha_dead}/hook", "bearer", "canonical"),
        out_channel("beta", f"http://127.0.0.1:{srv_b.port}/hook", "standard-webhooks", "canonical"),
        out_channel("gamma", f"http://127.0.0.1:{srv_g.port}/hook", "standard-webhooks", "canonical"),
    ])
    key2 = secrets.token_bytes(16)
    wh2 = "whsec_" + base64.b64encode(key2).decode("ascii")
    base, root, db, tmp = make_env(work, "c2", cfg, {
        "beta": wh2,
        "gamma": base64.b64encode(key2).decode("ascii") + "\n",
    })
    must_bin(["init", bpath(db), "alpha,beta,gamma"])
    seed_spec(db, "c2fact|run.failed|T||falhou|alpha,beta,gamma\n")
    stopf = os.path.join(base, "stop")
    proc = start_outbox(root, db, stopf, ["--poll-ms", "10", "--max-time", "5", "--connect-timeout", "2"], tmp_base=tmp)
    okw = wait_for(lambda: srv_b.count() >= 1, 4.0)
    time.sleep(0.1)
    res = stop_outbox(proc, stopf)
    need(okw and srv_b.count() == 1, f"C2 beta: {srv_b.count()}")
    need(srv_g.count() == 0, f"C2 gamma enviou: {srv_g.count()}")
    need(res["stats"]["alpha"]["paused"] == 1 and res["stats"]["alpha"]["reason"] == "secret_missing",
         f"C2 alpha stats: {res['stats'].get('alpha')}")
    need(res["stats"]["gamma"]["paused"] == 1 and res["stats"]["gamma"]["reason"] == "secret_invalid",
         f"C2 gamma stats: {res['stats'].get('gamma')}")
    need(res["stats"]["beta"]["delivered"] == 1 and res["stats"]["beta"]["paused"] == 0,
         f"C2 beta stats: {res['stats'].get('beta')}")
    dba = db_summary(db, "alpha")
    dbg = db_summary(db, "gamma")
    dbb = db_summary(db, "beta")
    need(dba["pausado"] == 1 and dba["pendentes"] == 1 and dba["entregues"] == 0, f"C2 alpha db: {dba}")
    need(dbg["pausado"] == 1 and dbg["pendentes"] == 1 and dbg["entregues"] == 0, f"C2 gamma db: {dbg}")
    need(dbb["entregues"] == 1 and dbb["pendentes"] == 0 and dbb["pausado"] == 0, f"C2 beta db: {dbb}")
    ck.ok("C2 segredo_invalido pausa_so_o_canal=1 alpha=secret_missing gamma=secret_invalid beta_entregue=1 beta_status=202")
    srv_b.stop()
    srv_g.stop()


# ---------------------------------------------------------------------------
# Parte D: formatos integrados (canonical byte a byte, muse, max)
# ---------------------------------------------------------------------------

def expected_muse(cj):
    t = cj["type"]
    if t == "run.completed":
        ev, st = "run", "completed"
    elif t == "run.failed":
        ev, st = "run", "failed"
    elif t == "run.cancelled":
        ev, st = "run", "cancelled"
    elif t == "request.opened":
        ev = "request"
        rk = (cj.get("request") or {}).get("kind")
        st = "question" if rk == "question" else "approval"
    elif t == "request.resolved":
        ev, st = "request", "resolved"
    else:
        ev, st = "run", "alert"
    return {"type": "event", "text": cj["text"], "event": ev, "state": st, "title": cj["thread"]["title"]}


def expected_max(cj):
    return {
        "type": cj["type"], "title": cj["thread"]["title"], "content": cj["text"],
        "numbers": [], "tags": [], "media_url": None, "timestamp": cj["occurred_at"],
    }


def part_d(ck):
    work = WORK
    srv = Server(lambda rec, h: (200, {}, b"ok"))
    cfg = base_config([
        out_channel("alpha", f"http://127.0.0.1:{srv.port}/alpha", "bearer", "canonical"),
        out_channel("beta", f"http://127.0.0.1:{srv.port}/beta", "bearer", "muse"),
        out_channel("gamma", f"http://127.0.0.1:{srv.port}/gamma", "bearer", "max"),
    ])
    tok = lambda: "tok_" + secrets.token_hex(6)
    base, root, db, tmp = make_env(work, "d1", cfg, {"alpha": tok(), "beta": tok(), "gamma": tok()})
    must_bin(["init", bpath(db), "alpha,beta,gamma"])
    cases = [
        ("fmt-run-completed", "run.completed", 'Relatório "ação" café', "", 'Texto "aspas" e ação \\ barra'),
        ("fmt-run-failed", "run.failed", 'Relatório "ação" café', "", 'Falha com "aspas"'),
        ("fmt-run-cancelled", "run.cancelled", "", "", "Cancelada ação"),
        ("fmt-open-approval", "request.opened", "Título", "approval", "Aprovação pedida"),
        ("fmt-open-question", "request.opened", "Título", "question", "Pergunta ação"),
        ("fmt-resolved", "request.resolved", "", "approval", "Resolvido"),
        ("fmt-alert", "bridge.alert", "", "", "Alerta crítico"),
    ]
    seed_lines = []
    for fid, tag, title, kind, text in cases:
        seed_lines.append("|".join([fid, tag, title, kind, text, "alpha,beta,gamma"]))
    payloads = seed_spec(db, "\n".join(seed_lines) + "\n")
    stopf = os.path.join(base, "stop")
    proc = start_outbox(root, db, stopf, ["--poll-ms", "10", "--max-time", "5", "--connect-timeout", "2"], tmp_base=tmp)
    okw = wait_for(lambda: srv.count("/alpha") >= 7 and srv.count("/beta") >= 7 and srv.count("/gamma") >= 7, 5.0)
    res = stop_outbox(proc, stopf)
    need(okw, f"D recebidos alpha={srv.count('/alpha')} beta={srv.count('/beta')} gamma={srv.count('/gamma')}")
    order = [c[0] for c in cases]
    canon_list = [payloads[fid] for fid in order]
    for ch, path in (("alpha", "/alpha"), ("beta", "/beta"), ("gamma", "/gamma")):
        rs = srv.reqs(path)
        need(len(rs) == 7, f"D {ch} recebeu {len(rs)}")
        need(res["stats"][ch]["delivered"] == 7, f"D stats {ch}: {res['stats'][ch]}")
        for i, rec in enumerate(rs):
            body = rec["body"].decode("utf-8")
            cj = json.loads(canon_list[i])
            if ch == "alpha":
                need(body == canon_list[i], f"D canonical byte {i} diferente")
            elif ch == "beta":
                got = json.loads(body)
                need(got == expected_muse(cj), f"D muse {i}: {got} != {expected_muse(cj)}")
                need(list(got.keys()) == ["type", "text", "event", "state", "title"], f"D muse chaves {i}")
                need(cj["id"] not in body and order[i] not in body, f"D muse id vazou {i}")
            else:
                got = json.loads(body)
                need(got == expected_max(cj), f"D max {i}: {got} != {expected_max(cj)}")
                need(list(got.keys()) == ["type", "title", "content", "numbers", "tags", "media_url", "timestamp"],
                     f"D max chaves {i}")
                need(cj["id"] not in body and order[i] not in body, f"D max id vazou {i}")
    ck.ok("D formatos_integrados canonical_byte_igual=7 muse=7 max=7 ordem=7 canais=3 delivered=21")
    srv.stop()


# ---------------------------------------------------------------------------
# Parte E: filas independentes, pausa, BLOOD_THREADS=1 (Gate 3)
# ---------------------------------------------------------------------------

def body_text(rec):
    return json.loads(rec["body"].decode("utf-8")).get("text")


def part_e(ck):
    work = WORK
    # E1: alpha/gamma online, beta fora do ar, delta desligado
    srv_a = Server(lambda rec, h: (200, {}, b"ok"))
    srv_g = Server(lambda rec, h: (202, {}, b"ok"))
    srv_d = Server(lambda rec, h: (200, {}, b"ok"))
    beta_port = allocate_port()
    gkey = secrets.token_bytes(24)
    gsec = "whsec_" + base64.b64encode(gkey).decode("ascii")
    cfg = base_config([
        out_channel("alpha", f"http://127.0.0.1:{srv_a.port}/hook", "bearer", "canonical", True, "all"),
        out_channel("beta", f"http://127.0.0.1:{beta_port}/hook", "bearer", "canonical", True, "all"),
        out_channel("gamma", f"http://127.0.0.1:{srv_g.port}/hook", "standard-webhooks", "canonical", True, "all"),
        out_channel("delta", f"http://127.0.0.1:{srv_d.port}/hook", "bearer", "canonical", False, "all"),
    ])
    atok = "tok_alpha-" + secrets.token_hex(6)
    btok = "tok_beta-" + secrets.token_hex(6)
    base, root, db, tmp = make_env(work, "e1", cfg, {"alpha": atok, "beta": btok, "gamma": gsec, "delta": "tok_delta-x"})
    sy = must_bin(["sync-config", bpath(root), bpath(db)])
    need("SYNC count=3" in sy.stdout and "ids=alpha,beta,gamma" in sy.stdout, f"E1 sync: {sy.stdout}")
    seed_lines = [f"q{i}|run.completed|T||msg-{i}|alpha,beta,gamma" for i in range(1, 6)]
    payloads = seed_spec(db, "\n".join(seed_lines) + "\n")
    stopf = os.path.join(base, "stop")
    tstart = time.monotonic()
    proc = start_outbox(root, db, stopf,
                        ["--poll-ms", "10", "--backoff-base-ms", "660000", "--backoff-max-ms", "660000",
                         "--max-time", "5", "--connect-timeout", "2"], tmp_base=tmp)
    okw = wait_for(lambda: srv_a.count() >= 5 and srv_g.count() >= 5, 2.5)
    got_ms = (time.monotonic() - tstart) * 1000.0
    esperar_tentativa_recusada()
    res = stop_outbox(proc, stopf)
    need(okw, f"E1 alpha={srv_a.count()} gamma={srv_g.count()}")
    need(got_ms < 2000.0, f"E1 tempo {got_ms:.0f}ms >= 2000ms")
    need(srv_d.count() == 0, f"E1 delta desligado recebeu {srv_d.count()}")
    a_bodies = [json.loads(r["body"].decode("utf-8"))["text"] for r in srv_a.reqs()]
    need(a_bodies == [f"msg-{i}" for i in range(1, 6)], f"E1 alpha ordem: {a_bodies}")
    need(all(r["headers"].get("authorization") == "Bearer " + atok for r in srv_a.reqs()), "E1 alpha auth")
    for r in srv_g.reqs():
        wid = r["headers"].get("webhook-id", "")
        ts = r["headers"].get("webhook-timestamp", "")
        sig = r["headers"].get("webhook-signature", "")
        need(sig == hmac_sig(gkey, wid, ts, r["body"]), "E1 gamma assinatura")
    need(res["rc"] == 0 and res["internal_ms"] is not None and res["internal_ms"] < 1000,
         f"E1 parada: rc={res['rc']} internal={res.get('internal_ms')}")
    need(res["ext_ms"] < 1500.0, f"E1 parada externa {res['ext_ms']:.0f}ms")
    need(res["stats"]["alpha"]["delivered"] == 5 and res["stats"]["gamma"]["delivered"] == 5,
         f"E1 stats alpha/gamma: {res['stats']}")
    need(res["stats"]["beta"]["failed"] == 1 and res["stats"]["beta"]["paused"] == 0,
         f"E1 stats beta: {res['stats'].get('beta')}")
    db_b = db_summary(db, "beta")
    need(db_b["pendentes"] == 5 and db_b["entregues"] == 0 and db_b["head_fact"] == "q1", f"E1 beta db: {db_b}")
    need(db_b["head_in_ms"] >= 600000, f"E1 beta backoff {db_b['head_in_ms']}ms < 10min simulados")
    # gamma recebeu 202? resposta do servidor foi 202; stats delivered confirma
    ck.ok("E1 filas_independentes alpha_ms=%d gamma_ms=%d beta_head_in_ms=%d entregues_alpha=5 entregues_gamma=5 beta_failed=1 beta_pendentes=5 delta_requests=0 parada_interna_ms=%d" % (
        int(got_ms), int(got_ms), db_b["head_in_ms"], res["internal_ms"]))

    # E2: beta volta (relogio simulado: vence a proxima tentativa) e recebe tudo em ordem, sem duplicar
    beta_srv = Server(lambda rec, h: (200, {}, b"ok"), port=beta_port)
    adv = must_bin(["advance-due", bpath(db), "beta"])
    need("ADVANCED channel=beta rows=5" in adv.stdout, f"E2 advance: {adv.stdout}")
    srv_a.clear()
    srv_g.clear()
    srv_d.clear()
    stopf2 = os.path.join(base, "stop2")
    proc2 = start_outbox(root, db, stopf2,
                         ["--poll-ms", "10", "--backoff-base-ms", "100", "--backoff-max-ms", "400",
                          "--max-time", "5", "--connect-timeout", "2"], tmp_base=tmp)
    okw2 = wait_for(lambda: beta_srv.count() >= 5, 4.0)
    time.sleep(0.2)
    res2 = stop_outbox(proc2, stopf2)
    need(okw2 and beta_srv.count() == 5, f"E2 beta recebeu {beta_srv.count()}")
    need(srv_a.count() == 0 and srv_g.count() == 0 and srv_d.count() == 0,
         f"E2 reenvio indevido a={srv_a.count()} g={srv_g.count()} d={srv_d.count()}")
    b_bodies = [json.loads(r["body"].decode("utf-8"))["text"] for r in beta_srv.reqs()]
    need(b_bodies == [f"msg-{i}" for i in range(1, 6)], f"E2 beta ordem: {b_bodies}")
    need(all(r["headers"].get("authorization") == "Bearer " + btok for r in beta_srv.reqs()), "E2 beta auth")
    need(all(r["body"].decode("utf-8") == payloads[f"q{i}"] for i, r in enumerate(beta_srv.reqs(), start=1)),
         "E2 beta payload diferente")
    need(res2["stats"]["beta"]["delivered"] == 5 and res2["stats"]["beta"]["failed"] == 0,
         f"E2 stats beta: {res2['stats'].get('beta')}")
    need(res2["internal_ms"] is not None and res2["internal_ms"] < 1000, f"E2 parada {res2.get('internal_ms')}")
    db_b2 = db_summary(db, "beta")
    need(db_b2["pendentes"] == 0 and db_b2["entregues"] == 5, f"E2 beta db: {db_b2}")
    ck.ok("E2 beta_voltou beta_entregues=5 ordem=1 duplicados=0 alpha_reenvio=0 gamma_reenvio=0 parada_interna_ms=%d" % res2["internal_ms"])

    # E3: canal pausado (401) nao envia; outros continuam
    srv_a3 = Server(lambda rec, h: (200, {}, b"ok"))
    srv_b3 = Server(lambda rec, h: (401, {}, b"no"))
    srv_g3 = Server(lambda rec, h: (202, {}, b"ok"))
    key3 = secrets.token_bytes(16)
    sec3 = "whsec_" + base64.b64encode(key3).decode("ascii")
    cfg3 = base_config([
        out_channel("alpha", f"http://127.0.0.1:{srv_a3.port}/hook", "bearer", "canonical"),
        out_channel("beta", f"http://127.0.0.1:{srv_b3.port}/hook", "bearer", "canonical"),
        out_channel("gamma", f"http://127.0.0.1:{srv_g3.port}/hook", "standard-webhooks", "canonical"),
    ])
    base3, root3, db3, tmp3 = make_env(work, "e3", cfg3, {"alpha": "tok_a3-" + secrets.token_hex(4), "beta": "tok_b3-" + secrets.token_hex(4), "gamma": sec3})
    must_bin(["sync-config", bpath(root3), bpath(db3)])
    seed3 = "\n".join([f"p{i}|run.completed|T||pausa-{i}|alpha,beta,gamma" for i in range(1, 5)]) + "\n"
    seed_spec(db3, seed3)
    stopf3 = os.path.join(base3, "stop")
    proc3 = start_outbox(root3, db3, stopf3,
                         ["--poll-ms", "10", "--backoff-base-ms", "100", "--backoff-max-ms", "400",
                          "--max-time", "5", "--connect-timeout", "2"], tmp_base=tmp3)
    okw3 = wait_for(lambda: srv_a3.count() >= 4 and srv_g3.count() >= 4 and srv_b3.count() >= 1, 4.0)
    time.sleep(0.2)
    res3 = stop_outbox(proc3, stopf3)
    need(okw3, f"E3 counts a={srv_a3.count()} b={srv_b3.count()} g={srv_g3.count()}")
    need(srv_b3.count() == 1, f"E3 beta pausado tentou {srv_b3.count()}")
    need(srv_a3.count() == 4 and srv_g3.count() == 4, "E3 outros nao entregaram tudo")
    need(res3["stats"]["beta"]["paused"] == 1 and res3["stats"]["beta"]["reason"] == "http_401"
         and res3["stats"]["beta"]["delivered"] == 0 and res3["stats"]["beta"]["failed"] == 0,
         f"E3 beta stats: {res3['stats'].get('beta')}")
    need(res3["internal_ms"] is not None and res3["internal_ms"] < 1000, f"E3 parada {res3.get('internal_ms')}")
    dbb3 = db_summary(db3, "beta")
    need(dbb3["pausado"] == 1 and dbb3["pendentes"] == 4 and dbb3["entregues"] == 0 and dbb3["head_attempts"] == 0,
         f"E3 beta db: {dbb3}")
    ck.ok("E3 canal_pausado 401_tentativas=1 beta_pausado=1 beta_pendentes=4 beta_entregues=0 alpha=4 gamma=4 parada_interna_ms=%d" % res3["internal_ms"])
    srv_a3.stop(); srv_b3.stop(); srv_g3.stop()

    # E3b: 2xx diferente do esperado (201 para bearer) = pausa, item permanece pendente
    srv_201 = Server(lambda rec, h: (201, {}, b"criado"))
    cfg201 = base_config([out_channel("alpha", f"http://127.0.0.1:{srv_201.port}/hook", "bearer", "canonical")])
    base201, root201, db201, tmp201 = make_env(work, "e3b", cfg201, {"alpha": "tok_201-" + secrets.token_hex(4)})
    must_bin(["init", bpath(db201), "alpha"])
    seed_spec(db201, "e201|run.completed|T||doisxx|alpha\n")
    stopf201 = os.path.join(base201, "stop")
    proc201 = start_outbox(root201, db201, stopf201,
                           ["--poll-ms", "10", "--backoff-base-ms", "100", "--backoff-max-ms", "400",
                            "--max-time", "5", "--connect-timeout", "2"], tmp_base=tmp201)
    okw201 = wait_for(lambda: srv_201.count() >= 1, 3.0)
    time.sleep(0.15)
    res201 = stop_outbox(proc201, stopf201)
    need(okw201 and srv_201.count() == 1, f"E3b tentativas: {srv_201.count()}")
    need(res201["stats"]["alpha"]["paused"] == 1 and res201["stats"]["alpha"]["reason"] == "http_201"
         and res201["stats"]["alpha"]["failed"] == 0, f"E3b stats: {res201['stats'].get('alpha')}")
    d201 = db_summary(db201, "alpha")
    need(d201["pausado"] == 1 and d201["pendentes"] == 1 and d201["head_attempts"] == 0, f"E3b db: {d201}")
    ck.ok("E3b 2xx_inesperado status=201 pausado=1 motivo=http_201 pendentes=1 tentativas=1")
    srv_201.stop()

    # E4: BLOOD_THREADS=1 com fila independente
    srv_a4 = Server(lambda rec, h: (200, {}, b"ok"))
    srv_g4 = Server(lambda rec, h: (200, {}, b"ok"))
    beta4 = allocate_port()
    cfg4 = base_config([
        out_channel("alpha", f"http://127.0.0.1:{srv_a4.port}/hook", "bearer", "canonical"),
        out_channel("beta", f"http://127.0.0.1:{beta4}/hook", "bearer", "canonical"),
        out_channel("gamma", f"http://127.0.0.1:{srv_g4.port}/hook", "bearer", "canonical"),
    ])
    base4, root4, db4, tmp4 = make_env(work, "e4", cfg4, {
        "alpha": "tok_a4-" + secrets.token_hex(4), "beta": "tok_b4-" + secrets.token_hex(4),
        "gamma": "tok_g4-" + secrets.token_hex(4),
    })
    must_bin(["sync-config", bpath(root4), bpath(db4)])
    seed4 = "\n".join([f"u{i}|run.completed|T||um-{i}|alpha,beta,gamma" for i in range(1, 4)]) + "\n"
    seed_spec(db4, seed4)
    stopf4 = os.path.join(base4, "stop")
    t4 = time.monotonic()
    proc4 = start_outbox(root4, db4, stopf4,
                         ["--poll-ms", "10", "--backoff-base-ms", "660000", "--backoff-max-ms", "660000",
                          "--max-time", "5", "--connect-timeout", "2"],
                         env_extra={"BLOOD_THREADS": "1"}, tmp_base=tmp4)
    okw4 = wait_for(lambda: srv_a4.count() >= 3 and srv_g4.count() >= 3, 3.0)
    ms4 = (time.monotonic() - t4) * 1000.0
    esperar_tentativa_recusada()
    res4 = stop_outbox(proc4, stopf4)
    need(okw4, f"E4 counts a={srv_a4.count()} g={srv_g4.count()}")
    need(ms4 < 2000.0, f"E4 tempo {ms4:.0f}ms")
    need(res4["stats"]["alpha"]["delivered"] == 3 and res4["stats"]["gamma"]["delivered"] == 3,
         f"E4 stats: {res4['stats']}")
    need(res4["stats"]["beta"]["failed"] == 1, f"E4 beta stats: {res4['stats'].get('beta')}")
    need(res4["internal_ms"] is not None and res4["internal_ms"] < 1000,
         f"E4 parada: {res4.get('internal_ms')}")
    dbb4 = db_summary(db4, "beta")
    need(dbb4["pendentes"] == 3 and dbb4["head_in_ms"] >= 600000, f"E4 beta db: {dbb4}")
    ck.ok("E4 blood_threads=1 alpha=3 gamma=3 ms=%d beta_failed=1 beta_head_in_ms=%d parada_interna_ms=%d" % (
        int(ms4), dbb4["head_in_ms"], res4["internal_ms"]))
    srv_a.stop(); srv_g.stop(); srv_d.stop(); beta_srv.stop()

    # E5: API publica basica run_outbox (wrapper sem contadores)
    srv_e5 = Server(lambda rec, h: (200, {}, b"ok"))
    cfg5 = base_config([out_channel("alpha", f"http://127.0.0.1:{srv_e5.port}/hook", "bearer", "canonical")])
    base5, root5, db5, tmp5 = make_env(work, "e5", cfg5, {"alpha": "tok_e5-" + secrets.token_hex(4)})
    must_bin(["init", bpath(db5), "alpha"])
    seed_spec(db5, "e5f|run.completed|T||api-basica|alpha\n")
    stopf5 = os.path.join(base5, "stop")
    proc5 = start_outbox(root5, db5, stopf5,
                         ["--poll-ms", "10", "--max-time", "5", "--connect-timeout", "2", "--basic", "1"],
                         tmp_base=tmp5)
    okw5 = wait_for(lambda: srv_e5.count() >= 1, 3.0)
    time.sleep(0.15)
    res5 = stop_outbox(proc5, stopf5)
    need(okw5 and srv_e5.count() == 1, f"E5 run_outbox: {srv_e5.count()}")
    need(res5["rc"] == 0 and res5["stop_req"] is not None and res5["stopped"] is not None,
         f"E5 saida: rc={res5['rc']} out={res5['out']}")
    d5 = db_summary(db5, "alpha")
    need(d5["entregues"] == 1 and d5["pendentes"] == 0, f"E5 db: {d5}")
    ck.ok("E5 api_run_outbox entregues=1 pendentes=0 wrapper=ok")
    srv_e5.stop()

    # E6: espera crescente real (2 falhas 500 e sucesso na 3a)
    srv_e6 = Server(lambda rec, h: ((500, {}, b"erro") if srv_e6.count() < 3 else (200, {}, b"ok")))
    cfg6 = base_config([out_channel("alpha", f"http://127.0.0.1:{srv_e6.port}/hook", "bearer", "canonical")])
    base6, root6, db6, tmp6 = make_env(work, "e6", cfg6, {"alpha": "tok_e6-" + secrets.token_hex(4)})
    must_bin(["init", bpath(db6), "alpha"])
    seed_spec(db6, "e6f|run.completed|T||crescente|alpha\n")
    stopf6 = os.path.join(base6, "stop")
    proc6 = start_outbox(root6, db6, stopf6,
                         ["--poll-ms", "10", "--backoff-base-ms", "150", "--backoff-max-ms", "300",
                          "--max-time", "5", "--connect-timeout", "2"], tmp_base=tmp6)
    okw6 = wait_for(lambda: srv_e6.count() >= 3, 4.0)
    time.sleep(0.15)
    res6 = stop_outbox(proc6, stopf6)
    need(okw6 and srv_e6.count() == 3, f"E6 tentativas: {srv_e6.count()}")
    ts = [r["t"] for r in srv_e6.reqs()]
    gap1 = (ts[1] - ts[0]) * 1000.0
    gap2 = (ts[2] - ts[1]) * 1000.0
    need(gap1 >= 110.0, f"E6 gap1 {gap1:.0f}ms")
    need(gap2 >= 240.0, f"E6 gap2 {gap2:.0f}ms")
    need(gap2 > gap1, f"E6 espera nao cresceu: {gap1:.0f} -> {gap2:.0f}")
    need(res6["stats"]["alpha"]["delivered"] == 1 and res6["stats"]["alpha"]["failed"] == 2,
         f"E6 stats: {res6['stats'].get('alpha')}")
    ck.ok("E6 espera_crescente_real tentativas=3 gaps_ms=%d,%d failed=2 delivered=1" % (int(gap1), int(gap2)))
    srv_e6.stop()
    srv_a4.stop(); srv_g4.stop()


# ---------------------------------------------------------------------------
# Parte F: queda entre o envio e a marcacao
# ---------------------------------------------------------------------------

def part_f(ck):
    work = WORK
    hold = threading.Event()
    release = threading.Event()
    counts = {"crash-1": 0, "crash-2": 0}
    bodies = {"crash-1": [], "crash-2": []}
    active_hold = {"enabled": True}

    def responder(rec, h):
        cj = json.loads(rec["body"].decode("utf-8"))
        key = cj.get("text", "")
        if key in counts:
            counts[key] += 1
            bodies[key].append(rec["body"])
            if key == "crash-2" and active_hold["enabled"]:
                hold.set()
                release.wait(8.0)
        return (200, {}, b"ok")

    srv = Server(responder)
    cfg = base_config([out_channel("alpha", f"http://127.0.0.1:{srv.port}/hook", "bearer", "canonical")])
    base, root, db, tmp = make_env(work, "f1", cfg, {"alpha": "tok_f-" + secrets.token_hex(6)})
    must_bin(["init", bpath(db), "alpha"])
    payloads = seed_spec(db, "crash-1|run.completed|T||crash-1|alpha\ncrash-2|run.completed|T||crash-2|alpha\n")
    stopf = os.path.join(base, "stop")
    proc = start_outbox(root, db, stopf, ["--poll-ms", "10", "--max-time", "30", "--connect-timeout", "2"], tmp_base=tmp)
    need(hold.wait(6.0), f"F servidor nao recebeu crash-2: counts={counts}")
    need(counts["crash-1"] == 1 and counts["crash-2"] == 1, f"F ordem/contagem antes da queda: {counts}")
    time.sleep(0.05)
    kill_proc(proc)
    release.set()
    time.sleep(0.25)
    # TerminateProcess/SIGKILL nao executa limpeza: o teste remove a pasta orfa
    # (ela contem apenas o corpo do aviso, nunca cabecalho/segredo).
    orfaos = [e for e in os.listdir(tmp) if e.startswith("ponte-http-")]
    for e in orfaos:
        shutil.rmtree(os.path.join(tmp, e), ignore_errors=True)
    need(not [e for e in os.listdir(tmp) if e.startswith("ponte-http-")], "F nao removeu temporario orfao")
    d1 = db_summary(db, "alpha")
    need(d1["entregues"] == 1 and d1["pendentes"] == 1 and d1["head_fact"] == "crash-2" and d1["head_attempts"] == 0,
         f"F apos queda: {d1}")
    ck.ok("F1 queda_entre_envio_e_marcacao entregues=1 pendentes=1 head=crash-2 head_attempts=0")

    active_hold["enabled"] = False
    stopf2 = os.path.join(base, "stop2")
    proc2 = start_outbox(root, db, stopf2,
                         ["--poll-ms", "10", "--backoff-base-ms", "100", "--backoff-max-ms", "400",
                          "--max-time", "5", "--connect-timeout", "2"], tmp_base=tmp)
    okw = wait_for(lambda: counts["crash-2"] >= 2, 5.0)
    time.sleep(0.2)
    res2 = stop_outbox(proc2, stopf2)
    need(okw and counts["crash-2"] == 2 and counts["crash-1"] == 1, f"F reenvio: {counts}")
    need(bodies["crash-2"][0] == bodies["crash-2"][1], "F corpo reenviado diferente")
    need(bodies["crash-2"][0].decode("utf-8") == payloads["crash-2"], "F corpo reenviado nao e o canonico")
    d2 = db_summary(db, "alpha")
    need(d2["entregues"] == 2 and d2["pendentes"] == 0, f"F apos retomada: {d2}")
    ck.ok("F2 retomada reenvio_crash2=1 perdidos=0 entregues=2 pendentes=0")

    # depois de marcado nao repete
    stopf3 = os.path.join(base, "stop3")
    proc3 = start_outbox(root, db, stopf3, ["--poll-ms", "10", "--max-time", "5", "--connect-timeout", "2"], tmp_base=tmp)
    time.sleep(0.35)
    res3 = stop_outbox(proc3, stopf3)
    need(counts["crash-1"] == 1 and counts["crash-2"] == 2, f"F repetiu apos marcado: {counts}")
    need(res3["stats"]["alpha"]["delivered"] == 0, f"F stats final: {res3['stats']}")
    ck.ok("F3 apos_marcado repetiu=0 crash-1=1 crash-2=2")
    srv.stop()


# ---------------------------------------------------------------------------
# Parte G: niveis, config+events+outbox e canal novo
# ---------------------------------------------------------------------------

def muse_to_type(cj):
    ev = cj.get("event")
    st = cj.get("state")
    if ev == "run":
        return {"completed": "run.completed", "failed": "run.failed", "cancelled": "run.cancelled", "alert": "bridge.alert"}.get(st)
    if ev == "request":
        if st in ("question", "approval"):
            return "request.opened"
        if st == "resolved":
            return "request.resolved"
    return None


def part_g(ck):
    work = WORK
    srv = Server(lambda rec, h: (200, {}, b"ok"))
    cfg = base_config([
        out_channel("alpha", f"http://127.0.0.1:{srv.port}/alpha", "bearer", "canonical", True, "all"),
        out_channel("beta", f"http://127.0.0.1:{srv.port}/beta", "bearer", "muse", True, "important"),
        out_channel("gamma", f"http://127.0.0.1:{srv.port}/gamma", "bearer", "max", True, "requests"),
        out_channel("delta", f"http://127.0.0.1:{srv.port}/delta", "bearer", "canonical", False, "all"),
    ])
    secs = {c: "tok_" + c + "-" + secrets.token_hex(6) for c in ("alpha", "beta", "gamma", "delta")}
    base, root, db, tmp = make_env(work, "g1", cfg, secs)
    sy = must_bin(["sync-config", bpath(root), bpath(db)])
    need("SYNC count=3" in sy.stdout and "ids=alpha,beta,gamma" in sy.stdout, f"G sync inicial: {sy.stdout}")
    sl = must_bin(["seed-levels", bpath(root), bpath(db)])
    need("LEVELS_SEEDED facts=6 rows=13" in sl.stdout, f"G seed-levels: {sl.stdout}")
    stopf = os.path.join(base, "stop")
    proc = start_outbox(root, db, stopf, ["--poll-ms", "10", "--max-time", "5", "--connect-timeout", "2"], tmp_base=tmp)
    okw = wait_for(lambda: srv.count("/alpha") >= 6 and srv.count("/beta") >= 4 and srv.count("/gamma") >= 3, 4.0)
    time.sleep(0.2)
    res = stop_outbox(proc, stopf)
    need(okw, f"G counts a={srv.count('/alpha')} b={srv.count('/beta')} g={srv.count('/gamma')} d={srv.count('/delta')}")
    need(srv.count("/delta") == 0, "G delta desligado recebeu")
    all_types = ["run.completed", "run.failed", "run.cancelled", "request.opened", "request.resolved", "bridge.alert"]
    exp_alpha = all_types
    exp_beta = ["run.failed", "request.opened", "request.resolved", "bridge.alert"]
    exp_gamma = ["request.opened", "request.resolved", "bridge.alert"]
    a_types = [json.loads(r["body"].decode("utf-8"))["type"] for r in srv.reqs("/alpha")]
    b_types = [muse_to_type(json.loads(r["body"].decode("utf-8"))) for r in srv.reqs("/beta")]
    g_types = [json.loads(r["body"].decode("utf-8"))["type"] for r in srv.reqs("/gamma")]
    need(a_types == exp_alpha, f"G alpha tipos: {a_types}")
    need(b_types == exp_beta, f"G beta tipos: {b_types}")
    need(g_types == exp_gamma, f"G gamma tipos: {g_types}")
    need(res["stats"]["alpha"]["delivered"] == 6 and res["stats"]["beta"]["delivered"] == 4
         and res["stats"]["gamma"]["delivered"] == 3, f"G stats: {res['stats']}")
    ck.ok("G1 niveis_end_to_end facts=6 linhas_outbox=13 all=6 important=4 requests=3 alerta_em_todos=3 delta=0")

    # G2: outbox so envia o que esta enfileirado
    for p in ("/alpha", "/beta", "/gamma", "/delta"):
        for r in srv.reqs(p):
            pass
    before = {p: srv.count(p) for p in ("/alpha", "/beta", "/gamma", "/delta")}
    seed_spec(db, "extra1|run.completed|T||so-alpha|alpha\n")
    stopf2 = os.path.join(base, "stop2")
    proc2 = start_outbox(root, db, stopf2, ["--poll-ms", "10", "--max-time", "5", "--connect-timeout", "2"], tmp_base=tmp)
    okw2 = wait_for(lambda: srv.count("/alpha") >= before["/alpha"] + 1, 3.0)
    time.sleep(0.15)
    res2 = stop_outbox(proc2, stopf2)
    need(okw2, "G2 alpha nao recebeu extra")
    need(srv.count("/beta") == before["/beta"] and srv.count("/gamma") == before["/gamma"] and srv.count("/delta") == before["/delta"],
         "G2 enviou para canal sem fila")
    need(res2["stats"]["alpha"]["delivered"] == 1 and res2["stats"]["beta"]["delivered"] == 0,
         f"G2 stats: {res2['stats']}")
    ck.ok("G2 so_enfileirado extra_alpha=1 extra_beta=0 extra_gamma=0 extra_delta=0")

    # G3: canal novo entra so com configuracao
    cfg["channels"][3]["enabled"] = True
    write_config(root, cfg)
    sy2 = must_bin(["sync-config", bpath(root), bpath(db)])
    need("SYNC count=4" in sy2.stdout and "ids=alpha,beta,gamma,delta" in sy2.stdout, f"G3 sync: {sy2.stdout}")
    before3 = {p: srv.count(p) for p in ("/alpha", "/beta", "/gamma", "/delta")}
    payloads = seed_spec(db, "extra2|run.completed|T||novo-canal|alpha,delta\n")
    stopf3 = os.path.join(base, "stop3")
    proc3 = start_outbox(root, db, stopf3, ["--poll-ms", "10", "--max-time", "5", "--connect-timeout", "2"], tmp_base=tmp)
    okw3 = wait_for(lambda: srv.count("/delta") >= before3["/delta"] + 1, 3.0)
    time.sleep(0.15)
    res3 = stop_outbox(proc3, stopf3)
    need(okw3, "G3 delta nao recebeu")
    need(srv.count("/alpha") == before3["/alpha"] + 1 and srv.count("/beta") == before3["/beta"]
         and srv.count("/gamma") == before3["/gamma"], "G3 contagens erradas")
    need(res3["stats"]["delta"]["delivered"] == 1 and res3["stats"]["alpha"]["delivered"] == 1,
         f"G3 stats: {res3['stats']}")
    need(srv.reqs("/delta")[-1]["body"].decode("utf-8") == payloads["extra2"], "G3 corpo delta")
    ck.ok("G3 canal_novo_so_config delta_entrou=1 delta_entregue=1 beta_extra=0 gamma_extra=0")
    srv.stop()

    # G4: nucleo nao cita nome de canal
    bad = []
    for rel in ("../../lib/outbox/outbox.blood", "../../lib/http_out/http_out.blood"):
        p = os.path.normpath(os.path.join(ROOT, rel))
        txt = read_text(p).lower()
        for name in ("alpha", "beta", "gamma", "delta", "muse_bot", "grok"):
            if name in txt:
                bad.append((os.path.basename(p), name))
    need(not bad, f"G4 nome proibido no nucleo: {bad}")
    ck.ok("G4 nucleo_sem_nome_de_canal arquivos=2 ocorrencias=0")


# ---------------------------------------------------------------------------
# finalizacao
# ---------------------------------------------------------------------------

def cleanup_all():
    for s in ALL_SERVERS:
        s.stop()
    for p in ALL_PROCS:
        try:
            if p.poll() is None:
                kill_proc(p)
        except Exception:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    a = ap.parse_args()
    global WORK
    WORK = os.path.abspath(a.work)
    os.makedirs(WORK, exist_ok=True)
    os.makedirs(os.path.join(WORK, "secrets"), exist_ok=True)

    class Ck:
        def ok(self, label):
            check_ok(label)

    ck = Ck()
    rc = 1
    try:
        part_a(ck)
        part_b(ck)
        part_c(ck)
        part_d(ck)
        part_e(ck)
        part_f(ck)
        part_g(ck)
        leftovers = []
        for raiz, dirs, files in os.walk(WORK):
            for nm in dirs + files:
                if nm.startswith("ponte-http-"):
                    leftovers.append(os.path.join(raiz, nm))
        need(not leftovers, f"temporarios http_out sobraram: {len(leftovers)}")
        check_ok("H1 temporarios_http_out=0")
        cleanup_all()
        # portas fechadas e processos encerrados
        abertas = []
        for port in sorted(set(ALL_PORTS)):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(0.2)
            try:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    abertas.append(port)
            finally:
                s.close()
        need(not abertas, f"portas ainda abertas: {abertas}")
        vivos = []
        for p in ALL_PROCS:
            try:
                if p.poll() is None:
                    vivos.append(p.pid)
            except Exception:
                pass
        need(not vivos, f"processos ainda vivos: {vivos}")
        check_ok("H2 limpeza portas_testadas=%d abertas=0 processos_criados=%d vivos=0" % (len(set(ALL_PORTS)), len(ALL_PROCS)))
        print("CHECKS total=%d ok=%d falhas=0" % (CHECKS["ok"], CHECKS["ok"]), flush=True)
        rc = 0
    except AssertionError as e:
        CHECKS["fail"] += 1
        print("CHECK FALHOU detalhe=" + san(str(e)), flush=True)
    except Exception as e:
        CHECKS["fail"] += 1
        print("CHECK FALHOU erro=" + san(type(e).__name__ + ": " + str(e)), flush=True)
    finally:
        cleanup_all()
    return rc


if __name__ == "__main__":
    sys.exit(main())
