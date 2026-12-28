#!/usr/bin/env python3
"""Provas do modulo http_api: config, segredos, HTTP hostil, comandos e concorrencia."""
import argparse
import hashlib
import hmac
import importlib.util
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import struct
import subprocess
import sys
import threading
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
WIN = os.name == "nt"
PY = sys.executable
BIN = ""
APP = ""
WORK = ""
SECRETS = []


def _carregar(nome, caminho):
    spec = importlib.util.spec_from_file_location(nome, caminho)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[nome] = mod
    spec.loader.exec_module(mod)
    return mod


FakeMcp = _carregar("http_api_fake_mcp", os.path.join(AQUI, "..", "status", "testes", "fake_mcp.py")).FakeMcp
FakeT3Base = _carregar("http_api_fake_t3", os.path.join(AQUI, "..", "ws_t3", "testes", "fake_t3.py")).FakeT3


class C:
    def __init__(self):
        self.ok = 0
        self.fal = 0

    def check(self, label, cond, detalhe=""):
        if cond:
            print(f"CHECK OK http_api: {label}", flush=True)
            self.ok += 1
        else:
            print(f"CHECK FALHOU http_api: {label}" + (f" | {detalhe}" if detalhe else ""), flush=True)
            self.fal += 1
        return bool(cond)

    def fim(self):
        print(f"RESUMO http_api check_ok={self.ok} check_falhou={self.fal}", flush=True)
        if self.fal == 0:
            print("RESULTADO GERAL: TODOS OS CHECKS PASSARAM", flush=True)
            return 0
        print("RESULTADO GERAL: HA FALHAS", flush=True)
        return 1


def plain(p):
    return p.replace("\\", "/")


def ler(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def rodar(args, timeout=30, env=None):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout, env=env)


def wait_until(pred, timeout=15.0, step=0.05):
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


def prep_dir(path):
    if os.path.isdir(path):
        return
    if WIN:
        r = rodar([BIN, "prepare-dir", path], timeout=30)
        if r.returncode != 0 or not (r.stdout or "").startswith("OK:"):
            raise RuntimeError(f"prepare-dir falhou: {r.returncode} {r.stdout!r} {r.stderr!r}")
    else:
        os.makedirs(path, exist_ok=True)
        os.chmod(path, 0o700)


