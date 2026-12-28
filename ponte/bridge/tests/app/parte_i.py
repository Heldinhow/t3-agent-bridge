#!/usr/bin/env python3
"""Parte I: daemon `ponte run` de ponta a ponta (T3 isolado real + agentes falsos + webhooks locais)."""
import argparse
import base64
import hashlib
import hmac
import http.server
import importlib.util
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c
import parte_h as h

mc = h.mc
TESTES = h.TESTES
EVENTS_DIR = h.EVENTS_DIR
ARB_DIR = os.path.join(TESTES, "arbiter")
sys.path.insert(0, os.path.join(ARB_DIR, "testes"))
import t3raw  # noqa: E402

DIAS30_MS = 2_592_000_000
ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")


def now_ms():
    return int(time.time() * 1000)


def iso(delta_s=0.0):
    t = time.time() + delta_s
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".%03dZ" % int((t % 1) * 1000)


def wait_until(pred, timeout=10.0, step=0.05):
    fim = time.time() + timeout
    while time.time() < fim:
        try:
            v = pred()
            if v:
                return v
        except Exception:
            pass
        time.sleep(step)
    try:
        return pred()
    except Exception:
        return False


def ler(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


# ---------------------------------------------------------------- webhook local

class HookServer:
    def __init__(self, port, routes):
        self.port = port
        self.routes = routes  # path -> {auth, secret, status}
        self.records = []
        self.lock = threading.Lock()
        self.bad_sig = 0
        self.hold_left = {}
        self.hold_s = 2.5
        self.hold_hit = threading.Event()
        self.stop_flag = False
        srv = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                path = self.path.split("?", 1)[0]
                n = int(self.headers.get("Content-Length", "0") or 0)
                body = self.rfile.read(n) if n > 0 else b""
                route = srv.routes.get(path)
                ok_sig = False
                if route is not None:
                    if route["auth"] == "bearer":
                        ok_sig = self.headers.get("Authorization") == "Bearer " + route["secret"]
                    else:
                        key = base64.b64decode(route["secret"][len("whsec_"):])
                        wid = self.headers.get("webhook-id", "")
                        ts = self.headers.get("webhook-timestamp", "")
                        sig = self.headers.get("webhook-signature", "")
                        msg = ("%s.%s.%s" % (wid, ts, body.decode("utf-8"))).encode("utf-8")
                        exp = "v1," + base64.b64encode(hmac.new(key, msg, hashlib.sha256).digest()).decode()
                        ok_sig = bool(wid) and bool(ts) and sig == exp
                parsed = None
                try:
                    parsed = json.loads(body.decode("utf-8"))
                except Exception:
                    pass
                rec = {
                    "path": path, "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body, "text": body.decode("utf-8", "replace"), "json": parsed,
                    "valid": ok_sig, "time": time.time(),
                }
                hold = 0.0
                with srv.lock:
                    srv.records.append(rec)
                    if not ok_sig:
                        srv.bad_sig += 1
                    left = srv.hold_left.get(path, 0)
                    if left > 0:
                        srv.hold_left[path] = left - 1
                        hold = srv.hold_s
                        srv.hold_hit.set()
                if hold > 0:
                    time.sleep(hold)
                status = route["status"] if (route is not None and ok_sig) else 401
                try:
                    self.send_response(status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                except Exception:
                    pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), H)
        self.httpd.daemon_threads = True
        self.t = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.t.start()

    def snap(self):
        with self.lock:
            return list(self.records)

    def count(self, pred, since=0):
        return sum(1 for r in self.snap()[since:] if pred(r))

    def wait_for(self, pred, timeout=10.0, since=0):
        def check():
            for r in self.snap()[since:]:
                if pred(r):
                    return r
            return None
        return wait_until(check, timeout)

    def close(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass
        try:
            self.t.join(timeout=2)
        except Exception:
            pass


# ---------------------------------------------------------------- config/segredos/tokens

def criar_config_i(root, port, cli_path, canais, installation="alpha-i"):
    cfg = {
        "version": 2,
        "installation": {"name": installation, "locale": "pt-BR"},
        "t3": {"address": f"http://127.0.0.1:{port}"},
        "channels": canais,
        "paths": {"t3_cli": cli_path},
        "intervals": {"reconcile_s": 60},
        "limits": {"command_request_bytes": 524288, "command_output_bytes": 200000,
                   "webhook_body_bytes": 1048576, "request_timeout_s": 600},
    }
    p = os.path.join(root, "config.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)
    os.chmod(p, 0o600)
    return p


def canais_i(root, hookport, alpha_command_folder=True, beta_command_folder=True, gamma_inbox=False, gamma_url=None):
    mb_a = plain(root + "/mb-alpha")
    mb_b = plain(root + "/mb-beta")
    ch = [
        {"id": "alpha", "enabled": True, "level": "important", "authenticator": False,
         "output": {"adapter": "webhook", "url": f"http://127.0.0.1:{hookport}/webhook/alpha", "auth": "bearer", "format": "muse"},
         "input": {"adapter": "command_folder", "path": mb_a} if alpha_command_folder else None},
        {"id": "beta", "enabled": True, "level": "all", "authenticator": True,
         "output": {"adapter": "webhook", "url": f"http://127.0.0.1:{hookport}/webhook/beta", "auth": "standard-webhooks", "format": "canonical"},
         "input": {"adapter": "command_folder", "path": mb_b} if beta_command_folder else None},
        {"id": "gamma", "enabled": True, "level": "requests", "authenticator": True,
         "output": {"adapter": "webhook", "url": f"http://127.0.0.1:{hookport}/webhook/gamma", "auth": "bearer", "format": "max"}},
    ]
    if gamma_inbox:
        ch[2]["input"] = {"adapter": "http_inbox", "url": gamma_url or "https://127.0.0.1:1/inbox/gamma", "max_poll_s": 1}
    out = []
    for x in ch:
        if x.get("input") is None:
            x.pop("input", None)
        out.append(x)
    return out


def plain(p):
    return p.replace("\\", "/")


def preparar_root(root, base):
    c.preparar_pasta_privada(root, base)
    sec = os.path.join(root, "secrets")
    c.preparar_pasta_privada(sec, base)
    return sec


def escrever_segredo(base, root, rel, conteudo, work):
    src = os.path.join(work, "seg-" + hashlib.sha256((rel + conteudo).encode()).hexdigest()[:10] + ".txt")
    with open(src, "w", encoding="utf-8") as f:
        f.write(conteudo)
    r = c.rodar([base, "write-secret", root, rel, src], timeout=30)
    if r.returncode != 0 or "OK" not in (r.stdout or ""):
        raise RuntimeError("write-secret falhou: " + c.texto(r)[:200])


def inserir_token_db(db, nome, valor, issuer, escopo):
    os.umask(0o077)
    con = sqlite3.connect(db, timeout=10.0)
    try:
        con.execute(
            "INSERT OR REPLACE INTO tokens(nome, valor, escopo, emitido_em, expira_em, sessao_id, issuer, criado_em, atualizado_em) "
            "VALUES(?,?,?,?,?,?,?,?,?)", (nome, valor, escopo, 1, 10**15, "", issuer, 1, 1))
        con.commit()
    finally:
        con.close()
    for suf in ("", "-wal", "-shm"):
        p = db + suf
        if os.path.exists(p):
            os.chmod(p, 0o600)


def preparar_root_i(base, work, nome, port, hookport, cli_path, canais, tokens, work_seg, alpha_command_folder=True, beta_command_folder=True, gamma_inbox=False, gamma_url=None):
    w = os.path.join(work, "i", nome)
    os.makedirs(w, exist_ok=True)
    root = os.path.join(w, "raiz")
    home = os.path.join(w, "home")
    tmp = os.path.join(w, "tmp")
    for d in (home, tmp):
        os.makedirs(d, exist_ok=True)
    sec = preparar_root(root, base)
    for rel, val in tokens.get("secrets", {}).items():
        escrever_segredo(base, root, rel, val, work)
    criar_config_i(root, port, cli_path, canais(alpha_command_folder=alpha_command_folder, beta_command_folder=beta_command_folder,
                                                gamma_inbox=gamma_inbox, gamma_url=gamma_url) if callable(canais) else canais)
    r = c.rodar([base, "create", root], timeout=30)
    if r.returncode != 0 or "CREATE_OK" not in (r.stdout or ""):
        raise RuntimeError("create falhou: " + c.texto(r)[:300])
    db = os.path.join(root, "ponte.sqlite")
    issuer = f"http://127.0.0.1:{port}"
    for nome, valor, escopo in tokens.get("db", []):
        inserir_token_db(db, nome, valor, issuer, escopo)
    return {"w": w, "root": root, "home": home, "tmp": tmp, "db": db}


def base_args(sc, nome="alpha-i"):
    return ["--home", sc["home"], "--t3-home", sc["t3home"], "--tmp", sc["tmp"], "--name", nome]


def iniciar_proc(cmd, log_path, env=None):
    f = open(log_path, "w", encoding="utf-8")
    kw = dict(stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    if env is not None:
        kw["env"] = env
    if c.WIN:
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen(cmd, **kw)
    p._log = f
    p._log_path = log_path
    return p


def parar_gracioso(p, timeout=5.0):
    t0 = time.time()
    if p is None or p.poll() is not None:
        if p is not None:
            try:
                p._log.close()
            except Exception:
                pass
        return (p.returncode if p is not None else None), 0.0
    if c.WIN:
        p.send_signal(signal.CTRL_BREAK_EVENT)
    else:
        p.send_signal(signal.SIGTERM)
    try:
        p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait(timeout=3)
    dt = time.time() - t0
    try:
        p._log.close()
    except Exception:
        pass
    return p.returncode, dt


def matar_proc(p):
    if p is None:
        return
    if p.poll() is None:
        try:
            p.kill()
            p.wait(timeout=5)
        except Exception:
            pass
    try:
        p._log.close()
    except Exception:
        pass


def silenciar_saida(sc):
    sc["t3home"] = sc.get("t3home", "")


def iniciar_daemon(a, sc, log_path, extra=(), env=None, prod=False):
    exe = a.prod if prod else a.base
    cmd = [exe, "run", sc["root"]] + base_args(sc) + list(extra)
    return iniciar_proc(cmd, log_path, env=env)


def escrever_pedido_mb(root, mb, req_id, argv, timeout=120):
    inbox = os.path.join(mb, "inbox")
    out = os.path.join(mb, "outbox", req_id + ".json")
    path = os.path.join(inbox, req_id + ".json")
    tmp = os.path.join(inbox, ".tmp-" + req_id)
    os.makedirs(inbox, exist_ok=True)
    data = {"id": req_id, "argv": argv, "timeout": timeout}
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return out


def pedido_mb(root, mb, req_id, argv, timeout=30.0):
    out = escrever_pedido_mb(root, mb, req_id, argv)
    ok = wait_until(lambda: os.path.exists(out), timeout)
    if not ok:
        return None
    for _ in range(20):
        try:
            with open(out, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            time.sleep(0.05)
    return None


def mall_alpha(sc):
    return os.path.join(sc["root"], "mb-alpha")


def mall_beta(sc):
    return os.path.join(sc["root"], "mb-beta")


def mcp_read(port, tok, tid):
    st, j = mc.mcp_call(f"http://127.0.0.1:{port}", tok, "tools/call",
                        {"name": "t3_thread_read", "arguments": {"threadId": tid}}, name="t3_thread_read")
    if st != 200 or not isinstance(j, dict):
        return None
    res = j.get("result", {})
    if res.get("isError"):
        return None
    sc = res.get("structuredContent") or {}
    return sc.get("thread")


def esperar_thread(port, tok, tid, alvos, timeout=25.0):
    def chk():
        t = mcp_read(port, tok, tid) or {}
        return t.get("status") if t.get("status") in alvos else None
    return wait_until(chk, timeout, 0.2) or ""


def launch_msg(port, tok, project, title, instance, model, message, timeout=25.0):
    ultimo = []
    def go():
        st, j = mc.mcp_call(f"http://127.0.0.1:{port}", tok, "tools/call", {
            "name": "t3_thread_launch",
            "arguments": {
                "projectId": project, "title": title, "message": message,
                "modelSelection": {"instanceId": instance, "model": model},
                "runtimeMode": "approval-required",
            },
        }, name="t3_thread_launch")
        if st == 200 and isinstance(j, dict):
            res = j.get("result", {})
            sc = res.get("structuredContent") or {}
            if not res.get("isError") and sc.get("threadId"):
                return sc["threadId"]
        ultimo[:] = [st, str(j)[:200]]
        return None
    tid = wait_until(go, timeout, 0.4)
    if not tid:
        raise RuntimeError("launch falhou: " + title + " " + str(ultimo))
    return tid


def agent_lines(alog):
    out = []
    for ln in ler(alog).splitlines():
        try:
            out.append(json.loads(ln))
        except Exception:
            pass
    return out


def tool_de(rid):
    m = re.search(r"cmd-[0-9a-f]+", rid or "")
    return m.group(0) if m else None


def projecao(port, tok, tid):
    cli = t3raw.T3Client(port, tok)
    try:
        ok, val = cli.projection(tid)
        return val if ok and isinstance(val, dict) else {}
    finally:
        cli.close()


def reqs_da_thread(port, tok, tid):
    return projecao(port, tok, tid).get("runtimeRequests") or []


def esperar_req(tid, port, tok, minimo=1, timeout=20.0):
    def chk():
        rs = reqs_da_thread(port, tok, tid)
        return rs if len(rs) >= minimo else None
    return wait_until(chk, timeout, 0.2) or []


def dispatcher_externo(port, op_tok, thread_id, rid, decision, cid):
    cli = t3raw.T3Client(port, op_tok)
    try:
        return cli.dispatch({"type": "runtime-request.respond", "commandId": cid,
                             "threadId": thread_id, "requestId": rid, "decision": decision})
    finally:
        cli.close()


def criar_fake_cli(work, nome, base, marker_dir):
    """CLI falsa nativa (Windows) ou .sh (POSIX) que grava argv/stdin e le modo de um JSON."""
    w = os.path.join(work, "fakecli-" + nome)
    os.makedirs(w, exist_ok=True)
    os.makedirs(marker_dir, exist_ok=True)
    script = os.path.join(w, "cli.py")
    mode = os.path.join(w, "modo.json")
    if not os.path.exists(mode):
        with open(mode, "w", encoding="utf-8") as f:
            json.dump({"exit": 0, "stdout": "{\"ok\":true}", "stderr": ""}, f)
    with open(script, "w", encoding="utf-8", newline="\n") as f:
        f.write(
            "import json,os,sys,time\n"
            "marker=%r\n" % plain(marker_dir) + "\n"
            "mode=%r\n" % plain(mode) + "\n"
            "stdin=''\n"
            "try:\n"
            "  stdin=sys.stdin.buffer.read().decode('utf-8','replace')\n"
            "except Exception:\n"
            "  pass\n"
            "rec={'argv':sys.argv[1:],'stdin':stdin,'pid':os.getpid()}\n"
            "p=os.path.join(marker,'chamada-%d-%d.json'%(os.getpid(),int(time.time()*1000)))\n"
            "open(p,'w',encoding='utf-8').write(json.dumps(rec,ensure_ascii=False))\n"
            "try:\n"
            "  m=json.load(open(mode,encoding='utf-8'))\n"
            "except Exception:\n"
            "  m={'exit':0,'stdout':'','stderr':''}\n"
            "sys.stdout.write(m.get('stdout',''))\n"
            "sys.stderr.write(m.get('stderr',''))\n"
            "sys.exit(int(m.get('exit',0)))\n"
        )
    if c.WIN:
        wrapper = os.path.join(w, "cli_fake.exe")
        shutil.copyfile(mc.CLI_RUNNER, wrapper)
        cfg = os.path.join(w, "cli_fake.cfg")
        with open(cfg, "w", encoding="utf-8", newline="\n") as f:
            f.write("prog=%s\n" % plain(sys.executable))
            f.write("arg=%s\n" % plain(script))
        return wrapper, w, marker_dir, mode
    wrapper = os.path.join(w, "cli_fake.sh")
    with open(wrapper, "w", encoding="utf-8", newline="\n") as f:
        f.write("#!/bin/sh\nexec %s %s \"$@\"\n" % (sys.executable, script))
    os.chmod(wrapper, 0o755)
    return wrapper, w, marker_dir, mode


# ---------------------------------------------------------------- cenario principal
def cenario_principal(a, cont, port, hook, work, t3base, project, op_tok, mcp_tok, alog, t3iso):
    sc = preparar_root_i(a.base, work, "main", port, hook.port, CLI_REAL,
                         lambda **kw: canais_i(plain(os.path.join(work, "i", "main", "raiz")), hook.port, **kw),
                         {"secrets": {}, "db": []}, work)
    # reescreve config com segredos e canais usando caminhos finais (root ja existe)
    sc["t3home"] = t3base
    root = sc["root"]
    sec = preparar_root(root, a.base)
    escrever_segredo(a.base, root, "secrets/alpha.output", TOK_ALPHA, work)
    escrever_segredo(a.base, root, "secrets/beta.output", WHSEC_BETA, work)
    escrever_segredo(a.base, root, "secrets/gamma.output", TOK_GAMMA, work)
    escrever_segredo(a.base, root, "secrets/gamma.input", TOK_GAMMA_IN, work)
    criar_config_i(root, port, CLI_REAL,
                   canais_i(root, hook.port, gamma_inbox=True, gamma_url=f"https://127.0.0.1:{a.inbox_port}/inbox/gamma"))
    db = sc["db"]
    inserir_token_db(db, "mcp-read", mcp_tok, f"http://127.0.0.1:{port}", "orchestration:read")
    inserir_token_db(db, "t3-operate", op_tok, f"http://127.0.0.1:{port}", "orchestration:read orchestration:operate")

    # contador de conexoes ao inbox HTTP local
    inbox_l = h.ContadorConexoes(a.inbox_port)

    log = os.path.join(sc["w"], "daemon.log")
    extra = ["--report-ms", "250", "--reconcile-ms", "400", "--retry-ms", "200", "--alert-ms", "500",
             "--tick-ms", "20", "--recover-ms", "500"]
    p = None
    try:
        p = iniciar_daemon(a, sc, log, extra)
        ok = wait_until(lambda: "RUN_OK channels=3 command_folder=2 inbox=1" in ler(log), 15.0)
        cont.check("I1: daemon sobe com RUN_OK channels=3 command_folder=2 inbox=1", ok, ler(log)[-300:])
        # segunda instancia recusada pela trava
        r2 = c.rodar([a.base, "run", root] + base_args(sc), timeout=15)
        cont.check("I1: segundo processo recusado pela trava", r2.returncode != 0 and "already_locked" in c.texto(r2) and "RUN_OK" not in c.texto(r2), c.texto(r2)[-200:])
        # sem pedido aberto entregue, inbox HTTP de gamma nao consulta
        time.sleep(0.8)
        cont.check("I1: inbox HTTP nao consulta sem pedido aberto", inbox_l.n == 0, f"conexoes={inbox_l.n}")

        # ---- 1) execucao concluida + pedido de aprovacao + formatos/levels
        tid_done = launch_msg(port, mcp_tok, project, "Concluida I", "mockAcpDone", "mock-model", "pedido concluido")
        st_done = esperar_thread(port, mcp_tok, tid_done, {"completed", "failed", "cancelled", "interrupted"})
        cont.check("I1: execucao concluida no T3 real", st_done == "completed", st_done)
        rec_comp = hook.wait_for(lambda r: r["path"] == "/webhook/beta" and r["valid"] and isinstance(r["json"], dict)
                                 and r["json"].get("type") == "run.completed", 12.0)
        cont.check("I1: beta (all, standard-webhooks/canonical) recebe run.completed assinado", rec_comp is not None,
                   hook.snap()[-2:] if hook.snap() else "")
        time.sleep(0.9)
        comp_alpha = hook.count(lambda r: r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("state") == "completed")
        comp_gamma = hook.count(lambda r: r["path"] == "/webhook/gamma" and isinstance(r["json"], dict) and r["json"].get("type") == "run.completed")
        cont.check("I1: niveis respeitados (completed so em beta=all, nao em alpha/muse important nem gamma/requests)",
                   comp_alpha == 0 and comp_gamma == 0, f"alpha={comp_alpha} gamma={comp_gamma}")
        if rec_comp:
            j = rec_comp["json"]
            cont.check("I1: canonical tem id=sha256(fact_id), occurred_at, thread.title, sem ids internos",
                       j.get("v") == 2 and j.get("id") and len(j.get("id", "")) == 64 and j.get("occurred_at", "").endswith("Z")
                       and isinstance(j.get("thread"), dict) and "title" in j["thread"] and not any(x in rec_comp["text"] for x in (tid_done, "run_done")),
                       rec_comp["text"][:200])

        tid_app = launch_msg(port, mcp_tok, project, "Aprovar I", "fakeacp", "fake-model", "pedido de aprovacao I")
        esperar_req(tid_app, port, op_tok)
        pend_out = pedido_mb(root, mall_alpha(sc), "pend-1", ["python3", "hellt3a.py", "pending"], 30)
        pend = json.loads(pend_out["stdout"]) if pend_out and pend_out.get("exit_code") == 0 else []
        item = next((x for x in pend if x.get("thread_id") == tid_app), None)
        cont.check("I1: pending pelo command_folder lista o pedido em forma antiga",
                   item is not None and item.get("kind") == "approval" and item.get("provider_kind") == "command"
                   and item.get("answerable") is True and "created_at" in item and item.get("request_id")
                   and isinstance(item.get("choices"), list) and any(ch.get("answer") == "approve" for ch in item["choices"])
                   and "summary" in item, str(item)[:300])
        rid1 = item["request_id"] if item else ""
        cont.check("I1: inbox HTTP de gamma consulta com pedido aberto entregue", wait_until(lambda: inbox_l.n >= 1, 8.0), f"conexoes={inbox_l.n}")
        t_open_alpha = hook.count(lambda r: r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("event") == "request")
        t_res_alpha = hook.count(lambda r: r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("state") == "resolved")
        t_res_beta = hook.count(lambda r: r["path"] == "/webhook/beta" and isinstance(r["json"], dict) and r["json"].get("type") == "request.resolved")
        t_res_gamma = hook.count(lambda r: r["path"] == "/webhook/gamma" and isinstance(r["json"], dict) and r["json"].get("type") == "request.resolved")

        ans1 = pedido_mb(root, mall_alpha(sc), "ans-1", ["python3", "hellt3a.py", "answer", rid1, "approve", "--user-approved"], 40)
        s1 = json.loads(ans1["stdout"]) if ans1 and ans1.get("stdout") else {}
        cont.check("I1: approve pelo command_folder responde answered:true/decision accept em stdout",
                   ans1 is not None and ans1.get("exit_code") == 0 and ans1.get("ok") is True
                   and s1.get("answered") is True and s1.get("decision") == "accept" and s1.get("kind") == "approval"
                   and s1.get("request_id") == rid1 and s1.get("user_approved") is True and s1.get("thread_id") == tid_app and "outcome" in s1,
                   str(ans1)[:300])
        # projecao resolved/accept e agente allow-once
        def proj_ok():
            rs = reqs_da_thread(port, op_tok, tid_app)
            return any(r.get("id") == rid1 and r.get("status") == "resolved" and r.get("decision") == "accept" for r in rs) or None
        cont.check("I1: projecao real resolved/accept", bool(wait_until(proj_ok, 15, 0.2)), str(reqs_da_thread(port, op_tok, tid_app))[:200])
        tool1 = tool_de(rid1)
        ag1 = [x for x in agent_lines(alog) if x.get("tool_call_id") == tool1 and x.get("event") == "permission_response"]
        ex1 = [x for x in agent_lines(alog) if x.get("tool_call_id") == tool1 and x.get("event") == "tool_executed"]
        cont.check("I1: agente recebeu allow-once e executou 1 vez",
                   len(ag1) == 1 and ag1[0].get("option_id") == "allow-once" and len(ex1) == 1,
                   f"ag={ag1} ex={ex1}")
        # avisos: muse legado em alpha, canonical em beta, max em gamma; resolved uma vez
        def aportes_ok():
            return (hook.count(lambda r: r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("event") == "request" and r["json"].get("state") == "resolved") == t_res_alpha + 1
                    and hook.count(lambda r: r["path"] == "/webhook/beta" and isinstance(r["json"], dict) and r["json"].get("type") == "request.resolved") == t_res_beta + 1
                    and hook.count(lambda r: r["path"] == "/webhook/gamma" and isinstance(r["json"], dict) and r["json"].get("type") == "request.resolved") == t_res_gamma + 1) or None
        cont.check("I1: request.resolved chega uma vez a alpha, beta e gamma", bool(wait_until(aportes_ok, 12, 0.1)), "")
        time.sleep(0.6)
        cont.check("I1: request.resolved nao duplica depois de estabilizar",
                   hook.count(lambda r: r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("state") == "resolved") == t_res_alpha + 1
                   and hook.count(lambda r: r["path"] == "/webhook/beta" and isinstance(r["json"], dict) and r["json"].get("type") == "request.resolved") == t_res_beta + 1
                   and hook.count(lambda r: r["path"] == "/webhook/gamma" and isinstance(r["json"], dict) and r["json"].get("type") == "request.resolved") == t_res_gamma + 1, "")
        muse_open = next((r for r in hook.snap() if r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("event") == "request" and r["json"].get("state") == "approval"), None)
        cont.check("I1: muse legado tem {type:event,text,event:request,state:approval,title} sem ids internos",
                   muse_open is not None and set(muse_open["json"].keys()) == {"type", "text", "event", "state", "title"}
                   and muse_open["json"].get("event") == "request" and muse_open["json"].get("state") == "approval"
                   and "title" in muse_open["json"] and rid1 not in muse_open["text"] and tid_app not in muse_open["text"],
                   str(muse_open and muse_open["json"])[:250])
        gamma_open = next((r for r in hook.snap() if r["path"] == "/webhook/gamma" and isinstance(r["json"], dict) and r["json"].get("type") == "request.opened"), None)
        cont.check("I1: max/gamma leva type/text/content/tags/timestamp no pedido",
                   gamma_open is not None and set(gamma_open["json"].keys()) == {"type", "title", "content", "numbers", "tags", "media_url", "timestamp"}
                   and any(t.startswith("ref:") for t in gamma_open["json"].get("tags", []))
                   and any(t.startswith("code:") for t in gamma_open["json"].get("tags", [])), str(gamma_open and gamma_open["json"])[:250])

        # ---- 2) repetir mesma resposta / outro canal
        ans2 = pedido_mb(root, mall_alpha(sc), "ans-2", ["python3", "hellt3a.py", "answer", rid1, "approve", "--user-approved"], 30)
        e2 = json.loads(ans2["stderr"]) if ans2 and ans2.get("stderr") else {}
        cont.check("I1: repetir resposta devolve already_decided sem executar de novo (exit 6)",
                   ans2 is not None and ans2.get("exit_code") == 6 and ans2.get("ok") is False
                   and e2.get("error") == "REQUEST_NOT_PENDING" and e2.get("outcome") == "already_decided",
                   str(ans2)[:300])
        ans3 = pedido_mb(root, mall_beta(sc), "ans-3", ["python3", "hellt3a.py", "answer", rid1, "deny", "--user-approved"], 30)
        e3 = json.loads(ans3["stderr"]) if ans3 and ans3.get("stderr") else {}
        cont.check("I1: outro canal (beta) tambem recebe already_decided sem decidir",
                   ans3 is not None and ans3.get("exit_code") == 6 and e3.get("outcome") == "already_decided", str(ans3)[:250])
        time.sleep(0.6)
        ag1b = [x for x in agent_lines(alog) if x.get("tool_call_id") == tool1 and x.get("event") == "permission_response"]
        ex1b = [x for x in agent_lines(alog) if x.get("tool_call_id") == tool1 and x.get("event") == "tool_executed"]
        cont.check("I1: agente continua com 1 decisao e 1 execucao apos duplicatas",
                   len(ag1b) == 1 and len(ex1b) == 1, f"ag={len(ag1b)} ex={len(ex1b)}")
        cont.check("I1: resolved nao repetiu apos duplicatas",
                   hook.count(lambda r: r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("state") == "resolved") == t_res_alpha + 1)

        # ---- 3) negar em outro pedido
        tid_deny = launch_msg(port, mcp_tok, project, "Negar I", "fakeacp", "fake-model", "pedido para negar")
        rs_deny = esperar_req(tid_deny, port, op_tok)
        rid2 = next((r.get("id") for r in rs_deny if r.get("status") == "pending"), "")
        # espera pending via command_folder tambem (prova handler pending)
        pend2 = pedido_mb(root, mall_alpha(sc), "pend-2", ["python3", "hellt3a.py", "pending"], 30)
        pend2j = json.loads(pend2["stdout"]) if pend2 and pend2.get("exit_code") == 0 else []
        cont.check("I1: segundo pending aparece na lista", any(x.get("request_id") == rid2 for x in pend2j), str(pend2j)[:200])
        tool2 = tool_de(rid2)
        ans4 = pedido_mb(root, mall_alpha(sc), "ans-4", ["python3", "hellt3a.py", "answer", rid2, "deny", "--user-approved"], 40)
        s4 = json.loads(ans4["stdout"]) if ans4 and ans4.get("stdout") else {}
        cont.check("I1: deny pelo command_folder confirma decline", ans4 and ans4.get("exit_code") == 0 and s4.get("decision") == "decline",
                   str(ans4)[:200])
        cont.check("I1: projecao real resolved/decline", bool(wait_until(lambda: any(r.get("id") == rid2 and r.get("status") == "resolved" and r.get("decision") == "decline" for r in reqs_da_thread(port, op_tok, tid_deny)), 12, 0.2)), "")
        ag2 = [x for x in agent_lines(alog) if x.get("tool_call_id") == tool2 and x.get("event") == "permission_response"]
        ex2 = [x for x in agent_lines(alog) if x.get("tool_call_id") == tool2 and x.get("event") == "tool_executed"]
        cont.check("I1: negar gera reject-once e 0 execucoes no agente",
                   len(ag2) == 1 and ag2[0].get("option_id") == "reject-once" and len(ex2) == 0, f"ag={ag2} ex={ex2}")

        # ---- 4) pergunta user_input por texto
        tid_q = launch_msg(port, mcp_tok, project, "Pergunta I", "fakeacp", "fake-model", "ELICIT_SINGLE pergunta I")
        rs_q = esperar_req(tid_q, port, op_tok)
        ridq = next((r.get("id") for r in rs_q if r.get("status") == "pending"), "")
        pendq = pedido_mb(root, mall_alpha(sc), "pend-3", ["python3", "hellt3a.py", "pending"], 30)
        pendqj = json.loads(pendq["stdout"]) if pendq and pendq.get("exit_code") == 0 else []
        itemq = next((x for x in pendqj if x.get("request_id") == ridq), None)
        cont.check("I1: pending de pergunta mostra kind user-input, summary/questions/choices",
                   itemq is not None and itemq.get("kind") == "user-input" and itemq.get("provider_kind") == "user_input"
                   and itemq.get("summary") and isinstance(itemq.get("questions"), list) and len(itemq["questions"]) == 1
                   and itemq["questions"][0].get("question"), str(itemq)[:300])
        ansq = pedido_mb(root, mall_alpha(sc), "ans-q", ["python3", "hellt3a.py", "answer", ridq, "azul"], 40)
        sq = json.loads(ansq["stdout"]) if ansq and ansq.get("stdout") else {}
        cont.check("I1: resposta de pergunta por texto confirma", ansq and ansq.get("exit_code") == 0 and sq.get("kind") == "user-input" and sq.get("answered") is True, str(ansq)[:250])
        def resp_q_ok():
            for r in reqs_da_thread(port, op_tok, tid_q):
                if r.get("id") != ridq or r.get("status") != "resolved":
                    continue
                ans = r.get("answers")
                if isinstance(ans, dict):
                    v = ans.get("cor")
                    if v == "azul" or v == ["azul"]:
                        return True
                if isinstance(ans, list):
                    for a in ans:
                        if isinstance(a, dict) and a.get("question_id") == "cor" and (a.get("values") or []):
                            return True
            return False
        okq = wait_until(resp_q_ok, 12, 0.2)
        cont.check("I1: projecao real da pergunta resolved com resposta", bool(okq), str(reqs_da_thread(port, op_tok, tid_q))[:250])
        el = [x for x in agent_lines(alog) if x.get("event") == "elicitation_response"]
        cont.check("I1: agente recebeu a resposta azul da pergunta", any(x.get("content") == {"cor": "azul"} for x in el), str(el[-1:])[:200])

        # ---- 5) decisao externa (outro cliente T3)
        tid_ext = launch_msg(port, mcp_tok, project, "Externo I", "fakeacp", "fake-model", "pedido externo I")
        rs_ext = esperar_req(tid_ext, port, op_tok)
        ridext = next((r.get("id") for r in rs_ext if r.get("status") == "pending"), "")
        cid_ext = "cli-externo-i-1"
        oke, _ = dispatcher_externo(port, op_tok, tid_ext, ridext, "decline", cid_ext)
        cont.check("I1: outro cliente T3 decidiu decline", bool(oke), str(oke))
        cont.check("I1: projecao externa resolved/decline", bool(wait_until(lambda: any(r.get("id") == ridext and r.get("status") == "resolved" and r.get("decision") == "decline" for r in reqs_da_thread(port, op_tok, tid_ext)), 10, 0.2)), "")
        ansext = pedido_mb(root, mall_alpha(sc), "ans-ext", ["python3", "hellt3a.py", "answer", ridext, "approve", "--user-approved"], 40)
        eext = json.loads(ansext["stderr"]) if ansext and ansext.get("stderr") else {}
        cont.check("I1: answer apos decisao externa devolve already_decided/external",
                   ansext is not None and ansext.get("exit_code") == 6 and eext.get("outcome") == "already_decided"
                   and eext.get("winner_channel") == "external" and eext.get("winner_decision") in ("decline", "resolved"), str(ansext)[:300])
        toolext = tool_de(ridext)
        agext = [x for x in agent_lines(alog) if x.get("tool_call_id") == toolext and x.get("event") == "permission_response"]
        exext = [x for x in agent_lines(alog) if x.get("tool_call_id") == toolext and x.get("event") == "tool_executed"]
        cont.check("I1: externo gera 1 decline e 0 execucao", len(agext) == 1 and agext[0].get("decision") == "decline" and len(exext) == 0, f"ag={agext} ex={exext}")
        # aviso unico por canal para o pedido externo (evento input_resolved/arbiter)
        wait_until(lambda: hook.count(lambda r: r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("state") == "resolved") >= t_res_alpha + 4, 12, 0.1)
        time.sleep(0.8)
        cont.check("I1: 4 pedidos resolvidos geraram exatamente 4 avisos resolved por canal",
                   hook.count(lambda r: r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("state") == "resolved") == t_res_alpha + 4
                   and hook.count(lambda r: r["path"] == "/webhook/beta" and isinstance(r["json"], dict) and r["json"].get("type") == "request.resolved") == t_res_beta + 4
                   and hook.count(lambda r: r["path"] == "/webhook/gamma" and isinstance(r["json"], dict) and r["json"].get("type") == "request.resolved") == t_res_gamma + 4,
                   f"alpha={hook.count(lambda r: r['path']=='/webhook/alpha' and isinstance(r['json'],dict) and r['json'].get('state')=='resolved')} beta={hook.count(lambda r: r['path']=='/webhook/beta' and isinstance(r['json'],dict) and r['json'].get('type')=='request.resolved')} gamma={hook.count(lambda r: r['path']=='/webhook/gamma' and isinstance(r['json'],dict) and r['json'].get('type')=='request.resolved')}")

        # ---- 6) status/health/schema pelo command_folder (MCP)
        st = pedido_mb(root, mall_alpha(sc), "cmd-status", ["python3", "hellt3r.py", "status"], 40)
        stj = json.loads(st["stdout"]) if st and st.get("exit_code") == 0 and st.get("stdout") else {}
        cont.check("I1: status pelo command_folder usa MCP e lista threads",
                   st is not None and st.get("exit_code") == 0 and stj.get("source") == "mcp"
                   and any(t.get("thread_id") == tid_app for t in stj.get("threads", [])), str(st)[:250])
        he = pedido_mb(root, mall_alpha(sc), "cmd-health", ["python3", "hellt3r.py", "health"], 40)
        hej = json.loads(he["stdout"]) if he and he.get("exit_code") == 0 and he.get("stdout") else {}
        cont.check("I1: health pelo command_folder responde ok pelo MCP", he and he.get("exit_code") == 0 and hej.get("ok") is True and hej.get("source") == "mcp", str(he)[:200])
        sch = pedido_mb(root, mall_alpha(sc), "cmd-schema", ["python3", "hellt3r.py", "schema"], 40)
        schj = json.loads(sch["stdout"]) if sch and sch.get("stdout") else {}
        cont.check("I1: schema e recusado com motivo e exit 2", sch is not None and sch.get("exit_code") == 2 and sch.get("ok") is False
                   and schj.get("error") == "schema_removed" and "removido" in schj.get("message", ""), str(sch)[:200])

        # ---- 7) bridge-ping pelo command_folder
        ping = pedido_mb(root, mall_alpha(sc), "cmd-ping", ["bridge-ping"], 20)
        pingj = json.loads(ping["stdout"]) if ping and ping.get("stdout") else {}
        cont.check("I1: bridge-ping responde pong sem versao de python",
                   ping and ping.get("exit_code") == 0 and pingj.get("pong") is True and "python" not in (ping.get("stdout") or ""), str(ping)[:200])
        # renew pelo command_folder troca o token operar e o uso seguinte o rele do banco sem reiniciar
        ren = pedido_mb(root, mall_alpha(sc), "cmd-renew", ["python3", "hellt3a.py", "renew"], 45)
        renj = json.loads(ren["stdout"]) if ren and ren.get("stdout") else {}
        cont.check("I1: renew pelo command_folder troca o token operar sem imprimir segredo",
                   ren is not None and ren.get("exit_code") == 0 and renj.get("renewed") is True
                   and renj.get("kind") == "operate" and op_tok not in (ren.get("stdout") or ""), str(ren)[:250])
        pend_rel = pedido_mb(root, mall_alpha(sc), "cmd-pending-pos-renew", ["python3", "hellt3a.py", "pending"], 30)
        relok = pend_rel is not None and pend_rel.get("exit_code") == 0
        try:
            if relok:
                json.loads(pend_rel["stdout"] or "[]")
        except Exception:
            relok = False
        cont.check("I1: pending seguinte usa o token novo lido do banco sem reiniciar", relok, str(pend_rel)[:200])

        # log do daemon: linhas e sem segredos/ids/titulos
        # (a conferencia final do log fica no fim do cenario)
        # ---- parada graciosa < 2 s
        rc, dt = parar_gracioso(p)
        p = None
        txt = ler(log)
        obs_lines = re.findall(r"^RUN facts=(\d+) queued=(\d+) streams=([0-3]) uptime_s=(\d+)$", txt, re.M)
        cont.check("I1: parada graciosa por CTRL_BREAK/SIGTERM rc=0 SHUTDOWN_OK em < 2 s",
                   rc == 0 and "SHUTDOWN_OK" in txt and dt < 2.0, f"rc={rc} dt={dt:.3f} {txt[-200:]}")
        cont.check("I1: log tem RUN_OK e linhas RUN periodicas",
                   "RUN_OK channels=3 command_folder=2 inbox=1" in txt and len(obs_lines) >= 2
                   and all(int(x[2]) <= 3 for x in obs_lines), txt[:300])
        proib = [TOK_ALPHA, TOK_GAMMA, WHSEC_BETA, op_tok, mcp_tok, "Concluida I", "Aprovar I", "Negar I", "Pergunta I", "Externo I",
                 tid_app, tid_done, rid1, rid2, ridq, ridext]
        cont.check("I1: log do daemon sem titulos, ids ou segredos",
                   all(not x or x not in txt for x in proib), "achou=" + str([x[:8] for x in proib if x and x in txt]))
        cont.check("I1: alerta de TOTP sem cadastro sai no log (2 canais com autenticador)",
                   "RUN status=alert kind=totp_not_enrolled count=2" in txt, txt[:300])
        # banco: pedidos confirmados, outbox entregue, fatos unicos
        os.umask(0o077)
        con = sqlite3.connect(db, timeout=10.0)
        try:
            reqs = {r[0]: r for r in con.execute("SELECT id, estado, decisao_final, origem_final FROM requests").fetchall()}
            pend = con.execute("SELECT count(*) FROM outbox WHERE estado='pendente'").fetchone()[0]
            fatos = [r[0] for r in con.execute("SELECT id FROM facts WHERE tipo='request.resolved'").fetchall()]
        finally:
            con.close()
        cont.check("I1: banco tem os 4 pedidos fechados e outbox sem pendencias",
                   len(reqs) >= 4 and all(v[1] != "aberto" and v[1] != "reivindicado" for v in reqs.values()) and pend == 0,
                   f"reqs={reqs} pend={pend}")
        cont.check("I1: um fato request.resolved por pedido (sem duplicar)",
                   all(sum(1 for f in fatos if rid in f) == 1 for rid in (rid1, rid2, ridq, ridext)), str(fatos)[:300])
        cont.check("I1: banco guarda o token operar renovado", c.tokens_db(db).get("t3-operate", ("",))[0] != op_tok, "")
        print(f"i1_parada_ms={dt*1000:.0f} i1_fatos_resolved={len(fatos)} i1_inbox_conexoes={inbox_l.n} i1_webhooks={len(hook.snap())}", flush=True)
    finally:
        matar_proc(p)
        inbox_l.fechar()


# ---------------------------------------------------------------- cenario alerta critico
def cenario_alerta(a, cont, hook, work):
    port = 49219
    sc = preparar_root_i(a.base, work, "alerta", port, hook.port, CLI_REAL,
                         canais_i("/tmp/nao-mexe", hook.port, alpha_command_folder=False, beta_command_folder=False, gamma_inbox=False),
                         {"secrets": {}, "db": []}, work)
    sc["t3home"] = os.path.join(work, "i", "alerta", "t3home")
    os.makedirs(sc["t3home"], exist_ok=True)
    root = sc["root"]
    escrever_segredo(a.base, root, "secrets/alpha.output", TOK_ALPHA, work)
    escrever_segredo(a.base, root, "secrets/beta.output", WHSEC_BETA, work)
    escrever_segredo(a.base, root, "secrets/gamma.output", TOK_GAMMA, work)
    # T3 inacessivel (porta fechada) para gerar bridge.alert:unreachable
    criar_config_i(root, 49239, CLI_REAL,
                   canais_i(root, hook.port, alpha_command_folder=False, beta_command_folder=False, gamma_inbox=False))
    inserir_token_db(sc["db"], "mcp-read", "tok-alerta-mcp", "http://127.0.0.1:49239", "orchestration:read")
    log = os.path.join(sc["w"], "daemon.log")
    ini = len(hook.snap())
    p = None
    try:
        p = iniciar_daemon(a, sc, log, ["--report-ms", "250", "--reconcile-ms", "500", "--retry-ms", "200",
                                        "--alert-ms", "250", "--tick-ms", "20", "--recover-ms", "500"])
        ok0 = wait_until(lambda: "RUN_OK channels=3 command_folder=0 inbox=0" in ler(log), 15)
        def alert_ok():
            rs = hook.snap()[ini:]
            a1 = any(r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("event") == "run" and r["json"].get("state") == "alert" for r in rs)
            b1 = any(r["path"] == "/webhook/beta" and isinstance(r["json"], dict) and r["json"].get("type") == "bridge.alert" for r in rs)
            g1 = any(r["path"] == "/webhook/gamma" and isinstance(r["json"], dict) and r["json"].get("type") == "bridge.alert" for r in rs)
            return a1 and b1 and g1
        ok1 = wait_until(alert_ok, 15)
        rc, dt = parar_gracioso(p)
        p = None
        txt = ler(log)
        cont.check("I2: alerta critico (T3 inacessivel) sobe e para limpo < 2 s",
                   ok0 and ok1 and rc == 0 and "SHUTDOWN_OK" in txt and dt < 2.0, f"ok0={ok0} ok1={ok1} rc={rc} dt={dt:.3f} {txt[-200:]}")
        recs = hook.snap()[ini:]
        a1 = [r for r in recs if r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("state") == "alert"]
        b1 = [r for r in recs if r["path"] == "/webhook/beta" and isinstance(r["json"], dict) and r["json"].get("type") == "bridge.alert"]
        g1 = [r for r in recs if r["path"] == "/webhook/gamma" and isinstance(r["json"], dict) and r["json"].get("type") == "bridge.alert"]
        cont.check("I2: bridge.alert passa em todos os niveis (alpha important/muse, beta all/canonical, gamma requests/max)",
                   len(a1) >= 1 and len(b1) >= 1 and len(g1) >= 1 and all(r["valid"] for r in a1 + b1 + g1)
                   and a1[0]["json"].get("type") == "event" and a1[0]["json"].get("event") == "run"
                   and "severity" not in (a1[0]["json"].get("title") or ""), f"a={len(a1)} b={len(b1)} g={len(g1)}")
        print(f"i2_parada_ms={dt*1000:.0f}", flush=True)
    finally:
        matar_proc(p)


# ---------------------------------------------------------------- cenario canal pausado (segredo ausente)
def cenario_pausado(a, cont, hook, work):
    sc = preparar_root_i(a.base, work, "pausado", 49219, hook.port, CLI_REAL,
                         canais_i("/tmp/nao-mexe", hook.port, alpha_command_folder=False, beta_command_folder=False, gamma_inbox=False),
                         {"secrets": {}, "db": []}, work)
    sc["t3home"] = os.path.join(work, "i", "pausado", "t3home")
    os.makedirs(sc["t3home"], exist_ok=True)
    root = sc["root"]
    # sem secrets/alpha.output e sem beta/gamma.output: os tres canais pausam
    canais = canais_i(root, hook.port, alpha_command_folder=False, beta_command_folder=False, gamma_inbox=False)
    canais = [canais[0]]
    criar_config_i(root, 49219, CLI_REAL, canais)
    inserir_token_db(sc["db"], "mcp-read", "tok-mcp-pausado", "http://127.0.0.1:49219", "orchestration:read")
    log = os.path.join(sc["w"], "daemon.log")
    p = None
    try:
        p = iniciar_daemon(a, sc, log, ["--report-ms", "120", "--reconcile-ms", "400", "--retry-ms", "200",
                                        "--alert-ms", "500", "--tick-ms", "20", "--recover-ms", "500"])
        ok = wait_until(lambda: "RUN status=alert kind=channel_paused reason=secret_missing" in ler(log), 15)
        rc, dt = parar_gracioso(p)
        p = None
        txt = ler(log)
        cont.check("I2b: canal sem segredo pausa sozinho e avisa no stdout com motivo fixo",
                   ok and "RUN_OK channels=1 command_folder=0 inbox=0" in txt and rc == 0 and "SHUTDOWN_OK" in txt and dt < 2.0,
                   f"ok={ok} rc={rc} dt={dt:.3f} {txt[-250:]}")
        cont.check("I2b: aviso de pausa nao vaza segredo nem caminho", root not in txt and "tok-mcp-pausado" not in txt, "")
    finally:
        matar_proc(p)


# ---------------------------------------------------------------- cenario handler exec (issue/renew/t3cli)
def cenario_exec(a, cont, port, hook, work, t3base, project, t3iso, mcp_tok, cli_real):
    sc = preparar_root_i(a.base, work, "exec", port, hook.port, cli_real,
                         canais_i("/tmp/nao-mexe", hook.port, alpha_command_folder=False, beta_command_folder=False, gamma_inbox=False),
                         {"secrets": {}, "db": []}, work)
    sc["t3home"] = t3base
    root = sc["root"]
    escrever_segredo(a.base, root, "secrets/alpha.output", TOK_ALPHA, work)
    escrever_segredo(a.base, root, "secrets/beta.output", WHSEC_BETA, work)
    escrever_segredo(a.base, root, "secrets/gamma.output", TOK_GAMMA, work)
    criar_config_i(root, port, cli_real, canais_i(root, hook.port, alpha_command_folder=False, beta_command_folder=False, gamma_inbox=False))
    inserir_token_db(sc["db"], "mcp-read", mcp_tok, f"http://127.0.0.1:{port}", "orchestration:read")

    def ex(argv, ch="alpha", rid="exec-1", timeout=30000):
        r = c.rodar([a.base, "exec", root, "--channel", ch, "--id", rid, "--timeout-ms", str(timeout),
                     "--name", "alpha-i", "--argv-json", json.dumps(argv, ensure_ascii=False)], timeout=60)
        try:
            out = json.loads((r.stdout or "").strip().splitlines()[-1])
        except Exception:
            out = None
        return r, out

    r, o = ex(["python3", "hellt3a.py", "issue-token"], rid="req-issue")
    j = json.loads(o["stdout"]) if o and o.get("stdout") else {}
    cont.check("I3: handler exec issue-token emite token operar real e salva no banco",
               o is not None and o.get("exit_code") == 0 and o.get("ok") is True and j.get("issued") is True
               and j.get("kind") == "operate" and "token" not in (o.get("stdout") or "").lower().replace("operate", ""),
               str(o)[:250])
    toks0 = c.tokens_db(sc["db"])
    cont.check("I3: banco recebeu t3-operate", "t3-operate" in toks0 and len(toks0["t3-operate"][0]) > 20, str(list(toks0.keys())))
    # sessoes com label alpha-i
    sessoes = c.sessoes_ativas(t3iso, t3base, "alpha-i")
    cont.check("I3: issue-token usou installation.name como label/subject", bool(sessoes), str(sessoes))

    r, o = ex(["python3", "hellt3a.py", "renew"], rid="req-renew")
    j = json.loads(o["stdout"]) if o and o.get("stdout") else {}
    toks1 = c.tokens_db(sc["db"])
    cont.check("I3: renew troca o token operar e informa revogacao",
               o is not None and o.get("exit_code") == 0 and j.get("renewed") is True and j.get("kind") == "operate"
               and toks1["t3-operate"][0] != toks0["t3-operate"][0] and j.get("revocation") in ("revoked", "none_active", "left_active"),
               str(o)[:300])
    r, o = ex(["python3", "hellt3a.py", "pending"], rid="req-pend")
    pj = json.loads(o["stdout"]) if o and o.get("stdout") else None
    cont.check("I3: pending pelo handler exec responde lista JSON usando token operar", o is not None and o.get("exit_code") == 0 and isinstance(pj, list), str(o)[:200])

    r, o = ex(["python3", "hellt3a.py", "answer", "abc", "approve"], rid="req-bad")
    try:
        ej = json.loads(o["stderr"]) if o and o.get("stderr") else {}
    except Exception:
        ej = {}
    cont.check("I3: answer invalido no handler exec -> stderr JSON e exit 2",
               o is not None and o.get("exit_code") == 2 and o.get("ok") is False
               and ej.get("error") == "USER_APPROVAL_REQUIRED" and "message" in ej, str(o)[:250])

    # CLI falsa para hellt3w (modo lido de arquivo; ambiente do t3cli e minimo)
    fake_marker = os.path.join(sc["w"], "cli-chamadas")
    fake, fake_dir, fake_marker, fake_mode = criar_fake_cli(work, "i3", a.base, fake_marker)
    criar_config_i(root, port, fake, canais_i(root, hook.port, alpha_command_folder=False, beta_command_folder=False, gamma_inbox=False))
    with open(fake_mode, "w", encoding="utf-8") as f:
        json.dump({"exit": 0, "stdout": "{\"cli\":true}", "stderr": "aviso-cli"}, f)
    pr = subprocess.run([a.base, "exec", root, "--channel", "alpha", "--id", "req-w1", "--name", "alpha-i",
                         "--argv-json", json.dumps(["python3", "hellt3w.py", "send", "thread-1", "olá $(id)"], ensure_ascii=False)],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
    try:
        ow = json.loads((pr.stdout or "").strip().splitlines()[-1])
    except Exception:
        ow = None
    chamadas = [json.loads(ler(os.path.join(fake_marker, f))) for f in os.listdir(fake_marker)] if os.path.isdir(fake_marker) else []
    cont.check("I3: hellt3w send repassa stdout/stderr/exit da CLI falsa",
               ow is not None and ow.get("exit_code") == 0 and "{\"cli\":true}" in ow.get("stdout", "")
               and "aviso-cli" in ow.get("stderr", ""), str(ow)[:250])
    cont.check("I3: mensagem viaja so no stdin e argv da CLI sai literal",
               len(chamadas) == 1 and chamadas[0].get("stdin") == "olá $(id)"
               and chamadas[0].get("argv") == ["thread", "send", "thread-1", "-", "--json"], str(chamadas)[:250])
    with open(fake_mode, "w", encoding="utf-8") as f:
        json.dump({"exit": 7, "stdout": "", "stderr": ""}, f)
    pr = subprocess.run([a.base, "exec", root, "--channel", "alpha", "--id", "req-w2", "--name", "alpha-i",
                         "--argv-json", json.dumps(["python3", "hellt3w.py", "show", "thread-1"])],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
    try:
        ow2 = json.loads((pr.stdout or "").strip().splitlines()[-1])
    except Exception:
        ow2 = None
    cont.check("I3: hellt3w repassa exit code nao zero da CLI", ow2 is not None and ow2.get("exit_code") == 7 and ow2.get("ok") is False, str(ow2)[:250])
    print("i3_ok", flush=True)


# ---------------------------------------------------------------- cenario sem token operar
def cenario_sem_operar(a, cont, port, hook, work, t3base, project, op_tok, mcp_tok, alog):
    sc = preparar_root_i(a.base, work, "semoperar", port, hook.port, CLI_REAL,
                         canais_i("/tmp/nao-mexe", hook.port, alpha_command_folder=True, beta_command_folder=False, gamma_inbox=False),
                         {"secrets": {}, "db": []}, work)
    sc["t3home"] = t3base
    root = sc["root"]
    escrever_segredo(a.base, root, "secrets/alpha.output", TOK_ALPHA, work)
    escrever_segredo(a.base, root, "secrets/beta.output", WHSEC_BETA, work)
    escrever_segredo(a.base, root, "secrets/gamma.output", TOK_GAMMA, work)
    criar_config_i(root, port, CLI_REAL,
                   canais_i(root, hook.port, alpha_command_folder=True, beta_command_folder=False, gamma_inbox=False))
    inserir_token_db(sc["db"], "mcp-read", mcp_tok, f"http://127.0.0.1:{port}", "orchestration:read")
    log = os.path.join(sc["w"], "daemon.log")
    p = None
    try:
        ini = len(hook.snap())
        p = iniciar_daemon(a, sc, log, ["--report-ms", "250", "--reconcile-ms", "400", "--retry-ms", "200",
                                        "--alert-ms", "500", "--tick-ms", "20", "--recover-ms", "500"])
        ok0 = wait_until(lambda: "RUN_OK channels=3 command_folder=1 inbox=0" in ler(log), 15)
        txt0 = ler(log)
        cont.check("I4: sobe sem token operar e avisa no log",
                   ok0 and "RUN status=alert kind=operate_token reason=missing" in txt0, txt0[-300:])
        tid_done = launch_msg(port, mcp_tok, project, "SemOperar Done", "mockAcpDone", "mock-model", "concluida sem operar")
        okc = wait_until(lambda: any(r["path"] == "/webhook/beta" and isinstance(r["json"], dict) and r["json"].get("type") == "run.completed"
                                     for r in hook.snap()[ini:]), 15)
        cont.check("I4: eventos e webhooks funcionam sem token operar", okc, ler(log)[-200:])
        # pending e answer recusam claro pedindo issue-token
        pend = pedido_mb(root, mall_alpha(sc), "pend-noop", ["python3", "hellt3a.py", "pending"], 25)
        pe = json.loads(pend["stderr"]) if pend and pend.get("stderr") else {}
        cont.check("I4: pending sem operar devolve NO_TOKEN/exit 3 pedindo issue-token",
                   pend is not None and pend.get("exit_code") == 3 and pe.get("error") == "NO_TOKEN" and "issue-token" in pe.get("message", ""),
                   str(pend)[:250])
        tid_app = launch_msg(port, mcp_tok, project, "SemOperar Aprovar", "fakeacp", "fake-model", "pedido sem operar")
        rs = esperar_req(tid_app, port, op_tok)
        rid = next((r.get("id") for r in rs if r.get("status") == "pending"), "")
        ans = pedido_mb(root, mall_alpha(sc), "ans-noop", ["python3", "hellt3a.py", "answer", rid, "approve", "--user-approved"], 25)
        ae = json.loads(ans["stderr"]) if ans and ans.get("stderr") else {}
        cont.check("I4: answer sem operar devolve NO_TOKEN/exit 3 e nao aprova",
                   ans is not None and ans.get("exit_code") == 3 and ae.get("error") == "NO_TOKEN" and "issue-token" in ae.get("message", ""),
                   str(ans)[:250])
        time.sleep(0.5)
        tool = tool_de(rid)
        ag = [x for x in agent_lines(alog) if x.get("tool_call_id") == tool and x.get("event") == "permission_response"]
        cont.check("I4: agente nao recebeu decisao (pedido segue pendente)", len(ag) == 0, str(ag))
        # resolve externamente para nao deixar pendencia no T3
        if rid:
            dispatcher_externo(port, op_tok, tid_app, rid, "decline", "semoperar-ext-1")
            wait_until(lambda: any(r.get("id") == rid and r.get("status") == "resolved" for r in reqs_da_thread(port, op_tok, tid_app)), 8, 0.2)
        rc, dt = parar_gracioso(p)
        p = None
        cont.check("I4: parada limpa < 2 s", rc == 0 and "SHUTDOWN_OK" in ler(log) and dt < 2.0, f"rc={rc} dt={dt:.3f}")
        print(f"i4_parada_ms={dt*1000:.0f}", flush=True)
    finally:
        matar_proc(p)


# ---------------------------------------------------------------- cenarios sem mcp-read
def cenario_sem_mcp(a, cont, work):
    for nome, tok, exp in (("sem-mcp", None, 10**15), ("mcp-expirado", "tok-mcp-expirado", 1)):
        sc = preparar_root_i(a.base, work, nome, 49219, 49232, CLI_REAL,
                             canais_i("/tmp/nao-mexe", 49232, alpha_command_folder=False, beta_command_folder=False, gamma_inbox=False),
                             {"secrets": {}, "db": []}, work)
        sc["t3home"] = os.path.join(work, "i", nome, "t3home")
        os.makedirs(sc["t3home"], exist_ok=True)
        root = sc["root"]
        escrever_segredo(a.base, root, "secrets/alpha.output", TOK_ALPHA, work)
        escrever_segredo(a.base, root, "secrets/beta.output", WHSEC_BETA, work)
        escrever_segredo(a.base, root, "secrets/gamma.output", TOK_GAMMA, work)
        criar_config_i(root, 49219, CLI_REAL,
                       canais_i(root, 49232, alpha_command_folder=False, beta_command_folder=False, gamma_inbox=False))
        if tok is not None:
            inserir_token_db(sc["db"], "mcp-read", tok, "http://127.0.0.1:49219", "orchestration:read")
            os.umask(0o077)
            con = sqlite3.connect(sc["db"], timeout=10)
            try:
                con.execute("UPDATE tokens SET expira_em=?", (exp,))
                con.commit()
            finally:
                con.close()
        log = os.path.join(sc["w"], "daemon.log")
        p = iniciar_proc([a.base, "run", root] + base_args(sc), log)
        try:
            rc = p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            matar_proc(p)
            rc = 999
        txt = ler(log)
        matar_proc(p)
        cont.check(f"I5 ({nome}): sem mcp-read valido nao sobe, erro claro com login-mcp",
                   rc != 0 and "mcp_token_missing" in txt and "login-mcp" in txt and "RUN_OK" not in txt and "SHUTDOWN_OK" not in txt,
                   f"rc={rc} {txt[-250:]}")
        os.umask(0o077)
        con = sqlite3.connect(sc["db"], timeout=10)
        try:
            nf = con.execute("SELECT count(*) FROM facts").fetchone()[0]
        finally:
            con.close()
        cont.check(f"I5 ({nome}): nenhum fato gravado", nf == 0, str(nf))
    print("i5_ok", flush=True)


# ---------------------------------------------------------------- quedas (gates)
def cenario_queda(a, cont, port, hook, work, t3base, project, op_tok, mcp_tok, alog):
    # ---- queda entre claim e envio
    sc = preparar_root_i(a.base, work, "queda-claim", port, hook.port, CLI_REAL,
                         canais_i("/tmp/nao-mexe", hook.port, alpha_command_folder=True, beta_command_folder=False, gamma_inbox=False),
                         {"secrets": {}, "db": []}, work)
    sc["t3home"] = t3base
    root = sc["root"]
    escrever_segredo(a.base, root, "secrets/alpha.output", TOK_ALPHA, work)
    escrever_segredo(a.base, root, "secrets/beta.output", WHSEC_BETA, work)
    escrever_segredo(a.base, root, "secrets/gamma.output", TOK_GAMMA, work)
    criar_config_i(root, port, CLI_REAL,
                   canais_i(root, hook.port, alpha_command_folder=True, beta_command_folder=False, gamma_inbox=False))
    db = sc["db"]
    inserir_token_db(db, "mcp-read", mcp_tok, f"http://127.0.0.1:{port}", "orchestration:read")
    inserir_token_db(db, "t3-operate", op_tok, f"http://127.0.0.1:{port}", "orchestration:read orchestration:operate")
    log = os.path.join(sc["w"], "daemon-1.log")
    marker = os.path.join(sc["w"], "gate-claim.marker")
    p = None
    ini = len(hook.snap())
    try:
        p = iniciar_daemon(a, sc, log, ["--report-ms", "250", "--reconcile-ms", "400", "--retry-ms", "200",
                                        "--alert-ms", "500", "--tick-ms", "20", "--recover-ms", "500",
                                        "--gate-claim-ms", "8000", "--gate-marker", marker])
        wait_until(lambda: "RUN_OK" in ler(log), 15)
        tid = launch_msg(port, mcp_tok, project, "Queda Claim", "fakeacp", "fake-model", "pedido queda claim")
        rs = esperar_req(tid, port, op_tok)
        rid = next((r.get("id") for r in rs if r.get("status") == "pending"), "")
        ans_out = escrever_pedido_mb(root, mall_alpha(sc), "ans-claim", ["python3", "hellt3a.py", "answer", rid, "approve", "--user-approved"])
        okmark = wait_until(lambda: os.path.exists(marker) and "claim" in ler(marker), 20, 0.05)
        cont.check("I6: marcador de claim antes do envio apareceu", bool(okmark), "")
        # le estado no banco antes de matar? mata primeiro para nao disputar o sqlite
        matar_proc(p)
        p = None
        tool = tool_de(rid)
        ag_before = [x for x in agent_lines(alog) if x.get("tool_call_id") == tool and x.get("event") == "permission_response"]
        os.umask(0o077)
        con = sqlite3.connect(db, timeout=10)
        try:
            row = con.execute("SELECT estado, decisao_final, origem_final, command_id FROM requests WHERE id=?", (rid,)).fetchone()
            nans = con.execute("SELECT count(*) FROM answers WHERE pedido_id=?", (rid,)).fetchone()[0]
        finally:
            con.close()
        cid1 = row[3] if row else None
        cont.check("I6: apos queda antes do envio: pedido reivindicado, sem decisao no agente, answer registrada",
                   row is not None and row[0] == "reivindicado" and len(ag_before) == 0 and nans == 1 and bool(cid1),
                   f"row={row} ag={ag_before} ans={nans}")
        # reinicia sem gate -> recuperacao resend com mesmo commandId
        log2 = os.path.join(sc["w"], "daemon-2.log")
        p = iniciar_daemon(a, sc, log2, ["--report-ms", "250", "--reconcile-ms", "400", "--retry-ms", "200",
                                         "--alert-ms", "500", "--tick-ms", "20", "--recover-ms", "500"])
        okr = wait_until(lambda: "RUN_OK" in ler(log2), 15)
        okp = wait_until(lambda: any(r.get("id") == rid and r.get("status") == "resolved" and r.get("decision") == "accept" for r in reqs_da_thread(port, op_tok, tid)), 25, 0.2)
        okag = wait_until(lambda: len([x for x in agent_lines(alog) if x.get("tool_call_id") == tool and x.get("event") == "permission_response"]) == 1, 15)
        ag = [x for x in agent_lines(alog) if x.get("tool_call_id") == tool and x.get("event") == "permission_response"]
        ex = [x for x in agent_lines(alog) if x.get("tool_call_id") == tool and x.get("event") == "tool_executed"]
        wait_until(lambda: hook.count(lambda r: r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("event") == "request" and r["json"].get("state") == "resolved", ini) >= 1, 10, 0.1)
        rc, dt = parar_gracioso(p)
        p = None
        os.umask(0o077)
        con = sqlite3.connect(db, timeout=10)
        try:
            row2 = con.execute("SELECT estado, decisao_final, origem_final, command_id FROM requests WHERE id=?", (rid,)).fetchone()
            nans2 = con.execute("SELECT count(*) FROM answers WHERE pedido_id=?", (rid,)).fetchone()[0]
        finally:
            con.close()
        cont.check("I6: reinicio recupera com mesmo commandId, 1 decisao, 1 execucao e aviso sem perder",
                   okr and okp and okag and row2 is not None and row2[1] == "accept" and row2[2] == "alpha"
                   and row2[3] == cid1 and nans2 == 1 and len(ag) == 1 and ag[0].get("option_id") == "allow-once"
                   and len(ex) == 1 and hook.count(lambda r: r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("event") == "request" and r["json"].get("state") == "resolved", ini) >= 1
                   and rc == 0 and "SHUTDOWN_OK" in ler(log2) and dt < 2.0,
                   f"okp={okp} ag={ag} ex={ex} row2={row2} cid1={cid1} rc={rc} dt={dt:.3f}")
        print(f"i6_claim_cid_igual={bool(row2 and row2[3]==cid1)} i6_parada_ms={dt*1000:.0f}", flush=True)
    finally:
        matar_proc(p)

    # ---- queda depois do envio (antes de marcar confirmado)
    # mcp-read localmente valido mas recusado pelo T3: os eventos nao fecham o pedido
    # durante o gate; o pedido e semeado no banco para o arbitro reivindicar.
    sc2 = preparar_root_i(a.base, work, "queda-envio", port, hook.port, CLI_REAL,
                          canais_i("/tmp/nao-mexe", hook.port, alpha_command_folder=True, beta_command_folder=False, gamma_inbox=False),
                          {"secrets": {}, "db": []}, work)
    sc2["t3home"] = t3base
    root2 = sc2["root"]
    escrever_segredo(a.base, root2, "secrets/alpha.output", TOK_ALPHA, work)
    escrever_segredo(a.base, root2, "secrets/beta.output", WHSEC_BETA, work)
    escrever_segredo(a.base, root2, "secrets/gamma.output", TOK_GAMMA, work)
    criar_config_i(root2, port, CLI_REAL,
                   canais_i(root2, hook.port, alpha_command_folder=True, beta_command_folder=False, gamma_inbox=False))
    db2 = sc2["db"]
    inserir_token_db(db2, "mcp-read", "tok-mcp-recusado-queda-envio", f"http://127.0.0.1:{port}", "orchestration:read")
    inserir_token_db(db2, "t3-operate", op_tok, f"http://127.0.0.1:{port}", "orchestration:read orchestration:operate")
    tid = launch_msg(port, mcp_tok, project, "Queda Envio", "fakeacp", "fake-model", "pedido queda envio")
    rs = esperar_req(tid, port, op_tok)
    rid = next((r.get("id") for r in rs if r.get("status") == "pending"), "")
    os.umask(0o077)
    con = sqlite3.connect(db2, timeout=10)
    try:
        con.execute("INSERT OR REPLACE INTO requests(id, thread, estado, criado_em, expira_em) VALUES(?,?,?,?,?)",
                    (rid, tid, "aberto", now_ms(), now_ms() + 3_600_000))
        con.commit()
    finally:
        con.close()
    for suf in ("", "-wal", "-shm"):
        if os.path.exists(db2 + suf):
            os.chmod(db2 + suf, 0o600)
    log = os.path.join(sc2["w"], "daemon-1.log")
    marker2 = os.path.join(sc2["w"], "gate-send.marker")
    p = None
    ini2 = len(hook.snap())
    try:
        p = iniciar_daemon(a, sc2, log, ["--report-ms", "250", "--reconcile-ms", "400", "--retry-ms", "200",
                                         "--alert-ms", "500", "--tick-ms", "20", "--recover-ms", "500",
                                         "--gate-send-ms", "9000", "--gate-marker", marker2])
        wait_until(lambda: "RUN_OK" in ler(log), 15)
        escrever_pedido_mb(root2, mall_alpha(sc2), "ans-send", ["python3", "hellt3a.py", "answer", rid, "approve", "--user-approved"])
        okmark = wait_until(lambda: os.path.exists(marker2) and "send" in ler(marker2), 25, 0.05)
        tool = tool_de(rid)
        okres = wait_until(lambda: any(r.get("id") == rid and r.get("status") == "resolved" and r.get("decision") == "accept" for r in reqs_da_thread(port, op_tok, tid)), 8, 0.2)
        cont.check("I6: marcador de pos-envio e projecao resolved/accept antes da queda", bool(okmark) and bool(okres), f"mark={okmark} res={okres}")
        matar_proc(p)
        p = None
        os.umask(0o077)
        con = sqlite3.connect(db2, timeout=10)
        try:
            row = con.execute("SELECT estado, decisao_final, origem_final, command_id FROM requests WHERE id=?", (rid,)).fetchone()
            nans = con.execute("SELECT count(*) FROM answers WHERE pedido_id=?", (rid,)).fetchone()[0]
        finally:
            con.close()
        cid1 = row[3] if row else None
        ag0 = [x for x in agent_lines(alog) if x.get("tool_call_id") == tool and x.get("event") == "permission_response"]
        cont.check("I6: apos queda depois do envio: ainda reivindicado no banco e agente ja decidiu 1 vez",
                   row is not None and row[0] == "reivindicado" and len(ag0) == 1 and nans == 1, f"row={row} ag={ag0}")
        log2 = os.path.join(sc2["w"], "daemon-2.log")
        p = iniciar_daemon(a, sc2, log2, ["--report-ms", "250", "--reconcile-ms", "400", "--retry-ms", "200",
                                         "--alert-ms", "500", "--tick-ms", "20", "--recover-ms", "500"])
        okr = wait_until(lambda: "RUN_OK" in ler(log2), 15)
        okc = wait_until(lambda: hook.count(lambda r: r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("event") == "request" and r["json"].get("state") == "resolved", ini2) >= 1, 20, 0.1)
        time.sleep(0.7)
        rc, dt = parar_gracioso(p)
        p = None
        os.umask(0o077)
        con = sqlite3.connect(db2, timeout=10)
        try:
            row2 = con.execute("SELECT estado, decisao_final, origem_final, command_id FROM requests WHERE id=?", (rid,)).fetchone()
            nans2 = con.execute("SELECT count(*) FROM answers WHERE pedido_id=?", (rid,)).fetchone()[0]
            nres = con.execute("SELECT count(*) FROM facts WHERE id=?", ("thread.input_resolved:" + rid,)).fetchone()[0]
        finally:
            con.close()
        ag = [x for x in agent_lines(alog) if x.get("tool_call_id") == tool and x.get("event") == "permission_response"]
        ex = [x for x in agent_lines(alog) if x.get("tool_call_id") == tool and x.get("event") == "tool_executed"]
        cont.check("I6: reinicio confirma pela projecao sem segunda decisao e avisa uma vez",
                   okr and okc and row2 is not None and row2[1] == "accept" and row2[2] == "alpha"
                   and row2[3] == cid1 and nans2 == 1 and len(ag) == 1 and len(ex) == 1 and nres == 1
                   and hook.count(lambda r: r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("event") == "request" and r["json"].get("state") == "resolved", ini2) == 1
                   and rc == 0 and "SHUTDOWN_OK" in ler(log2) and dt < 2.0,
                   f"okr={okr} okc={okc} row2={row2} cid1={cid1} ag={ag} ex={ex} nres={nres} rc={rc} dt={dt:.3f}")
        print(f"i6_send_cid_igual={bool(row2 and row2[3]==cid1)} i6_send_parada_ms={dt*1000:.0f}", flush=True)
    finally:
        matar_proc(p)


# ---------------------------------------------------------------- queda no outbox (webhook recebido sem marcacao)
def cenario_outbox_queda(a, cont, port, hook, work, t3base, project, op_tok, mcp_tok):
    sc = preparar_root_i(a.base, work, "outbox-queda", port, hook.port, CLI_REAL,
                         canais_i("/tmp/nao-mexe", hook.port, alpha_command_folder=False, beta_command_folder=False, gamma_inbox=False),
                         {"secrets": {}, "db": []}, work)
    sc["t3home"] = t3base
    root = sc["root"]
    escrever_segredo(a.base, root, "secrets/alpha.output", TOK_ALPHA, work)
    escrever_segredo(a.base, root, "secrets/beta.output", WHSEC_BETA, work)
    escrever_segredo(a.base, root, "secrets/gamma.output", TOK_GAMMA, work)
    # somente alpha para o aviso run.completed: remove beta/gamma da config
    ch = [canais_i(root, hook.port, alpha_command_folder=False, beta_command_folder=False, gamma_inbox=False)[0]]
    ch[0]["level"] = "all"
    criar_config_i(root, port, CLI_REAL, ch)
    db = sc["db"]
    inserir_token_db(db, "mcp-read", mcp_tok, f"http://127.0.0.1:{port}", "orchestration:read")
    log = os.path.join(sc["w"], "daemon-1.log")
    p = None
    try:
        p = iniciar_daemon(a, sc, log, ["--report-ms", "250", "--reconcile-ms", "400", "--retry-ms", "200",
                                        "--alert-ms", "500", "--tick-ms", "20", "--recover-ms", "500"])
        wait_until(lambda: "RUN_OK channels=1 command_folder=0 inbox=0" in ler(log), 15)
        time.sleep(1.2)
        hook.hold_left["/webhook/alpha"] = 1
        hook.hold_hit.clear()
        ini_b = len(hook.snap())
        tid = launch_msg(port, mcp_tok, project, "Outbox Queda", "mockAcpDone", "mock-model", "concluida outbox queda")
        st = esperar_thread(port, mcp_tok, tid, {"completed", "failed", "cancelled", "interrupted"})
        okhit = hook.hold_hit.wait(15)
        recs1 = [r for r in hook.snap()[ini_b:] if r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("state") == "completed"]
        cont.check("I6b: webhook recebeu o aviso antes da queda", bool(okhit) and st == "completed" and len(recs1) == 1, f"hit={okhit} recs={len(recs1)}")
        matar_proc(p)
        p = None
        # banco deve ter outbox pendente (nao marcou entregue)
        os.umask(0o077)
        con = sqlite3.connect(db, timeout=10)
        try:
            linha = con.execute("SELECT estado FROM outbox WHERE canal='alpha' ORDER BY rowid DESC LIMIT 1").fetchone()
        finally:
            con.close()
        cont.check("I6b: outbox segue pendente apos a queda (nao marcou entregue)", linha is not None and linha[0] == "pendente", str(linha))
        log2 = os.path.join(sc["w"], "daemon-2.log")
        p = iniciar_daemon(a, sc, log2, ["--report-ms", "250", "--reconcile-ms", "400", "--retry-ms", "200",
                                         "--alert-ms", "500", "--tick-ms", "20", "--recover-ms", "500"])
        okr = wait_until(lambda: "RUN_OK" in ler(log2), 15)
        def reenviou():
            rs = [r for r in hook.snap()[ini_b:] if r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("state") == "completed"]
            return len(rs) >= 2
        ok2 = wait_until(reenviou, 20)
        time.sleep(1.8)
        rs = [r for r in hook.snap()[ini_b:] if r["path"] == "/webhook/alpha" and isinstance(r["json"], dict) and r["json"].get("state") == "completed"]
        rc, dt = parar_gracioso(p)
        p = None
        os.umask(0o077)
        con = sqlite3.connect(db, timeout=10)
        try:
            entregues = con.execute("SELECT count(*) FROM outbox WHERE canal='alpha' AND estado='entregue'").fetchone()[0]
        finally:
            con.close()
        cont.check("I6b: reenvio apos reinicio (pelo menos uma vez), marca entregue e depois nao repete",
                   okr and ok2 and entregues >= 1 and len(rs) == 2 and rs[0]["body"] == rs[1]["body"],
                   f"okr={okr} ok2={ok2} entregue={entregues} n={len(rs)} mesmos={len(rs)>=2 and rs[0]['body']==rs[1]['body']}")
        cont.check("I6b: parada limpa < 2 s", rc == 0 and "SHUTDOWN_OK" in ler(log2) and dt < 2.0, f"rc={rc} dt={dt:.3f}")
        print(f"i6b_reenvios={len(rs)} i6b_parada_ms={dt*1000:.0f}", flush=True)
    finally:
        hook.hold_left.pop("/webhook/alpha", None)
        matar_proc(p)


# ---------------------------------------------------------------- producao ponte.exe + BLOOD_THREADS=1
def cenario_producao(a, cont, port, hook, work, sc, t3base, project, op_tok, mcp_tok, prod):
    log = os.path.join(sc["w"], "prod-run.log")
    # flags proibidas no run de producao
    for flag, val in (("--save-fault", "not-written"), ("--pause", "before-issue"), ("--marker", "x"),
                      ("--report-ms", "100"), ("--gate-claim-ms", "1"), ("--recover-ms", "100")):
        r = c.rodar([prod, "run", sc["root"], flag, val], timeout=15)
        okrej = r.returncode != 0 and "kind=usage" in c.texto(r) and "RUN_OK" not in c.texto(r)
        cont.check(f"I7: producao run recusa {flag}", okrej, c.texto(r)[-200:])
    env = dict(os.environ)
    env["BLOOD_THREADS"] = "1"
    ini = len(hook.snap())
    p = None
    try:
        p = iniciar_daemon(a, sc, log, [], env=env, prod=True)
        ok0 = wait_until(lambda: "RUN_OK channels=3 command_folder=2 inbox=1" in ler(log), 20)
        cont.check("I7: ponte.exe run de producao sobe (BLOOD_THREADS=1)", ok0, ler(log)[-300:])
        r2 = subprocess.run([prod, "run", sc["root"]], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15, env=env)
        cont.check("I7: segundo ponte.exe run recusado pela trava", r2.returncode != 0 and "already_locked" in c.texto(r2), c.texto(r2)[-200:])
        ping = pedido_mb(sc["root"], mall_alpha(sc), "prod-ping", ["bridge-ping"], 25)
        pj = json.loads(ping["stdout"]) if ping and ping.get("stdout") else {}
        cont.check("I7: producao processa pedido da command_folder (bridge-ping)", ping is not None and ping.get("exit_code") == 0 and pj.get("pong") is True, str(ping)[:200])
        tid = launch_msg(port, mcp_tok, project, "Producao I", "mockAcpDone", "mock-model", "concluida producao")
        st = esperar_thread(port, mcp_tok, tid, {"completed", "failed", "cancelled", "interrupted"})
        okc = wait_until(lambda: any(r["path"] == "/webhook/beta" and isinstance(r["json"], dict) and r["json"].get("type") == "run.completed"
                                     for r in hook.snap()[ini:]), 20)
        cont.check("I7: producao entrega run.completed no webhook real", st == "completed" and okc, f"st={st} log={ler(log)[-200:]}")
        rc, dt = parar_gracioso(p)
        p = None
        txt = ler(log)
        cont.check("I7: producao para por sinal em < 2 s e imprime SHUTDOWN_OK", rc == 0 and "SHUTDOWN_OK" in txt and dt < 2.0, f"rc={rc} dt={dt:.3f} {txt[-200:]}")
        cont.check("I7: log de producao so com linhas RUN/erro sem segredos",
                   all(x not in txt for x in (TOK_ALPHA, op_tok, "Producao I", tid)), "")
        print(f"i7_prod_parada_ms={dt*1000:.0f}", flush=True)
    finally:
        matar_proc(p)


# ---------------------------------------------------------------- helpers de setup
def emitir_token_i(t3iso, base, path, operar, label):
    escopos = ["--scope", "orchestration:read"]
    if operar:
        escopos += ["--scope", "orchestration:operate"]
    fim = time.time() + 15.0
    while time.time() < fim:
        r = subprocess.run(mc.t3iso_argv(t3iso, base, "auth", "session", "issue", *escopos,
                                         "--subject", label, "--ttl", "2h", "--label", label, "--token-only"),
                           capture_output=True, text=True, timeout=15)
        tok = (r.stdout or "").strip()
        if r.returncode == 0 and tok:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(tok + "\n")
            return tok
        time.sleep(0.3)
    raise RuntimeError("falha ao emitir token no T3 isolado")


def preparar_t3(a, work):
    t3base = os.path.join(work, "i-t3base")
    w = os.path.join(work, "i")
    os.makedirs(w, exist_ok=True)
    h.preparar_mock_done(t3base, a.t3_app, w)
    # adiciona provedor fakeacp (mock_agent.py do arbiter, via cli_runner)
    mock_dir = os.path.join(w, "mock")
    os.makedirs(mock_dir, exist_ok=True)
    agent_py = os.path.join(ARB_DIR, "mock_agent.py")
    if c.WIN:
        wrapper = os.path.join(mock_dir, "wrapper_fake.exe")
        shutil.copyfile(mc.CLI_RUNNER, wrapper)
        cfg = os.path.join(mock_dir, "wrapper_fake.cfg")
        with open(cfg, "w", encoding="utf-8", newline="\n") as f:
            f.write("prog=%s\n" % plain(sys.executable))
            f.write("arg=%s\n" % plain(agent_py))
    else:
        wrapper = os.path.join(mock_dir, "wrapper_fake.sh")
        with open(wrapper, "w", encoding="utf-8", newline="\n") as f:
            f.write("#!/bin/sh\nexec %s %s \"$@\"\n" % (sys.executable, agent_py))
        os.chmod(wrapper, 0o755)
    sp = os.path.join(t3base, "base", "userdata", "settings.json")
    with open(sp, "r", encoding="utf-8") as f:
        settings = json.load(f)
    alog = os.path.join(w, "agente.log")
    settings["defaultRuntimeMode"] = "approval-required"
    settings["providerInstances"]["fakeacp"] = {
        "driver": "acpRegistry", "displayName": "Fake ACP", "enabled": True,
        "environment": [{"name": "APROV_LOG", "value": alog}],
        "config": {"source": "local", "commandPath": wrapper, "commandArgs": [], "enabled": True},
    }
    with open(sp, "w", encoding="utf-8") as f:
        json.dump(settings, f)
    return t3base, alog


CLI_REAL = ""
TOK_ALPHA = "tok_alpha_parte_i"
TOK_GAMMA = "tok_gamma_parte_i"
TOK_GAMMA_IN = "tok_gamma_inbox_read"
WHSEC_BETA = "whsec_" + base64.b64encode(hashlib.sha256(b"beta-parte-i").digest()).decode()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--t3iso", required=True)
    ap.add_argument("--t3-app", default="")
    ap.add_argument("--prod", required=True)
    ap.add_argument("--port", type=int, default=49219)
    ap.add_argument("--hook-port", type=int, default=49232)
    ap.add_argument("--inbox-port", type=int, default=49233)
    a = ap.parse_args()
    os.umask(0o077)
    cont = c.Contador("I")
    work = a.work
    os.makedirs(os.path.join(work, "i"), exist_ok=True)
    logs = os.path.join(work, "logs")
    os.makedirs(logs, exist_ok=True)
    routes = {
        "/webhook/alpha": {"auth": "bearer", "secret": TOK_ALPHA, "status": 200},
        "/webhook/beta": {"auth": "standard-webhooks", "secret": WHSEC_BETA, "status": 202},
        "/webhook/gamma": {"auth": "bearer", "secret": TOK_GAMMA, "status": 200},
    }
    hook = HookServer(a.hook_port, routes)
    t3 = None
    try:
        t3base, alog = preparar_t3(a, work)
        t3 = mc.iniciar_t3_com_pidfile(a.t3iso, t3base, a.port, os.path.join(logs, "i-t3.log"))
        ok_t3 = mc.esperar_t3(a.port, 45.0)
        ok_cli = mc.esperar_cli(a.t3iso, t3base, 20.0)
        cont.check("I0: T3 isolado sobe e CLI responde", ok_t3 and ok_cli, f"t3={ok_t3} cli={ok_cli}")
        project = mc.adicionar_projeto(a.t3iso, t3base, os.path.join(t3base, "proj"))
        mcp_tok = open(mc.emitir_token(a.t3iso, t3base, os.path.join(work, "i", "mcp.tok"), True, "prova-i-mcp")).read().strip()
        op_tok = emitir_token_i(a.t3iso, t3base, os.path.join(work, "i", "op.tok"), True, "prova-i-op")
        global CLI_REAL
        CLI_REAL = c.criar_wrapper(os.path.join(work, "cli-real"), a.t3iso, t3base)
        cli_real = CLI_REAL
        # cenario principal
        sc_main = None
        try:
            cenario_principal(a, cont, a.port, hook, work, t3base, project, op_tok, mcp_tok, alog, a.t3iso)
        except Exception as e:
            import traceback
            traceback.print_exc()
            cont.check("I1: sem excecao", False, repr(e)[:300])
        cenario_alerta(a, cont, hook, work)
        cenario_pausado(a, cont, hook, work)
        cenario_exec(a, cont, a.port, hook, work, t3base, project, a.t3iso, mcp_tok, cli_real)
        cenario_sem_operar(a, cont, a.port, hook, work, t3base, project, op_tok, mcp_tok, alog)
        cenario_sem_mcp(a, cont, work)
        cenario_queda(a, cont, a.port, hook, work, t3base, project, op_tok, mcp_tok, alog)
        cenario_outbox_queda(a, cont, a.port, hook, work, t3base, project, op_tok, mcp_tok)
        # recria root main limpo? usamos o root do cenario principal se existir; senao um novo
        sc_prod = preparar_root_i(a.base, work, "prod", a.port, a.hook_port, CLI_REAL,
                                  canais_i("/tmp/nao-mexe", a.hook_port, alpha_command_folder=True, beta_command_folder=True, gamma_inbox=True),
                                  {"secrets": {}, "db": []}, work)
        sc_prod["t3home"] = t3base
        rootp = sc_prod["root"]
        escrever_segredo(a.base, rootp, "secrets/alpha.output", TOK_ALPHA, work)
        escrever_segredo(a.base, rootp, "secrets/beta.output", WHSEC_BETA, work)
        escrever_segredo(a.base, rootp, "secrets/gamma.output", TOK_GAMMA, work)
        escrever_segredo(a.base, rootp, "secrets/gamma.input", TOK_GAMMA_IN, work)
        criar_config_i(rootp, a.port, CLI_REAL,
                       canais_i(rootp, a.hook_port, alpha_command_folder=True, beta_command_folder=True, gamma_inbox=True,
                                gamma_url=f"https://127.0.0.1:{a.inbox_port}/inbox/gamma"))
        inserir_token_db(sc_prod["db"], "mcp-read", mcp_tok, f"http://127.0.0.1:{a.port}", "orchestration:read")
        inserir_token_db(sc_prod["db"], "t3-operate", op_tok, f"http://127.0.0.1:{a.port}", "orchestration:read orchestration:operate")
        cenario_producao(a, cont, a.port, hook, work, sc_prod, t3base, project, op_tok, mcp_tok, a.prod)
        # inventaria tokens reais do T3 e dos bancos para a varredura
        c.inventariar(work, sc_prod["db"], "i-prod")
        for nm in ("main", "semoperar", "alerta", "exec", "queda-claim", "queda-envio", "outbox-queda"):
            d = os.path.join(work, "i", nm, "raiz", "ponte.sqlite")
            if os.path.exists(d):
                c.inventariar(work, d, "i-" + nm)
    finally:
        if t3 is not None:
            mc.parar_t3(t3)
        hook.close()
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