def write_secret(root, rel, text, tag):
    src = os.path.join(WORK, "sec-" + hashlib.sha256((rel + tag).encode()).hexdigest()[:10] + ".txt")
    with open(src, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    try:
        r = rodar([BIN, "write-secret", plain(root), rel, plain(src)], timeout=30)
        if r.returncode != 0 or "OK" not in (r.stdout or ""):
            raise RuntimeError(f"write-secret falhou: {r.returncode} {r.stdout!r} {r.stderr!r}")
    finally:
        try:
            os.remove(src)
        except OSError:
            pass


def write_config(root, cfg):
    write_secret(root, "config.json", json.dumps(cfg, ensure_ascii=False), "config")


def write_raw_config(root, raw):
    write_secret(root, "config.json", raw, "rawconfig")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def config_base(port=8173, cli_path="/usr/local/bin/t3", channels=None, http_api="omit", limits=None):
    cfg = {
        "version": 2,
        "installation": {"name": "ponte-blood", "locale": "pt-BR"},
        "t3": {"address": f"http://127.0.0.1:{port}"},
        "channels": channels if channels is not None else [],
        "paths": {"t3_cli": cli_path},
        "intervals": {"reconcile_s": 60},
        "limits": limits or {
            "command_request_bytes": 524288,
            "command_output_bytes": 200000,
            "webhook_body_bytes": 1048576,
            "request_timeout_s": 600,
        },
    }
    if http_api != "omit":
        cfg["http_api"] = http_api
    return cfg


def config_try(name, cfg_or_raw):
    w = os.path.join(WORK, "cfg-" + name)
    shutil.rmtree(w, ignore_errors=True)
    os.makedirs(w, exist_ok=True)
    root = os.path.join(w, "raiz")
    prep_dir(root)
    if isinstance(cfg_or_raw, str):
        write_raw_config(root, cfg_or_raw)
    else:
        write_config(root, cfg_or_raw)
    d = rodar([BIN, "config-display", root], timeout=30)
    l = rodar([BIN, "config-load", root], timeout=30)
    return d, l


def config_load_err(name, cfg_or_raw):
    d, l = config_try(name, cfg_or_raw)
    txt = (l.stdout or "").strip()
    if l.returncode == 0 and txt == "OK":
        return None
    return txt


def config_ok_json(name, cfg):
    d, l = config_try(name, cfg)
    if l.returncode != 0 or (l.stdout or "").strip() != "OK":
        raise AssertionError(f"config {name} recusada: {l.stdout!r} {l.stderr!r}")
    if d.returncode != 0:
        raise AssertionError(f"display {name} falhou: {d.stdout!r}")
    return json.loads(d.stdout)


def parte_config(c):
    ch_http = [{"id": "alpha", "enabled": True, "level": "important", "authenticator": False,
                "input": {"adapter": "http_api"}}]
    d = config_ok_json("ok", config_base(channels=ch_http, http_api={"port": 8173}))
    c.check("config.http_api_exibido", d.get("http_api") == {"port": 8173}, str(d.get("http_api")))
    c.check("config.input_http_api_exibido", d["channels"][0].get("input") == {"adapter": "http_api"},
            str(d["channels"][0].get("input")))

    # bloco http_api com porta fora da faixa, vazia, tipo errado e campo extra
    for tag, val, want_field in [
        ("porta_baixa", {"port": 1023}, "http_api.port"),
        ("porta_alta", {"port": 65536}, "http_api.port"),
        ("porta_zero", {"port": 0}, "http_api.port"),
        ("porta_texto", {"port": "8173"}, "http_api.port"),
        ("porta_ausente", {}, "http_api.port"),
        ("campo_extra", {"port": 8173, "host": "0.0.0.0"}, "http_api.host"),
        ("tipo_errado", 8173, "http_api"),
    ]:
        e = config_load_err("api-" + tag, config_base(channels=ch_http, http_api=val))
        c.check("config.http_api_invalido_" + tag,
                e is not None and want_field in e, str(e))

    # input http_api com campo extra
    e = config_load_err("input_extra", config_base(channels=[
        {"id": "alpha", "enabled": True, "input": {"adapter": "http_api", "path": "/tmp/x"}}
    ], http_api={"port": 8173}))
    c.check("config.input_http_api_campo_extra_recusado", e is not None and "channels[0].input.path" in e, str(e))

    # canal ligado com http_api sem bloco: erro claro; desligado sem bloco: aceito
    e = config_load_err("sem_bloco", config_base(channels=ch_http))
    c.check("config.canal_ligado_http_api_sem_bloco_recusa",
            e is not None and "http_api" in e and "obrigatorio" in e, str(e))
    e_off = config_load_err("desligado_sem_bloco", config_base(channels=[
        {"id": "alpha", "enabled": False, "input": {"adapter": "http_api"}}
    ]))
    c.check("config.canal_desligado_http_api_sem_bloco_aceito", e_off is None, str(e_off))

    # dois adaptadores no mesmo canal (chave input repetida) recusado
    raw = ('{"version":2,"installation":{"name":"ponte-blood","locale":"pt-BR"},'
           '"t3":{"address":"http://127.0.0.1:8173"},'
           '"channels":[{"id":"alpha","enabled":true,'
           '"input":{"adapter":"http_api"},"input":{"adapter":"command_folder","path":"/tmp/x"}}],'
           '"paths":{"t3_cli":"/usr/local/bin/t3"}}')
    e = config_load_err("input_repetido", raw)
    c.check("config.mesmo_canal_dois_inputs_recusado", e is not None and "repetida" in e and "channels[0].input" in e, str(e))

    # sem bloco e sem canal http_api: exibicao nao ganha campo
    d2 = config_ok_json("sem_http", config_base(channels=[
        {"id": "alpha", "enabled": True, "input": {"adapter": "command_folder", "path": "/tmp/x"}}
    ]))
    c.check("config.http_api_ausente_nao_exibido", "http_api" not in d2, str(d2.get("http_api")))



# ---------------------------------------------------------------- ambiente real

def abrir_perm(path, pasta=False):
    if WIN:
        spec = "(OI)(CI)(RX)" if pasta else "(R)"
        r = rodar(["icacls", path, "/grant", "*S-1-1-0:" + spec], timeout=15)
        return r.returncode == 0
    os.chmod(path, 0o755 if pasta else 0o644)
    return True


def inserir_token(db, nome, valor, issuer, escopo):
    os.umask(0o077)
    con = sqlite3.connect(db, timeout=10.0)
    try:
        con.execute(
            "INSERT OR REPLACE INTO tokens(nome, valor, escopo, emitido_em, expira_em, sessao_id, issuer, criado_em, atualizado_em) "
            "VALUES(?,?,?,?,?,?,?,?,?)", (nome, valor, escopo, 1, 10**15, "", issuer, 1, 1))
        con.commit()
    finally:
        con.close()
    if not WIN:
        for suf in ("", "-wal", "-shm", "-journal"):
            q = db + suf
            if os.path.exists(q):
                os.chmod(q, 0o600)


def preparar_ambiente(nome, port_t3, http_port, canais_fn, segredos, http_api=True, mcp_tok=None, op_tok=None, limits=None):
    w = os.path.join(WORK, nome)
    shutil.rmtree(w, ignore_errors=True)
    os.makedirs(w, exist_ok=True)
    root = os.path.join(w, "raiz")
    home = os.path.join(w, "home")
    tmp = os.path.join(w, "tmp")
    for d in (root, home, tmp):
        prep_dir(d)
    prep_dir(os.path.join(root, "secrets"))
    cli = plain(os.path.join(w, "cli-nao-usado"))
    canais = canais_fn(root) if callable(canais_fn) else canais_fn
    cfg = config_base(port=port_t3, cli_path=cli, channels=canais,
                      http_api=({"port": http_port} if http_api else "omit"), limits=limits)
    write_config(root, cfg)
    for rel, val in segredos.items():
        write_secret(root, rel, val, "seg")
    r = rodar([APP, "create", plain(root)], timeout=30)
    if r.returncode != 0 or "CREATE_OK" not in (r.stdout or ""):
        raise RuntimeError(f"create falhou: {r.returncode} {r.stdout!r} {r.stderr!r}")
    db = os.path.join(root, "ponte.sqlite")
    issuer = f"http://127.0.0.1:{port_t3}"
    mt = mcp_tok or ("mcp-httpapi-" + hashlib.sha256((nome + "m").encode()).hexdigest()[:16])
    ot = op_tok or ("op-httpapi-" + hashlib.sha256((nome + "o").encode()).hexdigest()[:16])
    inserir_token(db, "mcp-read", mt, issuer, "orchestration:read")
    inserir_token(db, "t3-operate", ot, issuer, "orchestration:read orchestration:operate")
    return {"w": w, "root": root, "home": home, "tmp": tmp, "db": db,
            "log": os.path.join(w, "daemon.log"), "mcp_tok": mt, "op_tok": ot,
            "port": http_port, "t3port": port_t3}


def iniciar_daemon(sc, log_path=None, extra=()):
    lp = log_path or sc["log"]
    f = open(lp, "w", encoding="utf-8")
    args = [APP, "run", plain(sc["root"]), "--home", plain(sc["home"]),
            "--t3-home", plain(sc["home"]), "--tmp", plain(sc["tmp"]), "--name", "http-api-test"]
    if extra:
        args += list(extra)
    kw = dict(stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    if WIN:
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen(args, **kw)
    p._log = f
    p._log_path = lp
    try:
        with open(os.path.join(sc["w"], "daemon.pid"), "w") as pf:
            pf.write(str(p.pid))
    except OSError:
        pass
    return p


def parar_daemon(p, timeout=6.0):
    if p is None:
        return None, 9.0
    t0 = time.time()
    if p.poll() is None:
        try:
            if WIN:
                p.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                p.send_signal(signal.SIGTERM)
        except OSError:
            pass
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


def matar_daemon(p):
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


def esperar_run_ok(sc, want, timeout=15.0):
    def chk():
        txt = ler(sc["log"])
        for ln in txt.splitlines():
            if ln.startswith("RUN_OK ") and all(x in ln for x in want):
                return ln
        return None
    return wait_until(chk, timeout) or ""


def porta_aberta(port, timeout=0.3):
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def porta_livre(port):
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def enderecos_listen(port):
    out = set()
    if WIN:
        r = rodar(["netstat", "-ano", "-p", "tcp"], timeout=20)
        for ln in (r.stdout or "").splitlines():
            parts = ln.split()
            if len(parts) >= 4 and parts[0] == "TCP" and parts[3].startswith("LISTEN"):
                local = parts[1]
                try:
                    host, p = local.rsplit(":", 1)
                except ValueError:
                    continue
                if p == str(port):
                    out.add(host.strip("[]"))
        return out
    if sys.platform.startswith("linux"):
        for fn, v6 in (("/proc/net/tcp", False), ("/proc/net/tcp6", True)):
            try:
                linhas = open(fn, encoding="ascii", errors="replace").read().splitlines()
            except OSError:
                continue
            for ln in linhas[1:]:
                parts = ln.split()
                if len(parts) < 4 or parts[3] != "0A":
                    continue
                try:
                    addr, ph = parts[1].split(":")
                    if int(ph, 16) != port:
                        continue
                    if v6:
                        out.add("v6:" + addr)
                    else:
                        raw = bytes.fromhex(addr)[::-1]
                        out.add(".".join(str(x) for x in raw))
                except Exception:
                    pass
        return out
    r = rodar(["lsof", "-nP", "-iTCP:%d" % port, "-sTCP:LISTEN", "-F", "n"], timeout=20)
    for ln in (r.stdout or "").splitlines():
        if ln.startswith("n") and ":" in ln:
            host, p = ln[1:].rsplit(":", 1)
            if p == str(port):
                out.add(host.strip("[]"))
    return out


def parte_startup(c):
    # bloco http_api sem canal usando http_api: nenhuma porta abre
    sc = preparar_ambiente("sem_canal", free_port(), free_port(),
                           lambda root: [{"id": "alpha", "enabled": True, "input": {
                               "adapter": "command_folder", "path": plain(os.path.join(root, "cmds"))}}],
                           {})
    prep_dir(os.path.join(sc["root"], "cmds"))
    p = None
    try:
        p = iniciar_daemon(sc)
        ok = esperar_run_ok(sc, ["http_api=0"])
        c.check("startup.sem_canal_http_api_nao_abre_porta",
                bool(ok) and not porta_aberta(sc["port"]), ler(sc["log"])[-300:])
        rc, dt = parar_daemon(p); p = None
        c.check("startup.parada_limpa", rc == 0 and "SHUTDOWN_OK" in ler(sc["log"]) and dt < 5.0,
                f"rc={rc} dt={dt:.2f}")
    finally:
        if p is not None:
            matar_daemon(p)

    # canal valido http_api: sobe, escuta so em 127.0.0.1 e solta a porta no encerramento
    ch = [{"id": "alpha", "enabled": True, "authenticator": False, "input": {"adapter": "http_api"}}]
    sec = "s" * 40 + "A1"
    SECRETS.append(sec)
    sc = preparar_ambiente("ok", free_port(), free_port(), ch, {"secrets/alpha.input": sec})
    p = None
    try:
        p = iniciar_daemon(sc)
        ok = esperar_run_ok(sc, ["http_api=1", "channels=1"])
        c.check("startup.canal_http_api_sobe", bool(ok) and porta_aberta(sc["port"]), ler(sc["log"])[-300:])
        # a porta so escuta em 127.0.0.1 (nem 0.0.0.0 nem IPv6)
        end = enderecos_listen(sc["port"])
        c.check("startup.so_escuta_127_0_0_1", end == {"127.0.0.1"}, f"listen={sorted(end)}")
        c.check("startup.log_sem_segredo", sec not in ler(sc["log"]), "")
        rc, dt = parar_daemon(p); p = None
        c.check("startup.parada_limpa_solta_porta",
                rc == 0 and "SHUTDOWN_OK" in ler(sc["log"]) and dt < 5.0 and porta_livre(sc["port"]),
                f"rc={rc} dt={dt:.2f} livre={porta_livre(sc['port'])}")
    finally:
        if p is not None:
            matar_daemon(p)

    def falha_inicio(nome, canais, segredos, pre=None):
        sc = preparar_ambiente(nome, free_port(), free_port(), canais, segredos)
        if pre:
            pre(sc)
        p = None
        try:
            p = iniciar_daemon(sc)
            try:
                p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                p.kill(); p.wait(timeout=3)
            txt = ler(sc["log"])
            return p.returncode, txt, sc
        finally:
            if p is not None:
                try:
                    p._log.close()
                except Exception:
                    pass

    ch2 = [{"id": "beta", "enabled": True, "authenticator": False, "input": {"adapter": "http_api"}}]
    rc, txt, sc = falha_inicio("sem_segredo", ch2, {})
    c.check("startup.segredo_ausente_impede_partida",
            rc != 0 and "RUN_OK" not in txt and "http_api" in txt and "beta" in txt
            and ("ausente" in txt or "missing" in txt or "secret" in txt),
            txt[-300:])
    c.check("startup.segredo_ausente_nao_abre_porta", not porta_aberta(sc["port"]), "")

    curto = "curto123"
    SECRETS.append(curto)
    rc, txt, sc = falha_inicio("segredo_curto", ch2, {"secrets/beta.input": curto})
    c.check("startup.segredo_curto_impede_partida",
            rc != 0 and "RUN_OK" not in txt and ("curto" in txt or "32" in txt) and "beta" in txt
            and curto not in txt, txt[-300:])

    invalido = "a" * 20 + " " + "b" * 20
    SECRETS.append(invalido)
    rc, txt, sc = falha_inicio("segredo_invalido", ch2, {"secrets/beta.input": invalido})
    c.check("startup.segredo_invalido_impede_partida",
            rc != 0 and "RUN_OK" not in txt and ("invalido" in txt or "invalid" in txt) and "beta" in txt
            and invalido not in txt, txt[-300:])

    igual = "z" * 36 + "DUP"
    SECRETS.append(igual)
    ch_dup = [{"id": "beta", "enabled": True, "authenticator": False, "input": {"adapter": "http_api"}},
              {"id": "gamma", "enabled": True, "authenticator": False, "input": {"adapter": "http_api"}}]
    rc, txt, sc = falha_inicio("segredo_repetido", ch_dup,
                               {"secrets/beta.input": igual, "secrets/gamma.input": igual + "\n"})
    c.check("startup.segredo_igual_outro_canal_impede_partida",
            rc != 0 and "RUN_OK" not in txt and ("igual" in txt or "repet" in txt or "duplic" in txt)
            and "beta" in txt and "gamma" in txt and igual not in txt, txt[-300:])

    bom = "b" * 40 + "PERM"
    SECRETS.append(bom)
    def abrir(sc):
        abrir_perm(os.path.join(sc["root"], "secrets", "beta.input"))
    rc, txt, sc = falha_inicio("segredo_inseguro", ch2, {"secrets/beta.input": bom}, pre=abrir)
    c.check("startup.segredo_permissao_aberta_impede_partida",
            rc != 0 and "RUN_OK" not in txt and ("unsafe" in txt or "inseguro" in txt or "permiss" in txt)
            and "beta" in txt and bom not in txt, txt[-300:])

    # porta ocupada: nao sobe e diz o motivo
    ocup = free_port()
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", ocup))
    srv.listen(5)
    boa = "p" * 40 + "PORT"
    SECRETS.append(boa)
    sc = preparar_ambiente("porta_ocupada", free_port(), ocup, ch2, {"secrets/beta.input": boa})
    p = None
    try:
        p = iniciar_daemon(sc)
        try:
            p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            p.kill(); p.wait(timeout=3)
        txt = ler(sc["log"])
        c.check("startup.porta_ocupada_nao_sobe_diz_motivo",
                p.returncode != 0 and "RUN_OK" not in txt and "http_api_port" in txt
                and str(ocup) in txt and ("ocupada" in txt or "indisponivel" in txt),
                txt[-300:])
    finally:
        if p is not None:
            try: p._log.close()
            except Exception: pass
        srv.close()


# ---------------------------------------------------------------- HTTP cru e fakes

FakeT3Base = FakeT3Base


class PortMux:
    """Encaminha conexoes do T3 falso para o FakeMcp (HTTP) ou FakeT3 (WebSocket) na mesma porta."""
    def __init__(self, mcp_port, ws_port):
        self.mcp_port = mcp_port
        self.ws_port = ws_port
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.sock.listen(128)
        self.sock.settimeout(0.2)
        self.parar_flag = False
        self.t = threading.Thread(target=self._accept, daemon=True)
        self.t.start()

    def _accept(self):
        while not self.parar_flag:
            try:
                c, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._conn, args=(c,), daemon=True).start()

    def _conn(self, c):
        try:
            c.settimeout(10.0)
            data = b""
            while b"\r\n\r\n" not in data and len(data) < 65536:
                d = c.recv(4096)
                if not d:
                    break
                data += d
            dest = self.ws_port if b"upgrade: websocket" in data.lower() else self.mcp_port
            u = socket.create_connection(("127.0.0.1", dest), timeout=5.0)
            if data:
                u.sendall(data)
            def pump(a, b):
                try:
                    while True:
                        d = a.recv(4096)
                        if not d:
                            break
                        b.sendall(d)
                except OSError:
                    pass
                finally:
                    try: b.shutdown(socket.SHUT_WR)
                    except OSError: pass
            t1 = threading.Thread(target=pump, args=(c, u), daemon=True)
            t2 = threading.Thread(target=pump, args=(u, c), daemon=True)
            t1.start(); t2.start()
            t1.join(); t2.join()
            try: u.close()
            except OSError: pass
        except OSError:
            pass
        finally:
            try: c.close()
            except OSError: pass

    def stop(self):
        self.parar_flag = True
        try: self.sock.close()
        except OSError: pass
        try: self.t.join(timeout=2)
        except Exception: pass


class SlowT3(FakeT3Base):
    def __init__(self, port):
        super().__init__(port)
        self.slow_threads = set()
        self.slow_started = []
        self.slow_s = 1.2

    def _handle_projection(self, conn, req_id, pl):
        tid = (pl or {}).get("threadId", "")
        if tid in self.slow_threads:
            with self.lock:
                self.slow_started.append(tid)
            time.sleep(self.slow_s)
        return super()._handle_projection(conn, req_id, pl)


def b32_encode(data):
    alpha = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    out = []
    for i in range(0, len(data), 5):
        chunk = data[i:i + 5]
        val = 0
        for j, b in enumerate(chunk):
            val |= b << (32 - 8 * j)
        bits = len(chunk) * 8
        chars = (bits + 4) // 5
        for k in range(8):
            out.append(alpha[(val >> (35 - 5 * k)) & 31] if k < chars else "=")
    return "".join(out)


def b32_decode(s):
    alpha = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    s = s.strip()
    val = 0
    bits = 0
    out = bytearray()
    for ch in s:
        if ch == "=":
            break
        val = (val << 5) | alpha.index(ch)
        bits += 5
        if bits >= 8:
            bits -= 8
            out.append((val >> bits) & 0xFF)
    return bytes(out)


def totp_code(secret_b32, ts):
    step = int(ts) // 30
    mac = hmac.new(b32_decode(secret_b32), struct.pack(">Q", step), hashlib.sha1).digest()
    off = mac[19] & 0x0F
    val = struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF
    return str(val % 1000000).zfill(6)


def fresh_time():
    now = time.time()
    if 30 - (now % 30) < 4.0:
        time.sleep(30 - (now % 30) + 0.2)
        now = time.time()
    return now


def ref_for(channel, rid):
    return "r_" + hashlib.sha256(("ref:" + channel + ":" + rid).encode()).hexdigest()[:8]


def db_connect(db):
    return sqlite3.connect(db, timeout=10.0)


def chmod_privados_db(db):
    if WIN:
        return
    for suf in ("", "-wal", "-shm", "-journal"):
        p = db + suf
        if os.path.exists(p):
            os.chmod(p, 0o600)


def seed_request(db, rid, thread, channels, *, expirada=False, estado="aberto", entregue=True):
    now_ms = int(time.time() * 1000)
    fact_id = "request.opened:" + rid
    valida_ate = now_ms - 1000 if expirada else now_ms + 600_000
    con = db_connect(db)
    try:
        con.execute("INSERT OR REPLACE INTO facts(id, tipo, criado_em) VALUES(?, 'request.opened', ?)", (fact_id, now_ms))
        for channel in channels:
            con.execute("INSERT OR IGNORE INTO channels(canal, ativo, pausado) VALUES(?, 1, 0)", (channel,))
            if entregue:
                con.execute(
                    "INSERT OR REPLACE INTO outbox(canal, fato_id, payload, tentativas, proxima_tentativa, estado, criado_em, entregue_em) "
                    "VALUES(?, ?, '', 1, ?, 'entregue', ?, ?)", (channel, fact_id, now_ms, now_ms, now_ms))
        con.execute(
            "INSERT OR REPLACE INTO requests(id, thread, fato_id, estado, canal_vencedor, decisao, command_id, decidido_em, criado_em, expira_em, encerrado_em, decisao_final, origem_final) "
            "VALUES(?, ?, ?, ?, NULL, NULL, NULL, NULL, ?, ?, NULL, NULL, NULL)",
            (rid, thread, fact_id, estado, now_ms, valida_ate))
        for channel in channels:
            con.execute(
                "INSERT OR REPLACE INTO refs(canal, hash, pedido_id, valida_ate, usado_em) VALUES(?, ?, ?, ?, NULL)",
                (channel, hashlib.sha256(ref_for(channel, rid).encode()).hexdigest(), rid, valida_ate))
        con.commit()
    finally:
        con.close()
    chmod_privados_db(db)


def fake_approval(srv, rid, thread=None, status="pending", decision=None, title=None):
    item = {"type": "approval_request", "requestId": rid, "prompt": "Rodar " + rid,
            "options": [{"decision": "accept", "label": "Aprovar"},
                        {"decision": "decline", "label": "Negar"}]}
    return srv.add_request(rid, thread or ("th-" + rid), title or ("T " + rid), "command",
                           item=item, status=status, decision=decision)


def fake_question(srv, rid, thread=None, status="pending", decision=None, answers=None, title=None):
    item = {"type": "user_input_request", "requestId": rid,
            "questions": [{"id": "cor", "header": "Cor", "question": "Qual cor?",
                           "options": [{"label": "Azul", "description": "fria", "value": "blue"}],
                           "allowCustomAnswer": False}]}
    return srv.add_request(rid, thread or ("th-" + rid), title or ("Q " + rid), "user_input",
                           item=item, status=status, decision=decision, answers=answers)


def db_query(db, sql, params=()):
    con = db_connect(db)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def totp_state(db, channel):
    rows = db_query(db, "SELECT ultimo_passo, falhas, bloqueado_ate FROM totp_state WHERE canal=?", (channel,))
    if not rows:
        return (-1, 0, 0)
    return (int(rows[0][0]), int(rows[0][1]), int(rows[0][2]))


class Resp:
    def __init__(self, status, headers, body, line, raw=b""):
        self.status = status
        self.headers = headers
        self.body = body
        self.line = line
        self.raw = raw

    def json(self):
        return json.loads(self.body.decode("utf-8"))

    def text(self):
        return self.body.decode("utf-8", "replace")


def ler_resposta(sock, timeout=5.0, no_body=False):
    sock.settimeout(timeout)
    buf = b""
    while b"\r\n\r\n" not in buf:
        try:
            d = sock.recv(4096)
        except socket.timeout:
            return Resp(None, {}, b"", "", buf)
        if not d:
            return Resp(None, {}, b"", "", buf)
        buf += d
    head, rest = buf.split(b"\r\n\r\n", 1)
    lines = head.split(b"\r\n")
    try:
        status = int(lines[0].split()[1])
    except Exception:
        status = None
    headers = {}
    for ln in lines[1:]:
        if b":" in ln:
            k, v = ln.split(b":", 1)
            headers[k.decode("latin1").strip().lower()] = v.decode("latin1").strip()
    cl = int(headers.get("content-length", "0") or 0)
    raw = head + b"\r\n\r\n" + rest
    if no_body or cl == 0:
        return Resp(status, headers, b"", lines[0].decode("latin1", "replace"), raw)
    while len(rest) < cl:
        try:
            d = sock.recv(4096)
        except socket.timeout:
            break
        if not d:
            break
        rest += d
    body = rest[:cl]
    return Resp(status, headers, body, lines[0].decode("latin1", "replace"), head + b"\r\n\r\n" + body)


def raw_exchange(port, raw, timeout=5.0, no_body=False):
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect(("127.0.0.1", port))
        s.sendall(raw)
        return ler_resposta(s, timeout, no_body=no_body)
    finally:
        try:
            s.close()
        except OSError:
            pass


def make_req(port, method="POST", path="/v1/commands", host="auto", headers=None, body=b"",
             version="HTTP/1.1", close=True, add_cl=True):
    hdrs = list(headers or [])
    lines = [f"{method} {path} {version}"]
    if host == "auto":
        lines.append(f"Host: 127.0.0.1:{port}")
    elif host is not None:
        lines.append(f"Host: {host}")
    has_cl = any(k.lower() in ("content-length", "transfer-encoding") for k, _ in hdrs)
    for k, v in hdrs:
        lines.append(f"{k}: {v}")
    if add_cl and not has_cl and body is not None:
        lines.append(f"Content-Length: {len(body)}")
    if close and not any(k.lower() == "connection" for k, _ in hdrs):
        lines.append("Connection: close")
    data = ("\r\n".join(lines) + "\r\n\r\n").encode("latin1")
    if isinstance(body, str):
        body = body.encode("utf-8")
    if body:
        data += body
    return data


def req_json(port, token, obj, headers=None, raw_body=None, path="/v1/commands", method="POST", host="auto", timeout=10.0):
    hdrs = [("Authorization", "Bearer " + token), ("Content-Type", "application/json")]
    if headers:
        hdrs = list(headers)
    body = raw_body if raw_body is not None else json.dumps(obj, ensure_ascii=False).encode("utf-8")
    raw = make_req(port, method=method, path=path, host=host, headers=hdrs, body=body)
    return raw_exchange(port, raw, timeout=timeout)


def erro_gateway(c, label, resp, status, code):
    j = None
    try:
        j = resp.json()
    except Exception:
        pass
    ok = (resp.status == status and isinstance(j, dict) and set(j.keys()) == {"ok", "error"}
          and j.get("ok") is False and isinstance(j.get("error"), dict)
          and set(j["error"].keys()) == {"code", "message"} and j["error"].get("code") == code)
    return c.check(label, ok, f"status={resp.status} body={resp.text()[:200]!r}")


def erro_protocolo(c, label, resp, status, code=None):
    j = None
    try:
        j = resp.json()
    except Exception:
        pass
    ok = (resp.status == status and isinstance(j, dict) and j.get("ok") is False
          and isinstance(j.get("error"), dict) and isinstance(j["error"].get("code"), str)
          and isinstance(j["error"].get("message"), str)
          and (code is None or j["error"].get("code") == code))
    return c.check(label, ok, f"status={resp.status} body={resp.text()[:200]!r}")


class Env:
    def __init__(self, nome, canais_fn, segredos, http_port=None, http_api=True,
                 t3_class=FakeT3Base, mcp_threads=None, limits=None):
        self.nome = nome
        self.mcp_tok = "mcp-" + hashlib.sha256((nome + "m").encode()).hexdigest()[:24]
        self.op_tok = "op-" + hashlib.sha256((nome + "o").encode()).hexdigest()[:24]
        self.http_port = http_port if http_port is not None else free_port()
        self.mcp = FakeMcp(self.mcp_tok, mcp_threads if mcp_threads is not None else [
            {"threadId": "t01", "title": "Alpha Protocol", "status": "idle",
             "latestRunId": "run-1", "waitingForInput": False, "updatedAt": "2026-12-27T12:00:00Z"}
        ])
        self.t3 = t3_class(0)
        self.mux = PortMux(self.mcp.port, self.t3.port)
        self.sc = preparar_ambiente(nome, self.mux.port, self.http_port, canais_fn, segredos,
                                    http_api=http_api, mcp_tok=self.mcp_tok, op_tok=self.op_tok,
                                    limits=limits)
        self.p = None
        self.resp_posturas = []

    def start(self, extra=()):
        self.p = iniciar_daemon(self.sc, extra=extra)
        ok = esperar_run_ok(self.sc, ["http_api=1" if True else "http_api=0"])
        return bool(ok), ler(self.sc["log"])

    def stop(self):
        if self.p is not None:
            rc, dt = parar_daemon(self.p)
            self.p = None
            return rc, dt
        return None, 0.0

    def close(self):
        if self.p is not None:
            matar_daemon(self.p)
            self.p = None
        try: self.mux.stop()
        except Exception: pass
        try: self.t3.stop()
        except Exception: pass
        try: self.mcp.parar_servidor()
        except Exception: pass


def canais_principais(root):
    cmds = os.path.join(root, "cmds")
    prep_dir(cmds)
    for sub in ("alpha_folder", "beta_folder"):
        prep_dir(os.path.join(cmds, sub))
    return [
        {"id": "alpha_http", "enabled": True, "level": "important", "authenticator": False,
         "input": {"adapter": "http_api"}},
        {"id": "alpha_folder", "enabled": True, "level": "important", "authenticator": False,
         "input": {"adapter": "command_folder", "path": plain(os.path.join(cmds, "alpha_folder"))}},
        {"id": "beta_http", "enabled": True, "level": "important", "authenticator": True,
         "input": {"adapter": "http_api"}},
        {"id": "beta_folder", "enabled": True, "level": "important", "authenticator": True,
         "input": {"adapter": "command_folder", "path": plain(os.path.join(cmds, "beta_folder"))}},
    ]


def esperar_outbox(root, folder_ch, req_id, timeout=20.0):
    out = os.path.join(root, "cmds", folder_ch, "outbox", req_id + ".json")
    if not wait_until(lambda: os.path.exists(out), timeout):
        return None
    for _ in range(40):
        try:
            return json.loads(open(out, encoding="utf-8").read())
        except Exception:
            time.sleep(0.03)
    return None


def pedido_folder(root, folder_ch, req_id, raw, timeout=20.0):
    inbox = os.path.join(root, "cmds", folder_ch, "inbox")
    os.makedirs(inbox, exist_ok=True)
    tmp = os.path.join(inbox, ".tmp-" + req_id)
    path = os.path.join(inbox, req_id + ".json")
    data = raw if isinstance(raw, bytes) else raw.encode("utf-8")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    if not WIN:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return esperar_outbox(root, folder_ch, req_id, timeout)


ALPHA_H = "h" * 36 + "AH1"
ALPHA_F = "f" * 36 + "AF1"
BETA_H = "b" * 36 + "BH1"
BETA_F = "e" * 36 + "BF1"
TOTP_BETA_H_RAW = bytes(((i * 7 + 3) % 256) for i in range(20))
TOTP_BETA_F_RAW = bytes(((i * 11 + 5) % 256) for i in range(20))
TOTP_BETA_H = b32_encode(TOTP_BETA_H_RAW)
TOTP_BETA_F = b32_encode(TOTP_BETA_F_RAW)
LIMITS_HTTP = {"command_request_bytes": 1024, "command_output_bytes": 200000,
               "webhook_body_bytes": 1048576, "request_timeout_s": 600}


def mcp_cont(env):
    with env.mcp.lock:
        return len(env.mcp.requests)


def semear_env(env):
    """Adiciona pedidos no FakeT3 e no store antes de subir o daemon."""
    t3 = env.t3
    db = env.sc["db"]
    fake_approval(t3, "p1", thread="th-p1")
    seed_request(db, "p1", "th-p1", ["alpha_http", "alpha_folder"])
    for rid, ch in (("a_http", "alpha_http"), ("a_folder", "alpha_folder")):
        fake_approval(t3, rid, thread="th-" + rid)
        seed_request(db, rid, "th-" + rid, [ch])
    for rid, ch in (("q_http", "alpha_http"), ("q_folder", "alpha_folder")):
        fake_question(t3, rid, thread="th-" + rid)
        seed_request(db, rid, "th-" + rid, [ch])
    for rid, ch in (("b_http", "beta_http"), ("b_folder", "beta_folder"), ("b_bad", "beta_http")):
        fake_approval(t3, rid, thread="th-" + rid)
        seed_request(db, rid, "th-" + rid, [ch])
    fake_approval(t3, "race1", thread="th-race1")
    seed_request(db, "race1", "th-race1", ["alpha_http", "alpha_folder"])
    for nome in ("slow_bg", "slow_disc", "slow1", "slow2", "slow3", "slow4", "slow5"):
        fake_approval(t3, nome, thread="th-" + nome)
        seed_request(db, nome, "th-" + nome, ["alpha_http"])


def parte_hostil(c):
    canais = canais_principais
    segredos = {
        "secrets/alpha_http.input": ALPHA_H,
        "secrets/beta_http.input": BETA_H,
        "secrets/alpha_folder.input": ALPHA_F,
        "secrets/beta_http.totp": TOTP_BETA_H + "\n",
        "secrets/beta_folder.totp": TOTP_BETA_F + "\n",
    }
    env = Env("hostil", canais, segredos, t3_class=SlowT3, limits=LIMITS_HTTP)
    try:
        semear_env(env)
        ok, txt = env.start()
        c.check("hostil.daemon_sobe", ok, txt[-400:])
        if not ok:
            return
        port = env.http_port
        st = lambda i: {"id": i, "type": "t3.status"}
        base_obj = st("ok1")

        # chamada valida com Host 127.0.0.1 e localhost
        r = req_json(port, ALPHA_H, base_obj)
        c.check("http.valida_127_ok", r.status == 200 and r.json().get("ok") is True, r.text()[:200])
        raw = make_req(port, host=f"localhost:{port}",
                       headers=[("Authorization", "Bearer " + ALPHA_H), ("Content-Type", "application/json")],
                       body=json.dumps(st("ok2")).encode())
        r2 = raw_exchange(port, raw)
        c.check("http.valida_localhost_ok", r2.status == 200 and r2.json().get("ok") is True, r2.text()[:200])

        # Host errado (DNS rebinding) e ausente
        for tag, hostv in [("dns_rebinding", "evil.example:%d" % port),
                           ("porta_errada", "127.0.0.1:%d" % (port + 1)),
                           ("sem_porta", "localhost"), ("so_ip", "127.0.0.1"),
                           ("sufixo", "localhost.evil:%d" % port)]:
            r = req_json(port, ALPHA_H, st("h-" + tag), host=hostv)
            erro_gateway(c, "http.host_errado_" + tag, r, 403, "forbidden_host")
        r = raw_exchange(port, make_req(port, host=None, version="HTTP/1.0",
                                        headers=[("Authorization", "Bearer " + ALPHA_H), ("Content-Type", "application/json")],
                                        body=json.dumps(st("h-semhost")).encode()))
        erro_gateway(c, "http.host_ausente_http10_403", r, 403, "forbidden_host")

        # Origin (inclusive null e vazio)
        for tag, oval in [("evil", "http://evil.example"), ("null", "null"), ("vazio", "")]:
            r = req_json(port, ALPHA_H, st("o-" + tag), headers=[
                ("Authorization", "Bearer " + ALPHA_H), ("Content-Type", "application/json"), ("Origin", oval)])
            erro_gateway(c, "http.origin_" + tag, r, 403, "forbidden_origin")

        # ordem: Host antes de Origin/path/metodo; Origin antes de path
        r = raw_exchange(port, make_req(port, host=f"evil.example:{port}", path="/outro",
                                        headers=[("Origin", "null")], body=b"x"))
        erro_gateway(c, "http.ordem_host_antes_origin_path", r, 403, "forbidden_host")
        r = req_json(port, ALPHA_H, st("o-path"), headers=[
            ("Authorization", "Bearer " + ALPHA_H), ("Content-Type", "application/json"), ("Origin", "null")],
            path="/outro")
        erro_gateway(c, "http.ordem_origin_antes_path", r, 403, "forbidden_origin")

        # caminho desconhecido 404 (POST e GET), metodo 405 inclusive OPTIONS sem CORS
        r = req_json(port, ALPHA_H, st("p1"), path="/v1/outro")
        erro_gateway(c, "http.path_desconhecido_404", r, 404, "not_found")
        r = raw_exchange(port, make_req(port, method="GET", path="/v2/commands",
                                        headers=[("Authorization", "Bearer " + ALPHA_H)]))
        erro_gateway(c, "http.path_desconhecido_get_404", r, 404, "not_found")
        for method in ("GET", "PUT", "DELETE", "PATCH", "OPTIONS"):
            raw = make_req(port, method=method,
                           headers=[("Authorization", "Bearer " + ALPHA_H),
                                    ("Content-Type", "application/json")],
                           body=json.dumps(st("m-" + method)).encode())
            r = raw_exchange(port, raw)
            erro_gateway(c, "http.metodo_" + method + "_405", r, 405, "method_not_allowed")
            cors = [k for k in r.headers if k.startswith("access-control-")]
            c.check("http.metodo_" + method + "_sem_cors", len(cors) == 0, f"headers={r.headers}")
        raw = make_req(port, method="HEAD",
                       headers=[("Authorization", "Bearer " + ALPHA_H),
                                ("Content-Type", "application/json")], body=b"")
        r = raw_exchange(port, raw, no_body=True)
        c.check("http.metodo_HEAD_405", r.status == 405, f"status={r.status}")
        # OPTIONS com Origin: Origin vence metodo (403)
        raw = make_req(port, method="OPTIONS", headers=[("Origin", "null")])
        r = raw_exchange(port, raw)
        erro_gateway(c, "http.ordem_origin_antes_metodo", r, 403, "forbidden_origin")

        # Bearer ausente/errado/outro canal sem http_api
        r = raw_exchange(port, make_req(port, headers=[("Content-Type", "application/json")],
                                        body=json.dumps(st("b0")).encode()))
        erro_gateway(c, "http.sem_bearer_401", r, 401, "unauthorized")
        for tag, auth in [("basico", "Basic xyz"), ("vazio", "Bearer "),
                          ("errado", "Bearer " + ("x" * 40)),
                          ("outro_canal", "Bearer " + ALPHA_F),
                          ("espaco", "Bearer  " + ALPHA_H)]:
            r = raw_exchange(port, make_req(port, headers=[("Authorization", auth),
                                                           ("Content-Type", "application/json")],
                                            body=json.dumps(st("b-" + tag)).encode()))
            erro_gateway(c, "http.bearer_" + tag + "_401", r, 401, "unauthorized")

        # Content-Type
        for tag, ct in [("ausente", None), ("texto", "text/plain"),
                        ("charset_ruim", "application/json; charset=iso-8859-1"),
                        ("outro", "application/vnd.api+json")]:
            hdrs = [("Authorization", "Bearer " + ALPHA_H)]
            if ct is not None:
                hdrs.append(("Content-Type", ct))
            r = raw_exchange(port, make_req(port, headers=hdrs, body=json.dumps(st("c-" + tag)).encode()))
            erro_gateway(c, "http.content_type_" + tag + "_415", r, 415, "unsupported_media_type")
        for tag, ct in [("utf8", "application/json; charset=utf-8"),
                        ("utf8_upper", "application/json;charset=UTF-8"),
                        ("quoted", 'application/json; charset="utf-8"')]:
            r = req_json(port, ALPHA_H, st("ct-" + tag), headers=[
                ("Authorization", "Bearer " + ALPHA_H), ("Content-Type", ct)])
            c.check("http.content_type_" + tag + "_ok", r.status == 200 and r.json().get("ok") is True,
                    f"status={r.status} body={r.text()[:120]}")

        # cabecalhos duplicados
        body = json.dumps(st("dup-auth")).encode()
        r = raw_exchange(port, make_req(port, headers=[
            ("Authorization", "Bearer " + ALPHA_H),
            ("Authorization", "Bearer " + ALPHA_H),
            ("Content-Type", "application/json")], body=body))
        erro_gateway(c, "http.duplicado_authorization_400", r, 400, "invalid_request")
        r = raw_exchange(port, make_req(port, headers=[
            ("Authorization", "Bearer " + ALPHA_H),
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(body))), ("Content-Length", str(len(body)))], body=body, add_cl=False))
        erro_gateway(c, "http.duplicado_content_length_igual_400", r, 400, "invalid_request")
        # duplicados rejeitados pelo parser (sem corpo JSON garantido pelo pkg http)
        r = raw_exchange(port, make_req(port, headers=[
            ("Host", f"127.0.0.1:{port}"),
            ("Authorization", "Bearer " + ALPHA_H),
            ("Content-Type", "application/json")], body=body))
        c.check("http.duplicado_host_recusado", r.status == 400,
                f"status={r.status} body={r.text()[:80]!r}")
        r = raw_exchange(port, make_req(port, headers=[
            ("Authorization", "Bearer " + ALPHA_H),
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(body))), ("Content-Length", str(len(body) + 1))], body=body, add_cl=False))
        c.check("http.duplicado_content_length_diferente_recusado", r.status == 400,
                f"status={r.status} body={r.text()[:80]!r}")
        # CL + Transfer-Encoding e chunked
        r = raw_exchange(port, make_req(port, headers=[
            ("Authorization", "Bearer " + ALPHA_H),
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(body))),
            ("Transfer-Encoding", "chunked")], body=body, add_cl=False))
        c.check("http.cl_mais_te_recusado", r.status in (400, 501),
                f"status={r.status} body={r.text()[:80]!r}")
        chunked = (make_req(port, headers=[
            ("Authorization", "Bearer " + ALPHA_H),
            ("Content-Type", "application/json"),
            ("Transfer-Encoding", "chunked")], body=b"", add_cl=False)).replace(b"\r\n\r\n", b"\r\n\r\n") + \
            ("%x\r\n" % len(body)).encode() + body + b"\r\n0\r\n\r\n"
        r = raw_exchange(port, chunked)
        erro_gateway(c, "http.chunked_recusado_antes_do_corpo", r, 400, "invalid_request")

        # tamanho: 1024 = limite (processa), 1025 = 413 antes de ler o corpo
        grande = b'{"id":"g1","type":"t3.status"}'
        pad = b" " * (1024 - len(grande))
        r = raw_exchange(port, make_req(port, headers=[
            ("Authorization", "Bearer " + ALPHA_H), ("Content-Type", "application/json")],
            body=grande + pad))
        c.check("http.corpo_no_limite_processa", r.status in (200, 400) and r.status != 413,
                f"status={r.status} body={r.text()[:120]}")
        raw_grande = ("POST /v1/commands HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n"
                      "Authorization: Bearer %s\r\nContent-Type: application/json\r\n"
                      "Content-Length: 1025\r\nConnection: close\r\n\r\n" % (port, ALPHA_H)).encode()
        t0 = time.time()
        r = raw_exchange(port, raw_grande, timeout=3)
        dt = time.time() - t0
        erro_gateway(c, "http.corpo_acima_limite_413_antes_do_corpo", r, 413, "payload_too_large")
        c.check("http.corpo_acima_limite_nao_espera_corpo", dt < 2.0, f"dt={dt:.2f}")

        # ordem: metodo antes de Bearer; Bearer antes de Content-Type; CT antes de tamanho
        r = raw_exchange(port, make_req(port, method="GET", path="/v1/commands"))
        erro_gateway(c, "http.ordem_metodo_antes_bearer", r, 405, "method_not_allowed")
        r = raw_exchange(port, make_req(port, headers=[("Content-Type", "text/plain"),
                                                       ("Content-Length", "999999")], body=b"", add_cl=False))
        erro_gateway(c, "http.ordem_bearer_antes_ct", r, 401, "unauthorized")
        r = raw_exchange(port, make_req(port, headers=[
            ("Authorization", "Bearer " + ALPHA_H), ("Content-Type", "text/plain"),
            ("Content-Length", "999999")], body=b"", add_cl=False))
        erro_gateway(c, "http.ordem_ct_antes_tamanho", r, 415, "unsupported_media_type")

        # JSON invalido / envelope invalido -> 400 com corpo de erro do protocolo
        for tag, rawb, code in [
            ("json_truncado", b'{"id":"j1"', "invalid_json"),
            ("json_nao_utf8", b'{"id":"j1","type":"t3.status","x":"\xff"}', "invalid_json"),
            ("envelope_missing_type", b'{"id":"j1"}', "invalid_request"),
            ("envelope_campo_extra", b'{"id":"j1","type":"t3.status","extra":1}', "invalid_request"),
            ("envelope_duplicado", b'{"id":"j1","id":"j2","type":"t3.status"}', "invalid_request"),
            ("envelope_id_invalido", b'{"id":"bad id","type":"t3.status"}', "invalid_request"),
            ("envelope_lista", b'[]', "invalid_request"),
        ]:
            r = raw_exchange(port, make_req(port, headers=[
                ("Authorization", "Bearer " + ALPHA_H), ("Content-Type", "application/json")], body=rawb))
            erro_protocolo(c, "http.invalido_" + tag + "_400", r, 400, code)
        # comando valido mas nao implementado/domain error -> 200 ok=false (olhar ok)
        r = req_json(port, ALPHA_H, {"id": "st1", "type": "t3.start", "project": "p", "message": "m"})
        c.check("http.processado_ok_false_200",
                r.status == 200 and r.json().get("ok") is False, f"status={r.status} body={r.text()[:160]}")

        # recusas antes do worker nao gravam registro nem executam comando
        jdir = os.path.join(env.sc["root"], "journal", "alpha_http")
        def efeito(cid):
            return {"id": cid, "type": "t3.answer", "ref": "r_00000000", "text": "x"}
        def sem_journal(cid):
            return not os.path.exists(os.path.join(jdir, cid + ".json"))
        r = req_json(port, ALPHA_H, efeito("ne-host"), host=f"evil.example:{port}")
        c.check("http.sem_efeito_host", r.status == 403 and sem_journal("ne-host"), f"status={r.status}")
        r = req_json(port, ALPHA_H, efeito("ne-origin"), headers=[
            ("Authorization", "Bearer " + ALPHA_H), ("Content-Type", "application/json"), ("Origin", "null")])
        c.check("http.sem_efeito_origin", r.status == 403 and sem_journal("ne-origin"), f"status={r.status}")
        r = raw_exchange(port, make_req(port, method="OPTIONS", headers=[
            ("Authorization", "Bearer " + ALPHA_H), ("Content-Type", "application/json")],
            body=json.dumps(efeito("ne-opt")).encode()))
        c.check("http.sem_efeito_metodo", r.status == 405 and sem_journal("ne-opt"), f"status={r.status}")
        r = raw_exchange(port, make_req(port, headers=[("Content-Type", "application/json")],
                                        body=json.dumps(efeito("ne-bearer")).encode()))
        c.check("http.sem_efeito_bearer", r.status == 401 and sem_journal("ne-bearer"), f"status={r.status}")
        r = raw_exchange(port, make_req(port, headers=[("Authorization", "Bearer " + ALPHA_H),
                                                       ("Content-Type", "text/plain")],
                                        body=json.dumps(efeito("ne-ct")).encode()))
        c.check("http.sem_efeito_ct", r.status == 415 and sem_journal("ne-ct"), f"status={r.status}")
        r = raw_exchange(port, make_req(port, headers=[
            ("Authorization", "Bearer " + ALPHA_H),
            ("Authorization", "Bearer " + ALPHA_H),
            ("Content-Type", "application/json")], body=json.dumps(efeito("ne-dupauth")).encode()))
        c.check("http.sem_efeito_dup_auth", r.status == 400 and sem_journal("ne-dupauth"), f"status={r.status}")
        chunk_ne = make_req(port, headers=[
            ("Authorization", "Bearer " + ALPHA_H), ("Content-Type", "application/json"),
            ("Transfer-Encoding", "chunked")], body=b"", add_cl=False)
        bdy_ne = json.dumps(efeito("ne-chunk")).encode()
        chunk_ne += ("%x\r\n" % len(bdy_ne)).encode() + bdy_ne + b"\r\n0\r\n\r\n"
        r = raw_exchange(port, chunk_ne)
        c.check("http.sem_efeito_chunked", r.status == 400 and sem_journal("ne-chunk"), f"status={r.status}")

        # corpo lento e cabecalho lento: outro cliente nao trava e a conexao fecha no prazo
        for tag, parcial in [("cabecalho", f"POST /v1/commands HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n".encode()),
                             ("corpo", (f"POST /v1/commands HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                                        f"Authorization: Bearer {ALPHA_H}\r\nContent-Type: application/json\r\n"
                                        f"Content-Length: 50\r\n\r\n{{\"id\":\"lento\"").encode())]:
            s = socket.socket()
            s.connect(("127.0.0.1", port))
            s.sendall(parcial)
            time.sleep(0.1)
            t0 = time.time()
            r = req_json(port, ALPHA_H, st("rapido-" + tag))
            dt = time.time() - t0
            c.check("http.cliente_lento_" + tag + "_nao_trava_outros",
                    r.status == 200 and dt < 1.5, f"status={r.status} dt={dt:.2f}")
            s.settimeout(8.0)
            data = b""
            fechou = False
            t1 = time.time()
            try:
                while True:
                    d = s.recv(4096)
                    if not d:
                        fechou = True
                        break
                    data += d
                    if len(data) > 65536:
                        break
            except (socket.timeout, OSError):
                pass
            s.close()
            c.check("http.cliente_lento_" + tag + "_fechado_no_prazo",
                    fechou and (time.time() - t1) < 7.0 and (data.startswith(b"HTTP/1.1 408") or data == b""),
                    f"fechou={fechou} dt={time.time()-t1:.2f} data={data[:60]!r}")

        # muitas conexoes: acima do maximo sao fechadas; depois de fechar, atende normal
        segurar = []
        try:
            for _ in range(16):
                s = socket.socket()
                s.settimeout(2)
                s.connect(("127.0.0.1", port))
                segurar.append(s)
            time.sleep(0.15)
            s17 = socket.socket()
            s17.settimeout(1.0)
            extra_fechada = False
            try:
                s17.connect(("127.0.0.1", port))
                d = s17.recv(16)
                extra_fechada = (d == b"")
            except (ConnectionRefusedError, ConnectionResetError, socket.timeout, OSError):
                extra_fechada = True
            finally:
                s17.close()
            c.check("http.muitas_conexoes_excedente_fechada", extra_fechada, "")
        finally:
            for s in segurar:
                try: s.close()
                except OSError: pass
        time.sleep(0.2)
        r = req_json(port, ALPHA_H, st("apos-conexoes"))
        c.check("http.apos_muitas_conexoes_atende", r.status == 200 and r.json().get("ok") is True,
                f"status={r.status}")

        # guarda respostas para varredura de segredo
        env.resp_posturas += [r.text() for r in [r2]]
    finally:
        rc, dt = env.stop()
        c.check("hostil.parada_limpa", rc == 0 and "SHUTDOWN_OK" in ler(env.sc["log"]) and dt < 5.0,
                f"rc={rc} dt={dt:.2f}")
        env.close()


def strip_result_ref(j):
    """Copia o corpo JSON normalizando o ref do resultado para comparar pasta e HTTP."""
    if not isinstance(j, dict):
        return j
    out = json.loads(json.dumps(j))
    if isinstance(out.get("result"), dict) and "ref" in out["result"]:
        out["result"]["ref"] = "<ref>"
    return out


def pending_normalizado(resp, include_ref=False):
    j = resp if isinstance(resp, dict) else None
    if j is None:
        return None
    r = j.get("result")
    if isinstance(r, list):
        out = []
        for it in r:
            if isinstance(it, dict):
                c2 = dict(it)
                if include_ref:
                    if "ref" in c2:
                        c2["ref"] = "<ref>"
                else:
                    c2.pop("ref", None)
                out.append(c2)
            else:
                out.append(it)
        j = dict(j)
        j["result"] = out
    return j


def result_sem_ref(j):
    out = json.loads(json.dumps(j))
    if isinstance(out, dict) and isinstance(out.get("result"), dict):
        out["result"]["ref"] = "<ref>"
    return out.get("result") if isinstance(out, dict) else None


def parte_comandos(c):
    canais = canais_principais
    segredos = {
        "secrets/alpha_http.input": ALPHA_H,
        "secrets/beta_http.input": BETA_H,
        "secrets/alpha_folder.input": ALPHA_F,
        "secrets/beta_http.totp": TOTP_BETA_H + "\n",
        "secrets/beta_folder.totp": TOTP_BETA_F + "\n",
    }
    env = Env("comandos", canais, segredos, t3_class=SlowT3, limits=LIMITS_HTTP)
    try:
        semear_env(env)
        ok, txt = env.start()
        c.check("comandos.daemon_sobe", ok, txt[-400:])
        if not ok:
            return
        port = env.http_port
        root = env.sc["root"]
        db = env.sc["db"]
        respostas = []

        # status igual por HTTP e por pasta
        raw_st = json.dumps({"id": "st1", "type": "t3.status"})
        rh = req_json(port, ALPHA_H, json.loads(raw_st))
        respostas.append(rh.text())
        rf = pedido_folder(root, "alpha_folder", "st1", raw_st)
        c.check("comandos.status_http_ok", rh.status == 200 and rh.json().get("ok") is True and
                rh.json().get("result", {}).get("source") == "mcp", rh.text()[:200])
        c.check("comandos.status_pasta_igual_http",
                rf is not None and rf.get("ok") is True and rf.get("result") == rh.json().get("result"),
                f"http={str(rh.json())[:160]} pasta={str(rf)[:160]}")

        # pending: canal identifica Bearer e traz ref do canal; pasta e HTTP normalizados iguais
        rh = req_json(port, ALPHA_H, {"id": "ph1", "type": "t3.pending"})
        respostas.append(rh.text())
        jh = pending_normalizado(rh.json(), include_ref=False)
        rf = pedido_folder(root, "alpha_folder", "pf1", json.dumps({"id": "pf1", "type": "t3.pending"}))
        jf = pending_normalizado(rf, include_ref=False)
        c.check("comandos.pending_http_ref_do_canal",
                rh.status == 200 and rh.json().get("ok") is True
                and any(it.get("request_id") == "p1" and it.get("ref") == ref_for("alpha_http", "p1")
                        for it in rh.json().get("result", [])), rh.text()[:200])
        c.check("comandos.pending_igual_pasta_sem_ref",
                jf is not None and jf.get("ok") is True
                and jh is not None and jh.get("result") == jf.get("result"),
                f"http={str(jh)[:200]} pasta={str(jf)[:200]}")
        rb = req_json(port, BETA_H, {"id": "pb1", "type": "t3.pending"})
        respostas.append(rb.text())
        bitems = rb.json().get("result", []) if rb.status == 200 else []
        c.check("comandos.pending_outro_canal_http_ref_do_canal",
                rb.status == 200 and rb.json().get("ok") is True
                and any(it.get("request_id") == "b_http" and it.get("ref") == ref_for("beta_http", "b_http") for it in bitems)
                and not any(it.get("request_id") == "p1" and it.get("ref") == ref_for("alpha_http", "p1") for it in bitems),
                rb.text()[:200])

        # negar aprovacao e responder pergunta: pasta e HTTP com resultados iguais (normalizado ref)
        raw_ah = json.dumps({"id": "ans-a-h", "type": "t3.answer", "ref": ref_for("alpha_http", "a_http"),
                             "decision": "deny", "user_approved": True})
        raw_af = json.dumps({"id": "ans-a-f", "type": "t3.answer", "ref": ref_for("alpha_folder", "a_folder"),
                             "decision": "deny", "user_approved": True})
        rh = req_json(port, ALPHA_H, json.loads(raw_ah))
        respostas.append(rh.text())
        rf = pedido_folder(root, "alpha_folder", "ans-a-f", raw_af)
        c.check("comandos.deny_http_e_pasta_iguais",
                rh.status == 200 and rh.json().get("ok") is True
                and result_sem_ref(rh.json()) == result_sem_ref(rf)
                and env.t3.applied_counts.get("a_http") == 1
                and env.t3.applied_counts.get("a_folder") == 1,
                f"http={rh.text()[:160]} pasta={str(rf)[:160]}")
        raw_qh = json.dumps({"id": "ans-q-h", "type": "t3.answer", "ref": ref_for("alpha_http", "q_http"), "text": "blue"})
        raw_qf = json.dumps({"id": "ans-q-f", "type": "t3.answer", "ref": ref_for("alpha_folder", "q_folder"), "text": "blue"})
        rh = req_json(port, ALPHA_H, json.loads(raw_qh))
        respostas.append(rh.text())
        rf = pedido_folder(root, "alpha_folder", "ans-q-f", raw_qf)
        c.check("comandos.pergunta_texto_http_e_pasta_iguais",
                rh.status == 200 and rh.json().get("ok") is True
                and result_sem_ref(rh.json()) == result_sem_ref(rf)
                and env.t3.applied_counts.get("q_http") == 1
                and env.t3.applied_counts.get("q_folder") == 1,
                f"http={rh.text()[:160]} pasta={str(rf)[:160]}")
        # ref desconhecida: 200 com ok=false (comando processado)
        r_un = req_json(port, ALPHA_H, {"id": "ans-unk", "type": "t3.answer", "ref": "r_00000000", "text": "x"})
        respostas.append(r_un.text())
        c.check("comandos.ref_desconhecida_200_ok_false",
                r_un.status == 200 and r_un.json().get("ok") is False
                and r_un.json().get("error", {}).get("code") == "ref_not_found", r_un.text()[:160])

        # aprovacao com TOTP por pasta e HTTP (inclui repeticao idempotente e TOTP errado)
        now = fresh_time()
        code_h = totp_code(TOTP_BETA_H, now)
        code_f = totp_code(TOTP_BETA_F, now)
        raw_bh = json.dumps({"id": "ans-b-h", "type": "t3.answer", "ref": ref_for("beta_http", "b_http"),
                             "decision": "approve", "user_approved": True, "totp": code_h})
        raw_bf = json.dumps({"id": "ans-b-f", "type": "t3.answer", "ref": ref_for("beta_folder", "b_folder"),
                             "decision": "approve", "user_approved": True, "totp": code_f})
        wrong = "000000" if code_h != "000000" else "111111"
        r_bad = req_json(port, BETA_H, {"id": "ans-b-bad", "type": "t3.answer",
                                        "ref": ref_for("beta_http", "b_bad"), "decision": "approve",
                                        "user_approved": True, "totp": wrong})
        respostas.append(r_bad.text())
        c.check("comandos.totp_errado_200_ok_false_sem_efeito",
                r_bad.status == 200 and r_bad.json().get("ok") is False
                and r_bad.json().get("error", {}).get("code") == "totp_invalid"
                and env.t3.applied_counts.get("b_bad", 0) == 0, r_bad.text()[:160])
        rh = req_json(port, BETA_H, json.loads(raw_bh))
        respostas.append(rh.text())
        rf = pedido_folder(root, "beta_folder", "ans-b-f", raw_bf)
        c.check("comandos.totp_aprova_http_e_pasta_iguais",
                rh.status == 200 and rh.json().get("ok") is True
                and rf is not None and rf.get("ok") is True
                and result_sem_ref(rh.json()) == result_sem_ref(rf)
                and rh.json().get("result", {}).get("decision") == "accept"
                and env.t3.applied_counts.get("b_http") == 1
                and env.t3.applied_counts.get("b_folder") == 1,
                f"http={rh.text()[:160]} pasta={str(rf)[:160]}")
        rh2 = req_json(port, BETA_H, json.loads(raw_bh))
        respostas.append(rh2.text())
        c.check("comandos.totp_repeticao_devolve_resultado_sem_reexecutar",
                rh2.status == rh.status and rh2.text() == rh.text()
                and env.t3.applied_counts.get("b_http") == 1, rh2.text()[:160])

        # mesmo pedido disputado entre pasta e HTTP: um so vencedor
        race_raw_h = json.dumps({"id": "race-h", "type": "t3.answer", "ref": ref_for("alpha_http", "race1"),
                                 "decision": "approve", "user_approved": True})
        race_raw_f = json.dumps({"id": "race-f", "type": "t3.answer", "ref": ref_for("alpha_folder", "race1"),
                                 "decision": "deny", "user_approved": True})
        out_box = {"h": None, "f": None}
        def go_h():
            try:
                out_box["h"] = req_json(port, ALPHA_H, json.loads(race_raw_h), timeout=20)
            except Exception as e:
                out_box["h"] = e
        def go_f():
            try:
                out_box["f"] = pedido_folder(root, "alpha_folder", "race-f", race_raw_f, timeout=20)
            except Exception as e:
                out_box["f"] = e
        th = threading.Thread(target=go_h); tf = threading.Thread(target=go_f)
        th.start(); tf.start(); th.join(); tf.join()
        hresp = out_box["h"]
        hj = hresp.json() if isinstance(hresp, Resp) else None
        fj = out_box["f"]
        resps = [x for x in (hj, fj) if isinstance(x, dict)]
        winners = [x for x in resps if x.get("ok") is True]
        losers = [x for x in resps if x.get("ok") is False]
        c.check("comandos.disputa_pasta_http_um_so_vencedor",
                len(resps) == 2 and len(winners) == 1 and len(losers) == 1
                and losers[0].get("error", {}).get("code") in ("already_decided", "ref_not_found", "in_progress")
                and env.t3.applied_counts.get("race1") == 1, 
                f"http={hj} pasta={fj} applied={env.t3.applied_counts}")

        # id em execucao (in_progress) e conflito (id_conflict) + idempotencia
        slow_raw = json.dumps({"id": "slow-id-1", "type": "t3.answer", "ref": ref_for("alpha_http", "slow1"),
                               "decision": "deny", "user_approved": True})
        box = {}
        def go_slow():
            try:
                box["r"] = req_json(port, ALPHA_H, json.loads(slow_raw), timeout=20)
            except Exception as e:
                box["r"] = e
        env.t3.slow_started.clear()
        env.t3.slow_threads.add("th-slow1")
        ts = threading.Thread(target=go_slow); ts.start()
        started = wait_until(lambda: "th-slow1" in env.t3.slow_started, 5.0)
        r_prog = req_json(port, ALPHA_H, json.loads(slow_raw), timeout=5)
        respostas.append(r_prog.text())
        erro_protocolo(c, "comandos.id_em_execucao_409", r_prog, 409, "in_progress")
        ts.join()
        r_first = box.get("r")
        c.check("comandos.comando_lento_termina_ok",
                isinstance(r_first, Resp) and r_first.status == 200 and r_first.json().get("ok") is True
                and env.t3.applied_counts.get("slow1") == 1,
                f"started={started} resp={getattr(r_first, 'status', None)} {getattr(r_first, 'text', lambda: r_first)()} applied={env.t3.applied_counts}")
        diff_raw = json.dumps({"id": "slow-id-1", "type": "t3.answer", "ref": ref_for("alpha_http", "slow1"),
                               "decision": "approve", "user_approved": True})
        r_conf = req_json(port, ALPHA_H, json.loads(diff_raw), timeout=5)
        respostas.append(r_conf.text())
        erro_protocolo(c, "comandos.id_mesmo_conteudo_diferente_409", r_conf, 409, "id_conflict")
        r_rep = req_json(port, ALPHA_H, json.loads(slow_raw), timeout=5)
        respostas.append(r_rep.text())
        c.check("comandos.id_repetido_devolve_resultado",
                isinstance(r_first, Resp) and r_rep.text() == r_first.text()
                and env.t3.applied_counts.get("slow1") == 1, r_rep.text()[:160])

        # comando lento nao trava os demais (fast status responde durante o lento)
        bg_raw = json.dumps({"id": "slow-bg", "type": "t3.answer", "ref": ref_for("alpha_http", "slow_bg"),
                             "decision": "deny", "user_approved": True})
        bg_box = {}
        def go_bg():
            try:
                bg_box["r"] = req_json(port, ALPHA_H, json.loads(bg_raw), timeout=20)
            except Exception as e:
                bg_box["r"] = e
        env.t3.slow_started.clear()
        env.t3.slow_threads.add("th-slow_bg")
        tb = threading.Thread(target=go_bg); tb.start()
        ok_start = wait_until(lambda: "th-slow_bg" in env.t3.slow_started, 5.0)
        t0 = time.time()
        r_fast = req_json(port, ALPHA_H, json.loads(raw_st), timeout=5)
        dt_fast = time.time() - t0
        c.check("comandos.comando_lento_nao_trava_demais",
                ok_start and r_fast.status == 200 and r_fast.json().get("ok") is True and dt_fast < 0.9,
                f"start={ok_start} status={r_fast.status} dt={dt_fast:.2f}")
        tb.join()
        c.check("comandos.comando_lento_bg_termina", env.t3.applied_counts.get("slow_bg") == 1, "")

        # excesso de comandos simultaneos -> 429 JSON
        slow_ids = ["slow2", "slow3", "slow4", "slow5"]
        boxes = {}
        def go_one(rid):
            raw_obj = {"id": "ex-" + rid, "type": "t3.answer", "ref": ref_for("alpha_http", rid),
                       "decision": "deny", "user_approved": True}
            try:
                boxes[rid] = req_json(port, ALPHA_H, raw_obj, timeout=25)
            except Exception as e:
                boxes[rid] = e
        env.t3.slow_started.clear()
        for rid in slow_ids:
            env.t3.slow_threads.add("th-" + rid)
        threads = [threading.Thread(target=go_one, args=(rid,)) for rid in slow_ids]
        for t in threads: t.start()
        wait_until(lambda: all(("th-" + rid) in env.t3.slow_started for rid in slow_ids), 8.0)
        r_over = req_json(port, ALPHA_H, {"id": "ex-over", "type": "t3.status"}, timeout=5)
        respostas.append(r_over.text())
        erro_gateway(c, "comandos.excesso_simultaneo_429", r_over, 429, "too_many_commands")
        for t in threads: t.join()
        c.check("comandos.excesso_depois_todos_terminam",
                all(isinstance(boxes.get(rid), Resp) and boxes[rid].status == 200
                    and boxes[rid].json().get("ok") is True for rid in slow_ids)
                and all(env.t3.applied_counts.get(rid) == 1 for rid in slow_ids),
                f"{[(rid, getattr(boxes.get(rid), 'status', None)) for rid in slow_ids]}")

        # desconexao no meio: comando com efeito termina e fica no registro; repetir devolve o resultado
        disc_raw = json.dumps({"id": "disc-1", "type": "t3.answer", "ref": ref_for("alpha_http", "slow_disc"),
                               "decision": "deny", "user_approved": True})
        s = socket.socket()
        s.connect(("127.0.0.1", port))
        reqbytes = make_req(port, headers=[("Authorization", "Bearer " + ALPHA_H),
                                            ("Content-Type", "application/json")],
                            body=disc_raw.encode())
        env.t3.slow_started.clear()
        env.t3.slow_threads.add("th-slow_disc")
        s.sendall(reqbytes)
        wait_until(lambda: "th-slow_disc" in env.t3.slow_started, 5.0)
        s.close()
        jrec_path = os.path.join(root, "journal", "alpha_http", "disc-1.json")
        done_disc = wait_until(lambda: env.t3.applied_counts.get("slow_disc") == 1 and
                               '"state":"done"' in ler(jrec_path), 20.0)
        jrec_txt = ler(jrec_path)
        c.check("comandos.desconexao_comando_termina_e_registra",
                bool(done_disc) and '"state":"done"' in jrec_txt and '"ok":true' in jrec_txt,
                jrec_txt[:200])
        r_rep = req_json(port, ALPHA_H, json.loads(disc_raw), timeout=10)
        respostas.append(r_rep.text())
        c.check("comandos.desconexao_repetir_devolve_resultado",
                r_rep.status == 200 and r_rep.json().get("ok") is True
                and r_rep.json().get("result", {}).get("outcome") == "confirmed"
                and env.t3.applied_counts.get("slow_disc") == 1, r_rep.text()[:160])

        # segredo/corpo/totp fora de log, registro, respostas e arquivos privados
        marker = "CORPOSECRETO_HTTPAPI_9f3a"
        r_m = req_json(port, ALPHA_H, None, raw_body=('{"id":"m1","type":"t3.answer","text":"' + marker + '"').encode())
        respostas.append(r_m.text())
        ACOMUM = _carregar("http_api_app_comum", os.path.join(AQUI, "..", "app", "comum.py"))
        jdir = os.path.join(root, "journal", "alpha_http")
        c.check("comandos.journal_privado",
                ACOMUM.pasta_privada(jdir) and ACOMUM.arquivo_privado(jrec_path), jdir)
        blob = b""
        for dp, _, fns in os.walk(os.path.join(root, "journal")):
            for fn in fns:
                try: blob += open(os.path.join(dp, fn), "rb").read()
                except OSError: pass
        blob += ler(env.sc["log"]).encode()
        blob += ("\n".join(respostas)).encode()
        needles = [ALPHA_H, BETA_H, ALPHA_F, marker, code_h, code_f, wrong]
        c.check("comandos.sem_segredo_corpo_totp_em_log_registro_resposta",
                all(nd.encode() not in blob for nd in needles),
                f"vazou={[nd for nd in needles if nd.encode() in blob]}")
    finally:
        rc, dt = env.stop()
        c.check("comandos.parada_limpa", rc == 0 and "SHUTDOWN_OK" in ler(env.sc["log"]) and dt < 5.0,
                f"rc={rc} dt={dt:.2f}")
        try:
            c.check("comandos.final_banco_vencedor_e_totp",
                    db_query(env.sc["db"], "SELECT estado FROM requests WHERE id='race1'")[0][0] == "confirmado"
                    and totp_state(env.sc["db"], "beta_http")[0] >= 0,
                    "banco final")
        except Exception as e:
            c.check("comandos.final_banco_vencedor_e_totp", False, repr(e))
        env.close()


def parte_shutdown(c):
    canais = lambda root: [{"id": "alpha_http", "enabled": True, "authenticator": False,
                            "input": {"adapter": "http_api"}}]
    env = Env("shutdown", canais, {"secrets/alpha_http.input": ALPHA_H}, t3_class=SlowT3,
              limits=LIMITS_HTTP)
    p_sock = None
    slow_th = None
    try:
        fake_approval(env.t3, "sh_slow", thread="th-sh_slow")
        seed_request(env.sc["db"], "sh_slow", "th-sh_slow", ["alpha_http"])
        env.t3.slow_threads.add("th-sh_slow")
        ok, txt = env.start()
        c.check("shutdown.daemon_sobe", ok, txt[-300:])
        if not ok:
            return
        port = env.http_port
        # comando lento em andamento nao impede o encerramento
        box_slow = {}
        def go_slow():
            try:
                box_slow["r"] = req_json(port, ALPHA_H, {
                    "id": "sh-slow", "type": "t3.answer", "ref": ref_for("alpha_http", "sh_slow"),
                    "decision": "deny", "user_approved": True}, timeout=20)
            except Exception as e:
                box_slow["r"] = e
        slow_th = threading.Thread(target=go_slow)
        slow_th.start()
        wait_until(lambda: "th-sh_slow" in env.t3.slow_started, 5.0)
        # conexao keep-alive ja autenticada e outra conexao presa (cabecalho parcial)
        p_sock = socket.socket()
        p_sock.settimeout(5)
        p_sock.connect(("127.0.0.1", port))
        body1 = json.dumps({"id": "sh1", "type": "t3.status"}).encode()
        raw1 = make_req(port, close=False, headers=[("Authorization", "Bearer " + ALPHA_H),
                                                     ("Content-Type", "application/json")], body=body1)
        p_sock.sendall(raw1)
        r1 = ler_resposta(p_sock, timeout=5)
        c.check("shutdown.conexao_keepalive_ok", r1.status == 200 and r1.json().get("ok") is True,
                f"status={r1.status} body={r1.text()[:120]}")
        stuck = socket.socket()
        stuck.connect(("127.0.0.1", port))
        stuck.sendall(b"POST /v1/commands HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n" % port)
        time.sleep(0.1)
        if WIN:
            env.p.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            env.p.send_signal(signal.SIGTERM)
        time.sleep(0.08)
        body2 = json.dumps({"id": "sh2", "type": "t3.status"}).encode()
        raw2 = make_req(port, close=True, headers=[("Authorization", "Bearer " + ALPHA_H),
                                                    ("Content-Type", "application/json")], body=body2)
        try:
            p_sock.sendall(raw2)
            r2 = ler_resposta(p_sock, timeout=3)
        except OSError:
            r2 = Resp(None, {}, b"", "")
        erro_gateway(c, "shutdown.encerrando_503_json", r2, 503, "shutting_down")
        try:
            p_sock.close()
        except OSError:
            pass
        p_sock = None
        t0 = time.time()
        try:
            rc = env.p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            rc = -1
            env.p.kill(); env.p.wait(timeout=2)
        dt_stop = time.time() - t0
        try: stuck.close()
        except OSError: pass
        try: env.p._log.close()
        except Exception: pass
        env.p = None
        c.check("shutdown.parada_limpa_solta_porta",
                rc == 0 and "SHUTDOWN_OK" in ler(env.sc["log"]) and porta_livre(port) and dt_stop < 3.0,
                f"rc={rc} dt={dt_stop:.2f} livre={porta_livre(port)} log={ler(env.sc['log'])[-200:]}")
        if slow_th is not None:
            slow_th.join(timeout=5)
    finally:
        if p_sock is not None:
            try: p_sock.close()
            except OSError: pass
        env.close()


def parte_queda(c):
    canais = lambda root: [{"id": "beta_http", "enabled": True, "authenticator": True,
                            "input": {"adapter": "http_api"}}]
    env = Env("queda", canais, {"secrets/beta_http.input": BETA_H,
                                "secrets/beta_http.totp": TOTP_BETA_H + "\n"},
              t3_class=SlowT3, limits=LIMITS_HTTP)
    p = None
    try:
        fake_approval(env.t3, "crash1", thread="th-crash1")
        seed_request(env.sc["db"], "crash1", "th-crash1", ["beta_http"])
        # o TOTP de uso unico entra na prova de queda
        ok_start = False
        env.t3.slow_threads.clear()  # sem atraso; o hook mata no meio
        env.t3.slow_s = 0.0
        p = None
        # sobe daemon manualmente (env.start usa self.p)
        env.p = iniciar_daemon(env.sc)
        ok_start = bool(esperar_run_ok(env.sc, ["http_api=1"]))
        c.check("queda.daemon_sobe", ok_start, ler(env.sc["log"])[-300:])
        if not ok_start:
            return
        now = fresh_time()
        code = totp_code(TOTP_BETA_H, now)
        raw = json.dumps({"id": "crash-http", "type": "t3.answer", "ref": ref_for("beta_http", "crash1"),
                          "decision": "approve", "user_approved": True, "totp": code})
        killed = {"v": False}
        proj_seen = {"n": 0}
        def kill_now():
            if env.p is not None and env.p.poll() is None:
                try: env.p.kill()
                except OSError: pass
        def hook_claim(req, snap):
            if req["id"] == "crash1" and not killed["v"]:
                proj_seen["n"] += 1
                if proj_seen["n"] >= 2:
                    killed["v"] = True
                    return "kill_before"
            return None
        env.t3.hooks["kill_now"] = kill_now
        env.t3.hooks["projection"] = hook_claim
        box = {}
        def go():
            try:
                box["r"] = req_json(env.http_port, BETA_H, json.loads(raw), timeout=25)
            except Exception as e:
                box["r"] = e
        t = threading.Thread(target=go); t.start()
        died = wait_until(lambda: env.p.poll() is not None, 20.0, 0.05)
        t.join(timeout=5)
        c.check("queda.processo_morre_no_meio", bool(died) and killed["v"], f"poll={env.p.poll() if env.p else None}")
        try:
            env.p.wait(timeout=5)
        except Exception:
            pass
        try: env.p._log.close()
        except Exception: pass
        env.p = None
        env.t3.hooks.pop("projection", None)
        env.t3.hooks.pop("kill_now", None)
        rec_path = os.path.join(env.sc["root"], "journal", "beta_http", "crash-http.json")
        rec = json.loads(open(rec_path, encoding="utf-8").read()) if os.path.exists(rec_path) else {}
        c.check("queda.registro_aceito_no_journal",
                rec.get("state") == "accepted"
                and db_query(env.sc["db"], "SELECT estado FROM requests WHERE id='crash1'")[0][0] == "reivindicado",
                f"rec={rec}")
        # reinicia e repete o mesmo pedido: recupera desfecho real sem reenviar nem consumir TOTP de novo
        env.sc["log"] = os.path.join(env.sc["w"], "daemon-2.log")
        env.p = iniciar_daemon(env.sc)
        ok2 = bool(esperar_run_ok(env.sc, ["http_api=1"]))
        c.check("queda.reinicio_sobe", ok2, ler(env.sc["log"])[-300:])
        if not ok2:
            return
        r1 = req_json(env.http_port, BETA_H, json.loads(raw), timeout=25)
        c.check("queda.repetir_devolve_desfecho_real_sem_duplicar",
                r1.status == 200 and r1.json().get("ok") is True
                and r1.json().get("result", {}).get("outcome") == "confirmed"
                and r1.json().get("result", {}).get("decision") == "accept"
                and env.t3.applied_counts.get("crash1") == 1,
                f"r1={r1.text()[:200]} applied={env.t3.applied_counts}")
        rc, dt = env.stop()
        c.check("queda.parada_limpa", rc == 0 and "SHUTDOWN_OK" in ler(env.sc["log"]) and dt < 5.0,
                f"rc={rc} dt={dt:.2f}")
        c.check("queda.totp_nao_consumido_de_novo",
                totp_state(env.sc["db"], "beta_http")[0] == int(now) // 30,
                str(totp_state(env.sc["db"], "beta_http")))
    finally:
        if env.p is not None:
            matar_daemon(env.p)
            env.p = None
        env.close()


def main():
    global BIN, APP, WORK
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--app", required=True)
    ap.add_argument("--work", required=True)
    a = ap.parse_args()
    BIN = a.bin
    APP = a.app
    WORK = os.path.realpath(a.work)
    os.makedirs(WORK, exist_ok=True)
    c = C()
    parte_config(c)
    parte_startup(c)
    parte_hostil(c)
    parte_comandos(c)
    parte_shutdown(c)
    parte_queda(c)
    return c.fim()


if __name__ == "__main__":
    sys.exit(main())
