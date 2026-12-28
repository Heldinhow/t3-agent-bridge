#!/usr/bin/env python3
"""Provas do modulo http_api: config, segredos, HTTP hostil, comandos e concorrencia."""
import argparse
import base64
import hashlib
import hmac
import importlib.util
import json
import os
import re
import shutil
import shlex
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

    def info(self, texto):
        print(f"INFO: {texto}", flush=True)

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


def preparar_ambiente(nome, port_t3, http_port, canais_fn, segredos, http_api=True, mcp_tok=None, op_tok=None, limits=None, cli_path=None):
    w = os.path.join(WORK, nome)
    # Fresh WORK per run; keep pre-created files in the work folder (e.g. test launchers).
    os.makedirs(w, exist_ok=True)
    root = os.path.join(w, "raiz")
    home = os.path.join(w, "home")
    tmp = os.path.join(w, "tmp")
    for d in (root, home, tmp):
        prep_dir(d)
    prep_dir(os.path.join(root, "secrets"))
    cli = cli_path or plain(os.path.join(w, "cli-nao-usado"))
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


def iniciar_daemon(sc, log_path=None, extra=(), sem_paths=False, env=None):
    lp = log_path or sc["log"]
    f = open(lp, "w", encoding="utf-8")
    if sem_paths:
        args = [APP, "run", plain(sc["root"])]
    else:
        args = [APP, "run", plain(sc["root"]), "--home", plain(sc["home"]),
                "--t3-home", plain(sc["home"]), "--tmp", plain(sc["tmp"]), "--name", "http-api-test"]
    if extra:
        args += list(extra)
    kw = dict(stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    if env is not None:
        kw["env"] = env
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
    # Mesma opcao que a ponte usa no POSIX: conexoes em TIME_WAIT nao impedem reabrir;
    # um servidor ainda escutando impede.
    s = socket.socket()
    try:
        if not WIN:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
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

    # segredo igual de canal http_inbox ligado impede a partida
    igual_inbox = "q" * 36 + "IBX"
    SECRETS.append(igual_inbox)
    ch_mix = [
        {"id": "beta", "enabled": True, "authenticator": False, "input": {"adapter": "http_api"}},
        {"id": "gamma", "enabled": True, "authenticator": False,
         "input": {"adapter": "http_inbox", "url": "https://example.invalid/inbox"}},
    ]
    rc, txt, sc = falha_inicio("segredo_igual_inbox", ch_mix,
                               {"secrets/beta.input": igual_inbox,
                                "secrets/gamma.input": igual_inbox + "\n"})
    c.check("startup.segredo_igual_http_inbox_impede_partida",
            rc != 0 and "RUN_OK" not in txt
            and ("igual" in txt or "repet" in txt or "duplic" in txt)
            and "beta" in txt and "gamma" in txt and igual_inbox not in txt,
            txt[-300:])

    # segredo de http_inbox ausente ou invalido mantem o comportamento atual (nao bloqueia)
    for tag, extras in (("ausente", {}),
                        ("invalido", {"secrets/gamma.input": "valor invalido com espaco"})):
        seps = {"secrets/beta.input": "w" * 36 + "INBOXOK"}
        seps.update(extras)
        SECRETS.extend(v for k, v in extras.items())
        sc_ok = preparar_ambiente("inbox_" + tag, free_port(), free_port(), ch_mix, seps)
        p_ok = None
        try:
            p_ok = iniciar_daemon(sc_ok)
            ok_ok = esperar_run_ok(sc_ok, ["http_api=1"])
            rc_ok, dt_ok = parar_daemon(p_ok)
            p_ok = None
            c.check("startup.http_inbox_segredo_" + tag + "_nao_bloqueia",
                    bool(ok_ok) and rc_ok == 0 and dt_ok < 5.0 and "SHUTDOWN_OK" in ler(sc_ok["log"]),
                    ler(sc_ok["log"])[-300:])
        finally:
            if p_ok is not None:
                matar_daemon(p_ok)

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


def pid_vivo(pid):
    if not pid:
        return False
    if WIN:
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
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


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
                 t3_class=FakeT3Base, mcp_threads=None, limits=None, cli_path=None):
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
                                    limits=limits, cli_path=cli_path)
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


def parte_shutdown_comando(c):
    fake, mode, marker = criar_fake_t3cli("shutdown-cli")
    sec = "x" * 36 + "SD1"
    SECRETS.append(sec)

    def canais(root):
        prep_dir(os.path.join(root, "cmds"))
        prep_dir(os.path.join(root, "cmds", "sd_folder"))
        return [
            {"id": "sd_http", "enabled": True, "level": "important", "authenticator": False,
             "input": {"adapter": "http_api"}},
            {"id": "sd_folder", "enabled": True, "level": "important", "authenticator": False,
             "input": {"adapter": "command_folder", "path": plain(os.path.join(root, "cmds", "sd_folder"))}},
        ]
    limits = {"command_request_bytes": 524288, "command_output_bytes": 200000,
              "webhook_body_bytes": 1048576, "request_timeout_s": 600}
    env = Env("shutdown-cli", canais, {"secrets/sd_http.input": sec}, limits=limits, cli_path=fake)
    th = None
    try:
        ok, txt = env.start()
        c.check("shutdown_cli.daemon_sobe", ok, txt[-300:])
        if not ok:
            return
        modo_cli(mode, exit=0, stdout=json.dumps({"threadId": "thr-shut"}), sleep_ms=60000)
        root = env.sc["root"]
        port = env.http_port
        box = {}

        def go_http():
            try:
                box["r"] = req_json(port, sec, {
                    "id": "shut-http", "type": "t3.start", "project": "p1", "message": "m-shut"}, timeout=20)
            except Exception as e:
                box["r"] = e
        th = threading.Thread(target=go_http)
        th.start()
        folder_dir = os.path.join(root, "cmds", "sd_folder")
        inbox = os.path.join(folder_dir, "inbox")
        tmpf = os.path.join(inbox, ".tmp-shut-folder")
        with open(tmpf, "w", encoding="utf-8") as f:
            f.write(json.dumps({"id": "shut-folder", "type": "t3.start", "project": "p2", "message": "m-fold"}))
        os.replace(tmpf, os.path.join(inbox, "shut-folder.json"))
        started = wait_until(lambda: len(chamadas_cli(marker)) >= 2, 10.0, 0.05)
        pids = [r.get("pid") for r in chamadas_cli(marker) if r.get("pid")]
        c.check("shutdown_cli.cli_rodando", bool(started) and len(pids) >= 2, f"recs={len(chamadas_cli(marker))}")
        t0 = time.time()
        if WIN:
            env.p.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            env.p.send_signal(signal.SIGTERM)
        try:
            rc = env.p.wait(timeout=6)
        except subprocess.TimeoutExpired:
            rc = -1
            env.p.kill()
            env.p.wait(timeout=2)
        dt = time.time() - t0
        try:
            env.p._log.close()
        except Exception:
            pass
        env.p = None
        log = ler(env.sc["log"])
        c.check("shutdown_cli.parada_limpa_em_5s",
                rc == 0 and "SHUTDOWN_OK" in log and dt < 5.0,
                f"rc={rc} dt={dt:.2f} log={log[-200:]}")
        time.sleep(0.2)
        vivos = [pid for pid in pids if pid_vivo(pid)]
        c.check("shutdown_cli.arvore_cli_morta", len(pids) >= 2 and len(vivos) == 0,
                f"pids={pids} vivos={vivos}")
        jhttp = ler(os.path.join(root, "journal", "sd_http", "shut-http.json"))
        jfold = ler(os.path.join(root, "journal", "sd_folder", "shut-folder.json"))
        c.check("shutdown_cli.start_interrupted_registrado",
                '"state":"done"' in jhttp and '"code":"interrupted"' in jhttp and "t3cli_cancelled" not in jhttp
                and '"state":"done"' in jfold and '"code":"interrupted"' in jfold
                and "t3cli_cancelled" not in jfold,
                f"http={jhttp[:200]} fold={jfold[:200]}")
        if th is not None:
            th.join(timeout=5)
        n_cli = len(chamadas_cli(marker))
        env.sc["log"] = os.path.join(env.sc["w"], "daemon-2.log")
        env.p = iniciar_daemon(env.sc)
        ok2 = bool(esperar_run_ok(env.sc, ["http_api=1"]))
        c.check("shutdown_cli.reinicia", ok2, ler(env.sc["log"])[-200:])
        if ok2:
            r = req_json(port, sec, {
                "id": "shut-http", "type": "t3.start", "project": "p1", "message": "m-shut"}, timeout=10)
            c.check("shutdown_cli.repetir_devolve_interrupted_sem_reexecutar",
                    r.status == 200 and r.json().get("error", {}).get("code") == "interrupted"
                    and len(chamadas_cli(marker)) == n_cli,
                    f"{r.text()[:160]} n={len(chamadas_cli(marker))}/{n_cli}")
    finally:
        if th is not None:
            th.join(timeout=5)
        if env.p is not None:
            rc2, dt2 = env.stop()
            c.check("shutdown_cli.parada_final", rc2 == 0 and dt2 < 5.0, f"rc={rc2} dt={dt2:.2f}")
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



# ---------------------------------------------------------------- CLI T3 falsa e threads

def criar_fake_t3cli(nome):
    w = os.path.join(WORK, "fakecli-" + nome)
    os.makedirs(w, exist_ok=True)
    marker = os.path.join(w, "chamadas")
    os.makedirs(marker, exist_ok=True)
    mode = os.path.join(w, "modo.txt")
    modo_cli(mode)
    wrapper = os.path.join(w, "fakecli.exe" if WIN else "fakecli")
    shutil.copyfile(BIN, wrapper)
    if not WIN:
        os.chmod(wrapper, 0o755)
    cfg = (wrapper[:-4] if WIN else wrapper) + ".cfg"
    with open(cfg, "w", encoding="utf-8", newline="\n") as f:
        f.write("mode=%s\n" % plain(mode))
        f.write("marker=%s\n" % plain(marker))
    return plain(wrapper), mode, marker


def modo_cli(mode, exit=0, stdout="", stderr="", sleep_ms=0, **kw):
    _ = kw
    sb = stdout.encode("utf-8") if isinstance(stdout, str) else stdout
    eb = stderr.encode("utf-8") if isinstance(stderr, str) else stderr
    with open(mode, "w", encoding="utf-8", newline="\n") as f:
        f.write("exit=%d\n" % int(exit))
        f.write("sleep_ms=%d\n" % int(sleep_ms))
        f.write("stdout_b64=%s\n" % base64.b64encode(sb).decode("ascii"))
        f.write("stderr_b64=%s\n" % base64.b64encode(eb).decode("ascii"))


def chamadas_cli(marker):
    if not os.path.isdir(marker):
        return []
    out = []
    for fn in sorted(os.listdir(marker)):
        if not (fn.startswith("chamada-") and fn.endswith(".json")):
            continue
        try:
            rec = json.load(open(os.path.join(marker, fn), encoding="utf-8"))
            if "stdin" not in rec and "stdin_b64" in rec:
                rec["stdin"] = base64.b64decode(rec["stdin_b64"]).decode("utf-8", "replace")
            out.append(rec)
        except Exception:
            pass
    out.sort(key=lambda r: (r.get("time", 0), r.get("pid", 0)))
    return out


def env_esperado_min(home, t3home, tmp):
    if WIN:
        d = {"HOME": home, "USERPROFILE": home, "APPDATA": home + "/AppData/Roaming",
             "LOCALAPPDATA": home + "/AppData/Local", "TEMP": tmp, "TMP": tmp,
             "T3CODE_HOME": t3home, "SystemRoot": "C:\\Windows", "windir": "C:\\Windows",
             "SystemDrive": "C:", "OS": "Windows_NT", "ComSpec": "C:\\Windows\\System32\\cmd.exe",
             "PATHEXT": ".COM;.EXE;.BAT;.CMD", "PATH": "C:\\Windows\\System32;C:\\Windows",
             "XDG_CACHE_HOME": tmp + "/cache"}
    else:
        d = {"HOME": home, "T3CODE_HOME": t3home, "PATH": "/usr/bin:/bin", "TMPDIR": tmp, "LANG": "C"}
    return {k.lower(): v for k, v in d.items()}


def env_de_registro(rec):
    env = rec.get("env") or {}
    if isinstance(env, dict):
        return {str(k).lower(): v for k, v in env.items()}
    out = {}
    for item in env:
        if isinstance(item, str) and "=" in item:
            k, v = item.split("=", 1)
            out[k.lower()] = v
    return out


def com_thread_id(j, want):
    if not isinstance(j, dict) or j.get("ok") is not True:
        return False
    r = j.get("result")
    return isinstance(r, dict) and r.get("thread_id") == want and "threadId" not in r


def parte_threads(c):
    fake, mode, marker = criar_fake_t3cli("threads")
    th_secret = "t" * 36 + "TH1"
    SECRETS.append(th_secret)

    def canais(root):
        prep_dir(os.path.join(root, "cmds"))
        prep_dir(os.path.join(root, "cmds", "th_folder"))
        return [
            {"id": "th_http", "enabled": True, "level": "important", "authenticator": False,
             "input": {"adapter": "http_api"}},
            {"id": "th_folder", "enabled": True, "level": "important", "authenticator": False,
             "input": {"adapter": "command_folder", "path": plain(os.path.join(root, "cmds", "th_folder"))}},
        ]

    limits = {"command_request_bytes": 524288, "command_output_bytes": 200000,
              "webhook_body_bytes": 1048576, "request_timeout_s": 1}
    env = Env("threads", canais, {"secrets/th_http.input": th_secret}, limits=limits, cli_path=fake)
    esperados = env_esperado_min(plain(env.sc["home"]), plain(env.sc["home"]), plain(env.sc["tmp"]))
    root = env.sc["root"]
    respostas = []
    marcadores = []
    try:
        ok, txt = env.start()
        c.check("threads.daemon_sobe", ok, txt[-300:])
        if not ok:
            return
        port = env.http_port

        def http(obj, timeout=20):
            return req_json(port, th_secret, obj, timeout=timeout)

        def folder(rid, raw):
            return pedido_folder(root, "th_folder", rid, raw)

        # 1. t3.start HTTP: argv, stdin, ambiente minimo e resultado JSON com id
        msg_h = "MSG-SECRETA-HTTP-7a1"
        marcadores.append(msg_h)
        modo_cli(mode, stdout=json.dumps({"threadId": "thr-h1", "ignored": True}))
        body_h = {"id": "st-h1", "type": "t3.start", "project": "proj-1", "message": msg_h,
                  "title": "Meu Titulo", "worktree": "main", "branch": "feature/x"}
        r = http(body_h)
        respostas.append(r.text())
        j = r.json()
        recs = chamadas_cli(marker)
        c.check("threads.http_start_ok_result_id",
                r.status == 200 and com_thread_id(j, "thr-h1"), f"status={r.status} body={r.text()[:220]}")
        c.check("threads.http_start_argv_stdin",
                len(recs) == 1
                and recs[0].get("argv") == ["thread", "start", "proj-1", "-", "--title", "Meu Titulo",
                                            "--worktree", "main", "--branch", "feature/x", "--json"]
                and recs[0].get("stdin") == msg_h and "--wait" not in recs[0].get("argv", []),
                str(recs[:1])[:300])
        c.check("threads.http_start_ambiente_minimo",
                len(recs) == 1 and env_de_registro(recs[0]) == esperados,
                f"env={sorted(env_de_registro(recs[0]).keys()) if recs else []} esperado={sorted(esperados.keys())}")
        jrec_path = os.path.join(root, "journal", "th_http", "st-h1.json")
        jrec_txt = ler(jrec_path)
        c.check("threads.http_start_journal_sem_mensagem",
                os.path.exists(jrec_path) and msg_h not in jrec_txt and "thr-h1" in jrec_txt
                and '"state":"done"' in jrec_txt, jrec_txt[:200])

        # 2. t3.start pela pasta, com caminho absoluto do sistema
        msg_f = "MSG-SECRETA-FOLDER-8b2"
        marcadores.append(msg_f)
        proj_abs = "C:\\work\\proj" if WIN else "/tmp/proj"
        modo_cli(mode, stdout=json.dumps({"threadId": "thr-f1"}))
        raw_f = json.dumps({"id": "st-f1", "type": "t3.start", "project": proj_abs, "message": msg_f},
                           ensure_ascii=False)
        rf = folder("st-f1", raw_f)
        respostas.append(json.dumps(rf, ensure_ascii=False))
        recs = chamadas_cli(marker)
        c.check("threads.folder_start_ok_result_id",
                com_thread_id(rf, "thr-f1"), str(rf)[:220])
        c.check("threads.folder_start_argv_stdin",
                len(recs) == 2 and recs[1].get("argv") == ["thread", "start", proj_abs, "-", "--json"]
                and recs[1].get("stdin") == msg_f, str(recs[1:2])[:240])
        jrec_f = os.path.join(root, "journal", "th_folder", "st-f1.json")
        c.check("threads.folder_start_journal_sem_mensagem",
                os.path.exists(jrec_f) and msg_f not in ler(jrec_f), ler(jrec_f)[:160])

        # 3. t3.send pelos dois transportes
        msg_sh = "MSG-SECRETA-SEND-H-9c3"
        msg_sf = "MSG-SECRETA-SEND-F-9d4"
        marcadores.extend([msg_sh, msg_sf])
        modo_cli(mode, stdout=json.dumps({"threadId": "thread-h1"}))
        r = http({"id": "sd-h1", "type": "t3.send", "thread": "thread-h1", "message": msg_sh})
        respostas.append(r.text())
        j = r.json()
        recs = chamadas_cli(marker)
        c.check("threads.http_send_ok",
                r.status == 200 and com_thread_id(j, "thread-h1")
                and len(recs) == 3
                and recs[2].get("argv") == ["thread", "send", "thread-h1", "-", "--json"]
                and recs[2].get("stdin") == msg_sh, f"body={r.text()[:180]} rec={str(recs[2:3])[:200]}")
        modo_cli(mode, stdout=json.dumps({}))
        rf = folder("sd-f1", json.dumps({"id": "sd-f1", "type": "t3.send", "thread": "thread-f1", "message": msg_sf}))
        respostas.append(json.dumps(rf, ensure_ascii=False))
        recs = chamadas_cli(marker)
        c.check("threads.folder_send_ok_fallback_id",
                com_thread_id(rf, "thread-f1") and len(recs) == 4
                and recs[3].get("argv") == ["thread", "send", "thread-f1", "-", "--json"]
                and recs[3].get("stdin") == msg_sf, f"rf={str(rf)[:180]} rec={str(recs[3:4])[:200]}")

        # 4. repeticao devolve resultado gravado sem executar de novo
        r2 = http(body_h)
        respostas.append(r2.text())
        c.check("threads.http_replay_sem_executar",
                r2.status == 200 and com_thread_id(r2.json(), "thr-h1")
                and len(chamadas_cli(marker)) == 4, r2.text()[:180])
        out_f = os.path.join(root, "cmds", "th_folder", "outbox", "st-f1.json")
        try:
            os.remove(out_f)
        except OSError:
            pass
        rf2 = folder("st-f1", raw_f)
        c.check("threads.folder_replay_sem_executar",
                com_thread_id(rf2, "thr-f1") and len(chamadas_cli(marker)) == 4, str(rf2)[:180])

        # 5. mesmo id com conteudo diferente = id_conflict
        conf = dict(body_h)
        conf["message"] = "outra mensagem"
        rc = http(conf)
        c.check("threads.http_id_conflict",
                rc.status == 409 and rc.json().get("error", {}).get("code") == "id_conflict"
                and len(chamadas_cli(marker)) == 4, f"status={rc.status} body={rc.text()[:180]}")
        try:
            os.remove(out_f)
        except OSError:
            pass
        raw_conf = json.dumps({"id": "st-f1", "type": "t3.start", "project": proj_abs, "message": "outra"})
        rf_conf = folder("st-f1", raw_conf)
        c.check("threads.folder_id_conflict",
                isinstance(rf_conf, dict) and rf_conf.get("error", {}).get("code") == "id_conflict"
                and len(chamadas_cli(marker)) == 4, str(rf_conf)[:180])

        # 6. valores hostis recusados sem chamar a CLI
        hostis = [
            ("start_proj_dash", {"type": "t3.start", "project": "-p", "message": "m"}),
            ("start_proj_rel", {"type": "t3.start", "project": "p/1", "message": "m"}),
            ("start_proj_rel_bs", {"type": "t3.start", "project": "..\\x", "message": "m"}),
            ("start_proj_unc_bs", {"type": "t3.start", "project": "\\\\srv\\share", "message": "m"}),
            ("start_proj_unc_slash", {"type": "t3.start", "project": "//srv/share", "message": "m"}),
            ("start_proj_rootrel", {"type": "t3.start", "project": "\\x", "message": "m"}),
            ("start_proj_drive_rel", {"type": "t3.start", "project": "C:rel", "message": "m"}),
            ("start_title_empty", {"type": "t3.start", "project": "p1", "message": "m", "title": ""}),
            ("start_title_dash", {"type": "t3.start", "project": "p1", "message": "m", "title": "-x"}),
            ("start_title_ctl", {"type": "t3.start", "project": "p1", "message": "m", "title": "a\nb"}),
            ("start_worktree_bad", {"type": "t3.start", "project": "p1", "message": "m", "worktree": "a..b"}),
            ("start_branch_no_wt", {"type": "t3.start", "project": "p1", "message": "m", "branch": "br"}),
            ("start_msg_long", {"type": "t3.start", "project": "p1", "message": "m" * 20001}),
            ("send_thread_bad", {"type": "t3.send", "thread": "../x", "message": "m"}),
            ("send_thread_dash", {"type": "t3.send", "thread": "-x", "message": "m"}),
            ("send_msg_long", {"type": "t3.send", "thread": "t1", "message": "m" * 20001}),
        ]
        erros_hostis = []
        for idx, (label, obj) in enumerate(hostis):
            obj2 = dict(obj)
            obj2["id"] = "h-%d" % idx
            rr = http(obj2)
            jj = rr.json() if rr.status == 200 else None
            if not (rr.status == 200 and isinstance(jj, dict) and jj.get("ok") is False
                    and jj.get("error", {}).get("code") == "invalid_request"):
                erros_hostis.append(f"{label}:{rr.status}:{rr.text()[:100]}")
        c.check("threads.hostis_recusados_sem_cli",
                len(erros_hostis) == 0 and len(chamadas_cli(marker)) == 4, str(erros_hostis[:3]))
        rw = http({"id": "h-wait", "type": "t3.start", "project": "p1", "message": "m", "wait": True})
        c.check("threads.wait_campo_recusado",
                rw.status == 400 and rw.json().get("error", {}).get("code") == "invalid_request"
                and len(chamadas_cli(marker)) == 4, f"status={rw.status} body={rw.text()[:160]}")
        re = http({"id": "h-vazia", "type": "t3.start", "project": "p1", "message": ""})
        c.check("threads.mensagem_vazia_recusada",
                re.status == 400 and re.json().get("error", {}).get("code") == "invalid_request"
                and len(chamadas_cli(marker)) == 4, f"status={re.status} body={re.text()[:160]}")
        rf_host = folder("h-folder", json.dumps({"id": "h-folder", "type": "t3.start",
                                                  "project": "p/1", "message": "m"}))
        c.check("threads.hostil_pasta_recusado_sem_cli",
                isinstance(rf_host, dict) and rf_host.get("error", {}).get("code") == "invalid_request"
                and len(chamadas_cli(marker)) == 4, str(rf_host)[:160])

        # 7. falhas da CLI viram codigos estaveis
        modo_cli(mode, exit=0, stdout="isto nao e json", stderr="")
        r = http({"id": "e-bad", "type": "t3.start", "project": "p1", "message": "m-bad"})
        c.check("threads.erro_bad_output",
                r.status == 200 and r.json().get("error", {}).get("code") == "t3cli_bad_output",
                r.text()[:180])
        modo_cli(mode, exit=0, stdout="{\"foo\":1}", stderr="")
        r = http({"id": "e-noid", "type": "t3.start", "project": "p1", "message": "m-noid"})
        c.check("threads.erro_bad_output_sem_id",
                r.status == 200 and r.json().get("error", {}).get("code") == "t3cli_bad_output",
                r.text()[:180])

        msg_err = "MSG-NAO-VAZA-ERRO-9z9"
        marcadores.append(msg_err)
        modo_cli(mode, exit=7, stdout="", stderr=msg_err + " " + ("x" * 5000))
        r = http({"id": "e-fail", "type": "t3.start", "project": "p1", "message": msg_err})
        respostas.append(r.text())
        j = r.json()
        emsg = j.get("error", {}).get("message", "")
        rec_fail = ler(os.path.join(root, "journal", "th_http", "e-fail.json"))
        c.check("threads.erro_failed_stderr_truncado_sem_segredo",
                r.status == 200 and j.get("ok") is False
                and j.get("error", {}).get("code") == "t3cli_failed"
                and 0 < len(emsg) < 800 and msg_err not in emsg and msg_err not in rec_fail
                and msg_err not in ler(env.sc["log"]),
                f"msg_len={len(emsg)} msg={emsg[:120]!r} rec={rec_fail[:120]}")

        n_antes = len(chamadas_cli(marker))
        modo_cli(mode, exit=0, stdout=json.dumps({"threadId": "late"}), stderr="", sleep_ms=5000)
        t0 = time.time()
        r = http({"id": "e-timeout", "type": "t3.start", "project": "p1", "message": "m-timeout"}, timeout=20)
        dt_to = time.time() - t0
        j = r.json()
        c.check("threads.erro_timeout",
                r.status == 200 and j.get("ok") is False
                and j.get("error", {}).get("code") == "t3cli_timeout" and dt_to < 8.0
                and len(chamadas_cli(marker)) == n_antes + 1,
                f"dt={dt_to:.2f} body={r.text()[:180]}")
        r = http({"id": "e-timeout", "type": "t3.start", "project": "p1", "message": "m-timeout"}, timeout=20)
        c.check("threads.timeout_replay_sem_reexecutar",
                r.json().get("error", {}).get("code") == "t3cli_timeout"
                and len(chamadas_cli(marker)) == n_antes + 1, r.text()[:160])

        # 8. mensagens fora de log, registro, auditoria e respostas
        blob = b""
        for dp, _, fns in os.walk(root):
            for fn in fns:
                try:
                    blob += open(os.path.join(dp, fn), "rb").read()
                except OSError:
                    pass
        blob += ler(env.sc["log"]).encode()
        blob += ("\n".join(respostas)).encode()
        vazou = [m for m in marcadores if m.encode() in blob]
        c.check("threads.mensagens_fora_de_log_registro_auditoria", len(vazou) == 0, str(vazou))
    finally:
        rc, dt = env.stop()
        c.check("threads.parada_limpa", rc == 0 and dt < 5.0, f"rc={rc} dt={dt:.2f}")
        env.close()

    # 9. CLI ausente e .cmd no Windows
    def canais_nf(root):
        return [{"id": "nf_http", "enabled": True, "level": "important", "authenticator": False,
                 "input": {"adapter": "http_api"}}]
    nf_secret = "n" * 36 + "NF1"
    SECRETS.append(nf_secret)
    env_nf = Env("threads-nf", canais_nf, {"secrets/nf_http.input": nf_secret},
                 cli_path=plain(os.path.join(WORK, "threads-nf", "nao-existe" + (".exe" if WIN else ""))))
    try:
        ok_nf, txt_nf = env_nf.start()
        c.check("threads.cli_ausente_sobe", ok_nf, txt_nf[-200:])
        if ok_nf:
            r = req_json(env_nf.http_port, nf_secret,
                         {"id": "nf-1", "type": "t3.start", "project": "p1", "message": "m"})
            c.check("threads.erro_cli_not_found",
                    r.status == 200 and r.json().get("error", {}).get("code") == "t3cli_not_found",
                    r.text()[:180])
    finally:
        env_nf.stop()
        env_nf.close()

    if WIN:
        cmd_dir = os.path.join(WORK, "threads-cmd")
        os.makedirs(cmd_dir, exist_ok=True)
        cmd_path = os.path.join(cmd_dir, "t3.cmd")
        with open(cmd_path, "w", encoding="utf-8") as f:
            f.write("@echo off\r\n")
        cmd_secret = "c" * 36 + "CD1"
        SECRETS.append(cmd_secret)
        env_cmd = Env("threads-cmd", canais_nf, {"secrets/nf_http.input": cmd_secret}, cli_path=plain(cmd_path))
        try:
            ok_cmd, txt_cmd = env_cmd.start()
            c.check("threads.cli_cmd_sobe", ok_cmd, txt_cmd[-200:])
            if ok_cmd:
                r = req_json(env_cmd.http_port, cmd_secret,
                             {"id": "cmd-1", "type": "t3.start", "project": "p1", "message": "m"})
                c.check("threads.erro_cli_refused_cmd",
                        r.status == 200 and r.json().get("error", {}).get("code") == "t3cli_refused",
                        r.text()[:180])
        finally:
            env_cmd.stop()
            env_cmd.close()

    # 10. queda no meio: interrupted sem repetir
    fake_c, mode_c, marker_c = criar_fake_t3cli("threads-crash")
    crash_secret = "k" * 36 + "CR1"
    SECRETS.append(crash_secret)

    def canais_crash(root):
        return [{"id": "cr_http", "enabled": True, "level": "important", "authenticator": False,
                 "input": {"adapter": "http_api"}}]
    env_c = Env("threads-crash", canais_crash, {"secrets/cr_http.input": crash_secret},
                limits=limits, cli_path=fake_c)
    p = None
    try:
        ok_c, txt_c = env_c.start()
        c.check("threads.queda_sobe", ok_c, txt_c[-200:])
        if ok_c:
            msg_c = "MSG-QUEDA-NAO-REPETIR-5e5"
            marcadores.append(msg_c)
            modo_cli(mode_c, exit=0, stdout=json.dumps({"threadId": "thr-crash"}), stderr="", sleep_ms=5000)
            body_c = {"id": "crash-1", "type": "t3.start", "project": "p1", "message": msg_c}
            box = {}

            def go():
                try:
                    box["r"] = req_json(env_c.http_port, crash_secret, body_c, timeout=25)
                except Exception as e:
                    box["r"] = e
            t = threading.Thread(target=go)
            t.start()
            iniciou = wait_until(lambda: len(chamadas_cli(marker_c)) >= 1, 10.0, 0.05)
            c.check("threads.queda_cli_rodando", bool(iniciou), "")
            env_c.p.kill()
            try:
                env_c.p.wait(timeout=5)
            except Exception:
                pass
            try:
                env_c.p._log.close()
            except Exception:
                pass
            env_c.p = None
            t.join(timeout=5)
            jrec = json.loads(open(os.path.join(env_c.sc["root"], "journal", "cr_http", "crash-1.json"),
                                   encoding="utf-8").read())
            c.check("threads.queda_registro_accepted",
                    jrec.get("state") == "accepted" and msg_c not in json.dumps(jrec), str(jrec)[:180])
            env_c.sc["log"] = os.path.join(env_c.sc["w"], "daemon-2.log")
            env_c.p = iniciar_daemon(env_c.sc)
            ok_r = bool(esperar_run_ok(env_c.sc, ["http_api=1"]))
            c.check("threads.queda_reinicia", ok_r, ler(env_c.sc["log"])[-200:])
            if ok_r:
                r = req_json(env_c.http_port, crash_secret, body_c, timeout=20)
                c.check("threads.queda_interrupted_sem_repetir",
                        r.status == 200 and r.json().get("error", {}).get("code") == "interrupted"
                        and len(chamadas_cli(marker_c)) == 1, f"{r.text()[:160]} n={len(chamadas_cli(marker_c))}")
                r2 = req_json(env_c.http_port, crash_secret, body_c, timeout=20)
                c.check("threads.queda_replay_devolve_interrupted",
                        r2.json().get("error", {}).get("code") == "interrupted"
                        and len(chamadas_cli(marker_c)) == 1, r2.text()[:160])
                conf_c = dict(body_c)
                conf_c["message"] = "outra"
                r3 = req_json(env_c.http_port, crash_secret, conf_c, timeout=20)
                c.check("threads.queda_id_conflict",
                        r3.json().get("error", {}).get("code") == "id_conflict", r3.text()[:160])
                rec_final = ler(os.path.join(env_c.sc["root"], "journal", "cr_http", "crash-1.json"))
                c.check("threads.queda_registro_final_sem_mensagem",
                        '"state":"done"' in rec_final and '"code":"interrupted"' in rec_final
                        and msg_c not in rec_final, rec_final[:200])
        rc_c, dt_c = env_c.stop()
        c.check("threads.queda_parada_limpa", rc_c == 0 and dt_c < 5.0, f"rc={rc_c} dt={dt_c:.2f}")
    finally:
        if env_c.p is not None:
            matar_daemon(env_c.p)
        env_c.close()
        if not WIN:
            for rec in chamadas_cli(marker_c):
                pid = rec.get("pid")
                if pid and pid > 0:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass


def render_launcher_http(exe, entry, lpath, t3home):
    vals = [exe, entry, lpath, t3home]
    uni = any(ord(ch) > 127 for v in vals for ch in v)
    ee = [v.replace("%", "%%") for v in vals]
    exe_e, entry_e, lpath_e, home_e = ee
    lines = [
        "@echo off",
        "rem Written by T3 Code: runs the desktop app's bundled t3 CLI.",
        "setlocal EnableExtensions DisableDelayedExpansion",
    ]
    if uni:
        lines += [
            "for /f \"tokens=2 delims=:.\" %%c in ('chcp') do set \"t3_codepage=%%c\"",
            "chcp 65001 >nul",
        ]
    lines += [
        f"set \"T3CODE_CLI_PATH={lpath_e}\"",
        f"if not defined T3CODE_HOME set \"T3CODE_HOME={home_e}\"",
        "set \"ELECTRON_RUN_AS_NODE=1\"",
        "set \"T3CODE_DESKTOP_CLI_LAUNCHER=1\"",
        f"if exist \"{exe_e}\" goto run",
    ]
    if uni:
        lines.append("chcp %t3_codepage% >nul")
    lines += [
        "echo T3 Code has moved or been removed. Open the app once to update this command. 1>&2",
        "exit /b 127",
        ":run",
        f"\"{exe_e}\" \"{entry_e}\" %*",
        "set \"t3_exit=%ERRORLEVEL%\"",
    ]
    if uni:
        lines.append("chcp %t3_codepage% >nul")
    lines.append("exit /b %t3_exit%")
    return "\r\n".join(lines) + "\r\n"


def escrever_launcher_http(path, texto):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(texto)


def parte_threads_launcher(c):
    if not WIN:
        c.info("launcher.windows: pulado fora do Windows; CLI nativa segue coberta em threads")
        return
    base = os.path.join(WORK, "launcher-base ç espaco %")
    os.makedirs(base, exist_ok=True)
    fake1, mode1, marker1 = criar_fake_t3cli("launcher1")
    fake2, mode2, marker2 = criar_fake_t3cli("launcher2")
    ldir = os.path.join(base, "bin % ç")
    os.makedirs(ldir, exist_ok=True)
    launcher_path = os.path.join(ldir, "t3.cmd")
    lpath_win = os.path.normpath(launcher_path)
    exe1 = os.path.normpath(fake1)
    exe2 = os.path.normpath(fake2)
    entry1 = os.path.normpath(os.path.join(ldir, "recursos ç %", "binário.mjs"))
    entry2 = os.path.normpath(os.path.join(base, "segundo % ç", "outro.mjs"))
    t3home_val = os.path.normpath(os.path.join(base, "t3 ç %"))
    escrever_launcher_http(launcher_path, render_launcher_http(exe1, entry1, lpath_win, t3home_val))
    secret = "l" * 36 + "L1"
    SECRETS.append(secret)

    def canais(root):
        prep_dir(os.path.join(root, "cmds"))
        prep_dir(os.path.join(root, "cmds", "launcher_folder"))
        return [
            {"id": "launcher_http", "enabled": True, "level": "important", "authenticator": False,
             "input": {"adapter": "http_api"}},
            {"id": "launcher_folder", "enabled": True, "level": "important", "authenticator": False,
             "input": {"adapter": "command_folder", "path": plain(os.path.join(root, "cmds", "launcher_folder"))}},
        ]

    limits = {"command_request_bytes": 524288, "command_output_bytes": 200000,
              "webhook_body_bytes": 1048576, "request_timeout_s": 10}
    env = Env("launcher", canais, {"secrets/launcher_http.input": secret}, limits=limits,
              cli_path=plain(launcher_path))
    root = env.sc["root"]
    esperado = env_esperado_min(plain(env.sc["home"]), plain(env.sc["home"]), plain(env.sc["tmp"]))
    esperado["t3code_cli_path"] = lpath_win
    esperado["electron_run_as_node"] = "1"
    esperado["t3code_desktop_cli_launcher"] = "1"
    port = env.http_port

    def http(obj, timeout=20):
        return req_json(port, secret, obj, timeout=timeout)

    def com_argv_esperado(rec, entry, argv, stdin):
        return (rec is not None and rec.get("argv") == [entry] + argv
                and rec.get("stdin") == stdin and env_de_registro(rec) == esperado)

    try:
        ok, txt = env.start()
        c.check("launcher.daemon_sobe", ok, txt[-300:])
        if not ok:
            return
        proj = 'Projeto & 100% ^ "aspas" ! café'
        title = 'Título & 100% ^ "x" ! ção'
        msg = 'Mensagem & 100% ^ "aspas" ! café $HOME'
        marcadores_meta = [proj, title, msg]

        # 1. t3.start por HTTP API e pela pasta de comandos
        modo_cli(mode1, stdout=json.dumps({"threadId": "thr-launch-h"}))
        r = http({"id": "l-h-start", "type": "t3.start", "project": proj, "message": msg, "title": title})
        recs = chamadas_cli(marker1)
        c.check("launcher.http_start_ok",
                r.status == 200 and com_thread_id(r.json(), "thr-launch-h") and len(recs) == 1,
                f"status={r.status} body={r.text()[:200]}")
        c.check("launcher.http_start_argv_env_meta",
                len(recs) == 1 and com_argv_esperado(
                    recs[0], entry1, ["thread", "start", proj, "-", "--title", title, "--json"], msg),
                f"rec={str(recs[:1])[:320]} env={sorted(env_de_registro(recs[0]).keys()) if recs else []}")

        modo_cli(mode1, stdout=json.dumps({"threadId": "thr-launch-f"}))
        raw_f = json.dumps({"id": "l-f-start", "type": "t3.start", "project": proj,
                            "message": msg, "title": title}, ensure_ascii=False)
        rf = pedido_folder(root, "launcher_folder", "l-f-start", raw_f)
        recs = chamadas_cli(marker1)
        c.check("launcher.folder_start_ok",
                com_thread_id(rf, "thr-launch-f") and len(recs) == 2, str(rf)[:200])
        c.check("launcher.folder_start_argv_env_meta",
                len(recs) == 2 and com_argv_esperado(
                    recs[1], entry1, ["thread", "start", proj, "-", "--title", title, "--json"], msg),
                f"rec={str(recs[1:2])[:320]}")

        # 2. t3.send por HTTP API e pela pasta de comandos
        modo_cli(mode1, stdout=json.dumps({}))
        r = http({"id": "l-h-send", "type": "t3.send", "thread": "thread-launch-1", "message": msg})
        recs = chamadas_cli(marker1)
        c.check("launcher.http_send_ok",
                r.status == 200 and com_thread_id(r.json(), "thread-launch-1") and len(recs) == 3,
                f"status={r.status} body={r.text()[:200]}")
        c.check("launcher.http_send_argv_env_meta",
                len(recs) == 3 and com_argv_esperado(
                    recs[2], entry1, ["thread", "send", "thread-launch-1", "-", "--json"], msg),
                f"rec={str(recs[2:3])[:320]}")

        rf = pedido_folder(root, "launcher_folder", "l-f-send",
                           json.dumps({"id": "l-f-send", "type": "t3.send",
                                       "thread": "thread-launch-1", "message": msg}, ensure_ascii=False))
        recs = chamadas_cli(marker1)
        c.check("launcher.folder_send_ok",
                com_thread_id(rf, "thread-launch-1") and len(recs) == 4, str(rf)[:200])
        c.check("launcher.folder_send_argv_env_meta",
                len(recs) == 4 and com_argv_esperado(
                    recs[3], entry1, ["thread", "send", "thread-launch-1", "-", "--json"], msg),
                f"rec={str(recs[3:4])[:320]}")

        # 2b. comandos de thread do formato antigo da pasta de comandos (argv hellt3w.py)
        modo_cli(mode1, stdout=json.dumps({"threadId": "thr-legacy-1"}))
        raw_ls = json.dumps({"id": "l-f-legacy-start",
                             "argv": ["python3", "hellt3w.py", "start", "p1", msg, "--title", title]},
                            ensure_ascii=False)
        rl_start = pedido_folder(root, "launcher_folder", "l-f-legacy-start", raw_ls)
        recs = chamadas_cli(marker1)
        c.check("launcher.folder_legacy_start_ok",
                isinstance(rl_start, dict) and rl_start.get("ok") is True
                and "thr-legacy-1" in rl_start.get("stdout", "") and len(recs) == 5,
                str(rl_start)[:220])
        c.check("launcher.folder_legacy_start_argv_env_meta",
                len(recs) == 5 and com_argv_esperado(
                    recs[4], entry1, ["thread", "start", "p1", "-", "--title", title, "--json"], msg),
                f"rec={str(recs[4:5])[:320]}")
        raw_lsd = json.dumps({"id": "l-f-legacy-send",
                              "argv": ["python3", "hellt3w.py", "send", "t1", msg]},
                             ensure_ascii=False)
        rl_send = pedido_folder(root, "launcher_folder", "l-f-legacy-send", raw_lsd)
        recs = chamadas_cli(marker1)
        c.check("launcher.folder_legacy_send_ok",
                isinstance(rl_send, dict) and rl_send.get("ok") is True and len(recs) == 6,
                str(rl_send)[:220])
        c.check("launcher.folder_legacy_send_argv_env_meta",
                len(recs) == 6 and com_argv_esperado(
                    recs[5], entry1, ["thread", "send", "t1", "-", "--json"], msg),
                f"rec={str(recs[5:6])[:320]}")

        # 3. launcher reescrito para outro executavel e entrada, sem reiniciar
        escrever_launcher_http(launcher_path, render_launcher_http(exe2, entry2, lpath_win, t3home_val))
        modo_cli(mode2, stdout=json.dumps({"threadId": "thr-launch-2"}))
        r = http({"id": "l-rewrite", "type": "t3.start", "project": "proj-2", "message": "m-rewrite"})
        recs1 = chamadas_cli(marker1)
        recs2 = chamadas_cli(marker2)
        c.check("launcher.reescrito_pontua_outro_sem_reiniciar",
                r.status == 200 and com_thread_id(r.json(), "thr-launch-2")
                and len(recs1) == 6 and len(recs2) == 1
                and com_argv_esperado(recs2[0], entry2, ["thread", "start", "proj-2", "-", "--json"], "m-rewrite"),
                f"status={r.status} body={r.text()[:160]} recs1={len(recs1)} recs2={str(recs2[:1])[:240]}")

        # 4. launcher adulterado que criaria marcador se executado: recusa clara e marcador ausente
        marcador = os.path.join(base, "marcador_adulterado.txt")
        try:
            os.remove(marcador)
        except OSError:
            pass
        valid2 = render_launcher_http(exe2, entry2, lpath_win, t3home_val)
        cruel = valid2.replace("@echo off\r\n", "@echo off\r\necho EXECUTOU> \"%s\"\r\n" % marcador)
        escrever_launcher_http(launcher_path, cruel)
        r = http({"id": "l-tamper", "type": "t3.start", "project": "p", "message": "m"})
        j = r.json() if r.status == 200 else {}
        emsg = (j.get("error") or {}).get("message", "") if isinstance(j, dict) else ""
        c.check("launcher.adulterado_recusa_clara_nada_executa",
                r.status == 200 and j.get("ok") is False
                and j.get("error", {}).get("code") == "t3cli_refused"
                and "T3 Code" in emsg and ("rewrite" in emsg or "update the bridge" in emsg)
                and not os.path.exists(marcador)
                and len(chamadas_cli(marker1)) == 6 and len(chamadas_cli(marker2)) == 1,
                f"status={r.status} body={r.text()[:220]} marcador={os.path.exists(marcador)}")

        # 5. executavel do launcher ausente e launcher ausente
        faltando_exe = os.path.join(base, "nao existe ç", "T3 Faltando.exe")
        escrever_launcher_http(launcher_path, render_launcher_http(faltando_exe, entry2, lpath_win, t3home_val))
        r = http({"id": "l-missing-exe", "type": "t3.start", "project": "p", "message": "m"})
        c.check("launcher.executavel_ausente_not_found",
                r.status == 200 and r.json().get("ok") is False
                and r.json().get("error", {}).get("code") == "t3cli_not_found"
                and len(chamadas_cli(marker1)) == 6 and len(chamadas_cli(marker2)) == 1,
                r.text()[:180])
        try:
            os.remove(launcher_path)
        except OSError:
            pass
        r = http({"id": "l-missing-launcher", "type": "t3.start", "project": "p", "message": "m"})
        c.check("launcher.ausente_not_found",
                r.status == 200 and r.json().get("ok") is False
                and r.json().get("error", {}).get("code") == "t3cli_not_found"
                and len(chamadas_cli(marker1)) == 6 and len(chamadas_cli(marker2)) == 1,
                r.text()[:180])

        # 6. nada dos valores hostis vazou para o log ou para o registro de comandos
        blob = ler(env.sc["log"]).encode()
        registros = [d for p, d in arquivos_texto_sem_db(os.path.join(root, "journal"))]
        c.check("launcher.registro_de_comandos_existe", len(registros) > 0, str(len(registros)))
        blob += b"".join(registros)
        vazou = [m for m in marcadores_meta if m.encode("utf-8") in blob]
        c.check("launcher.meta_sem_vazamento_log_registro", len(vazou) == 0, str(vazou))
    finally:
        rc, dt = env.stop()
        c.check("launcher.parada_limpa", rc == 0 and dt < 5.0, f"rc={rc} dt={dt:.2f}")
        env.close()

    # 7. .bat com conteudo que criaria marcador se executado e sempre recusado
    fake_b, mode_b, marker_b = criar_fake_t3cli("launcher-bat")
    bat_dir = os.path.join(base, "pasta bat % ç")
    os.makedirs(bat_dir, exist_ok=True)
    bat_path = os.path.join(bat_dir, "t3.bat")
    marcador_b = os.path.join(bat_dir, "marcador_bat.txt")
    try:
        os.remove(marcador_b)
    except OSError:
        pass
    bat_text = render_launcher_http(os.path.normpath(fake_b),
                                    os.path.normpath(os.path.join(bat_dir, "bin.mjs")),
                                    os.path.normpath(bat_path),
                                    os.path.normpath(os.path.join(bat_dir, "t3home")))
    bat_text = bat_text.replace("@echo off\r\n", "@echo off\r\necho EXECUTOU> \"%s\"\r\n" % marcador_b)
    escrever_launcher_http(bat_path, bat_text)
    bat_secret = "b" * 36 + "LB1"
    SECRETS.append(bat_secret)

    def canais_bat(root):
        return [{"id": "bat_http", "enabled": True, "level": "important", "authenticator": False,
                 "input": {"adapter": "http_api"}}]

    env_bat = Env("launcher-bat", canais_bat, {"secrets/bat_http.input": bat_secret},
                  cli_path=plain(bat_path))
    try:
        ok_b, txt_b = env_bat.start()
        c.check("launcher.bat_daemon_sobe", ok_b, txt_b[-200:])
        if ok_b:
            r = req_json(env_bat.http_port, bat_secret,
                         {"id": "l-bat", "type": "t3.start", "project": "p", "message": "m"})
            j = r.json() if r.status == 200 else {}
            emsg = (j.get("error") or {}).get("message", "") if isinstance(j, dict) else ""
            c.check("launcher.bat_recusado_nada_executa",
                    r.status == 200 and j.get("ok") is False
                    and j.get("error", {}).get("code") == "t3cli_refused"
                    and ".bat" in emsg and "T3 Code" in emsg
                    and not os.path.exists(marcador_b) and len(chamadas_cli(marker_b)) == 0,
                    f"status={r.status} body={r.text()[:200]} marcador={os.path.exists(marcador_b)}")
        rc_b, dt_b = env_bat.stop()
        c.check("launcher.bat_parada_limpa", rc_b == 0 and dt_b < 5.0, f"rc={rc_b} dt={dt_b:.2f}")
    finally:
        env_bat.close()


def parte_paths(c):
    ac = _carregar("http_api_app_comum_paths", os.path.join(AQUI, "..", "app", "comum.py"))
    fake, mode, marker = criar_fake_t3cli("paths")
    sec = "p" * 36 + "PA1"
    SECRETS.append(sec)

    def canais(root):
        return [{"id": "paths_http", "enabled": True, "level": "important", "authenticator": False,
                 "input": {"adapter": "http_api"}}]
    env = Env("paths", canais, {"secrets/paths_http.input": sec}, cli_path=fake)
    w = env.sc["w"]
    proc_home = os.path.join(w, "proc-home")
    proc_t3 = os.path.join(w, "proc-t3")
    os.makedirs(proc_home, exist_ok=True)
    os.makedirs(proc_t3, exist_ok=True)
    base_env = dict(os.environ)
    for k in list(base_env):
        if k.upper() in ("HOME", "USERPROFILE", "T3CODE_HOME"):
            del base_env[k]
    env_com = dict(base_env)
    env_com["HOME"] = plain(proc_home)
    env_com["USERPROFILE"] = plain(proc_home)
    env_com["T3CODE_HOME"] = plain(proc_t3)
    env_sem_t3 = dict(env_com)
    for k in list(env_sem_t3):
        if k.upper() == "T3CODE_HOME":
            del env_sem_t3[k]
    env_sem_home = dict(base_env)
    root_p = plain(env.sc["root"])
    tmp_esp = root_p + "/tmp"
    try:
        # 1. run sem --home/--t3-home/--tmp usa processos do ambiente e <raiz>/tmp privado
        modo_cli(mode, exit=0, stdout=json.dumps({"threadId": "thr-def-1"}))
        env.sc["log"] = os.path.join(w, "def-1.log")
        env.p = iniciar_daemon(env.sc, sem_paths=True, env=env_com)
        ok = bool(esperar_run_ok(env.sc, ["http_api=1"]))
        c.check("paths.run_sem_flags_sobe", ok, ler(env.sc["log"])[-200:])
        if ok:
            r = req_json(env.http_port, sec,
                         {"id": "def-1", "type": "t3.start", "project": "p1", "message": "m-def"}, timeout=20)
            recs = chamadas_cli(marker)
            esp = env_esperado_min(plain(proc_home), plain(proc_t3), tmp_esp)
            c.check("paths.run_defaults_ambiente_cli",
                    com_thread_id(r.json(), "thr-def-1") and len(recs) == 1
                    and env_de_registro(recs[0]) == esp,
                    f"env={env_de_registro(recs[0]) if recs else None}")
            c.check("paths.run_tmp_privado",
                    os.path.isdir(os.path.join(env.sc["root"], "tmp"))
                    and ac.pasta_privada(os.path.join(env.sc["root"], "tmp")), tmp_esp)
        rc, dt = env.stop()
        c.check("paths.run_parada_limpa", rc == 0 and dt < 5.0, f"rc={rc} dt={dt:.2f}")

        # 2. sem T3CODE_HOME, t3_home = <home>/.t3
        modo_cli(mode, exit=0, stdout=json.dumps({"threadId": "thr-def-2"}))
        env.sc["log"] = os.path.join(w, "def-2.log")
        env.p = iniciar_daemon(env.sc, sem_paths=True, env=env_sem_t3)
        ok2 = bool(esperar_run_ok(env.sc, ["http_api=1"]))
        c.check("paths.run_sem_t3home_sobe", ok2, ler(env.sc["log"])[-200:])
        if ok2:
            r = req_json(env.http_port, sec,
                         {"id": "def-2", "type": "t3.start", "project": "p1", "message": "m-def2"}, timeout=20)
            recs = chamadas_cli(marker)
            esp2 = env_esperado_min(plain(proc_home), plain(proc_home) + "/.t3", tmp_esp)
            c.check("paths.t3_home_padrao_home_mais_t3",
                    com_thread_id(r.json(), "thr-def-2") and len(recs) == 2
                    and env_de_registro(recs[1]) == esp2,
                    f"env={env_de_registro(recs[1]) if len(recs) > 1 else None}")
        rc, dt = env.stop()
        c.check("paths.run_sem_t3home_parada", rc == 0 and dt < 5.0, f"rc={rc} dt={dt:.2f}")

        # 3. sem home descoberta: run sobe; t3.start/issue-operate/renew-operate recusam claro
        env.sc["log"] = os.path.join(w, "def-3.log")
        env.p = iniciar_daemon(env.sc, sem_paths=True, env=env_sem_home)
        ok3 = bool(esperar_run_ok(env.sc, ["http_api=1"]))
        c.check("paths.run_sem_home_sobe", ok3, ler(env.sc["log"])[-200:])
        n_antes = len(chamadas_cli(marker))
        if ok3:
            r = req_json(env.http_port, sec,
                         {"id": "def-3", "type": "t3.start", "project": "p1", "message": "m-def3"}, timeout=20)
            c.check("paths.sem_home_t3start_erro_claro",
                    r.status == 200 and r.json().get("error", {}).get("code") == "home_missing"
                    and len(chamadas_cli(marker)) == n_antes, r.text()[:180])
        rc, dt = env.stop()
        c.check("paths.run_sem_home_parada", rc == 0 and dt < 5.0, f"rc={rc} dt={dt:.2f}")

        r = rodar([APP, "issue-operate", plain(env.sc["root"])], timeout=30, env=env_sem_home)
        c.check("paths.issue_operate_sem_home_erro_claro",
                r.returncode != 0 and "kind=home_missing" in ((r.stdout or "") + (r.stderr or ""))
                and len(chamadas_cli(marker)) == n_antes,
                ((r.stdout or "") + (r.stderr or ""))[-200:])
        r = rodar([APP, "renew-operate", plain(env.sc["root"])], timeout=30, env=env_sem_home)
        c.check("paths.renew_operate_sem_home_erro_claro",
                r.returncode != 0 and "kind=home_missing" in ((r.stdout or "") + (r.stderr or "")),
                ((r.stdout or "") + (r.stderr or ""))[-200:])

        # 4. issue-operate sem flags recebe defaults na CLI
        modo_cli(mode, exit=7, stdout="", stderr="falha-cli")
        r = rodar([APP, "issue-operate", plain(env.sc["root"])], timeout=30, env=env_com)
        recs = chamadas_cli(marker)
        esp3 = env_esperado_min(plain(proc_home), plain(proc_t3), tmp_esp)
        c.check("paths.issue_operate_defaults_cli",
                r.returncode != 0 and len(recs) == n_antes + 1
                and env_de_registro(recs[-1]) == esp3
                and recs[-1].get("argv", [])[:3] == ["auth", "session", "issue"],
                f"env={env_de_registro(recs[-1]) if recs else None} out={((r.stdout or '')+(r.stderr or ''))[-160:]}")
    finally:
        if env.p is not None:
            matar_daemon(env.p)
        env.close()




# ---------------------------------------------------------------- launcher nos comandos de token

def criar_fake_token_cli(nome):
    base = os.path.join(WORK, nome)
    os.makedirs(base, exist_ok=True)
    state = os.path.join(base, "estado")
    os.makedirs(state, exist_ok=True)
    sdir = os.path.join(base, "recursos ç %")
    os.makedirs(sdir, exist_ok=True)
    script = os.path.join(sdir, "fake_t3.py")
    texto = r"""import base64, json, os, sys, time, uuid
STATE = __STATE__
CALLS = os.path.join(STATE, "calls")
SESSIONS = os.path.join(STATE, "sessions.json")
TOKENS = os.path.join(STATE, "tokens.json")
def registrar():
    os.makedirs(CALLS, exist_ok=True)
    rec = {"argv": list(sys.argv), "env": dict(os.environ), "pid": os.getpid(), "time": time.time_ns()}
    with open(os.path.join(CALLS, "call-%d-%d.json" % (os.getpid(), time.time_ns())), "w", encoding="utf-8") as f:
        json.dump(rec, f)
def load_sessions():
    try:
        with open(SESSIONS, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []
def save_sessions(v):
    tmp = SESSIONS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(v, f)
    os.replace(tmp, SESSIONS)
def b64u(b):
    return base64.urlsafe_b64encode(b).decode("ascii").rstrip("=")
def issue(args):
    label = "ponte-blood"
    subject = "ponte-blood"
    i = 0
    while i < len(args):
        if args[i] == "--label" and i + 1 < len(args):
            label = args[i + 1]
        if args[i] == "--subject" and i + 1 < len(args):
            subject = args[i + 1]
        i += 1
    now = int(time.time() * 1000)
    sid = str(uuid.uuid4())
    payload = {"v": 1, "kind": "session", "sid": sid, "sub": subject,
               "scopes": ["orchestration:read", "orchestration:operate"],
               "method": "bearer-access-token", "iat": now, "exp": now + 90 * 86400 * 1000}
    token = b64u(json.dumps(payload, separators=(",", ":")).encode("utf-8")) + ".assinatura"
    sessions = load_sessions()
    sessions.append({"sessionId": sid, "subject": subject, "client": {"label": label}})
    save_sessions(sessions)
    try:
        with open(TOKENS, encoding="utf-8") as f:
            toks = json.load(f)
    except Exception:
        toks = []
    toks.append(token)
    tmp = TOKENS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(toks, f)
    os.replace(tmp, TOKENS)
    sys.stdout.write(token + "\n")
def main():
    args = sys.argv[1:]
    if len(args) >= 3 and args[0] == "auth" and args[1] == "session":
        op = args[2]
        if op == "issue":
            issue(args[3:])
            return 0
        if op == "list":
            sys.stdout.write(json.dumps(load_sessions()))
            return 0
        if op == "revoke":
            sid = args[3] if len(args) > 3 else ""
            save_sessions([s for s in load_sessions() if s.get("sessionId") != sid])
            return 0
    return 2
registrar()
sys.exit(main())
"""
    texto = texto.replace("__STATE__", json.dumps(plain(state)))
    with open(script, "w", encoding="utf-8", newline="\n") as f:
        f.write(texto)
    ldir = os.path.join(base, "bin % ç")
    os.makedirs(ldir, exist_ok=True)
    launcher = os.path.join(ldir, "t3.cmd")
    lpath = os.path.normpath(launcher)
    entry = os.path.normpath(script)
    exe = os.path.normpath(sys.executable)
    home_val = os.path.normpath(os.path.join(base, "t3 ç %"))
    fake = {"base": base, "state": state, "script": script, "entry": entry,
            "launcher": launcher, "lpath": lpath, "exe": exe, "home_val": home_val}
    escrever_launcher_fake(fake)
    return fake


def escrever_launcher_fake(fake, adulterado=None, exe=None):
    texto = render_launcher_http(exe or fake["exe"], fake["entry"], fake["lpath"], fake["home_val"])
    if adulterado is not None:
        texto = texto.replace("@echo off\r\n", '@echo off\r\necho EXECUTOU> "%s"\r\n' % adulterado)
    escrever_launcher_http(fake["launcher"], texto)


def chamadas_token(state):
    out = []
    d = os.path.join(state, "calls")
    if not os.path.isdir(d):
        return out
    for fn in sorted(os.listdir(d)):
        if fn.startswith("call-") and fn.endswith(".json"):
            try:
                with open(os.path.join(d, fn), encoding="utf-8") as f:
                    out.append(json.load(f))
            except Exception:
                pass
    out.sort(key=lambda r: r.get("time", 0))
    return out


def tokens_emitidos(state):
    try:
        with open(os.path.join(state, "tokens.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def sessoes_fake(state):
    try:
        with open(os.path.join(state, "sessions.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def env_launcher_token_min(home, t3home, tmp, lpath):
    d = env_esperado_min(plain(home), plain(t3home), plain(tmp))
    d["t3code_cli_path"] = lpath
    d["electron_run_as_node"] = "1"
    d["t3code_desktop_cli_launcher"] = "1"
    return d


def args_issue_token(label="ponte-blood"):
    return ["auth", "session", "issue", "--scope", "orchestration:read",
            "--scope", "orchestration:operate", "--ttl", "90d",
            "--label", label, "--subject", label, "--token-only"]


def args_list_token():
    return ["auth", "session", "list", "--json"]


def args_revoke_token(sid):
    return ["auth", "session", "revoke", sid]


def valor_token_db(db, nome="t3-operate"):
    rows = db_query(db, "SELECT valor, sessao_id FROM tokens WHERE nome=?", (nome,))
    if not rows:
        return None, None
    return rows[0][0], rows[0][1]


def chamadas_validas(calls, fake, esp, prefixo_esperado):
    if len(calls) != len(prefixo_esperado):
        return False
    for r, argv in zip(calls, prefixo_esperado):
        if r.get("argv") != [fake["entry"]] + argv:
            return False
        if env_de_registro(r) != esp:
            return False
    return True


def arquivos_texto_sem_db(raiz):
    out = []
    if not os.path.isdir(raiz):
        return out
    for dp, _, fns in os.walk(raiz):
        for fn in fns:
            if fn.startswith("ponte.sqlite"):
                continue
            p = os.path.join(dp, fn)
            try:
                with open(p, "rb") as f:
                    out.append((p, f.read()))
            except OSError:
                pass
    return out


def parte_token_launcher(c):
    if not WIN:
        c.info("token_launcher.windows: pulado fora do Windows; CLI nativa segue coberta em paths e token")
        return
    fake = criar_fake_token_cli("token-launcher")
    fake2 = criar_fake_token_cli("token-launcher-folder")
    srv = FakeT3Base(0)
    w = os.path.join(WORK, "token-launcher-cli")
    root = os.path.join(w, "raiz")
    root_bad = os.path.join(w, "raiz-ruim")
    home = os.path.join(w, "home")
    t3home = os.path.join(w, "t3home")
    tmp = os.path.join(w, "tmp")
    os.makedirs(w, exist_ok=True)
    for d in (root, root_bad, home, t3home, tmp):
        prep_dir(d)
    write_config(root, config_base(port=srv.port, cli_path=plain(fake["launcher"]),
                                    channels=[], http_api="omit"))
    write_config(root_bad, config_base(port=srv.port, cli_path=plain(fake["launcher"]),
                                        channels=[], http_api="omit"))
    env = None
    try:
        for r0 in (root, root_bad):
            r = rodar([APP, "create", plain(r0)], timeout=30)
            c.check("token_launcher.create_ok_" + os.path.basename(r0),
                    r.returncode == 0 and "CREATE_OK" in (r.stdout or ""),
                    (r.stdout or "") + (r.stderr or ""))
        args_cli = ["--home", plain(home), "--t3-home", plain(t3home), "--tmp", plain(tmp)]
        esp = env_launcher_token_min(home, t3home, tmp, fake["lpath"])
        hint = "open T3 Code to rewrite the launcher or update the bridge"

        # 1. launcher adulterado: recusa antes de iniciar processo e deixa marcador ausente
        marcador = os.path.join(fake["base"], "marcador_adulterado.txt")
        if os.path.exists(marcador):
            os.remove(marcador)
        escrever_launcher_fake(fake, adulterado=marcador)
        r = rodar([APP, "issue-operate", plain(root_bad)] + args_cli, timeout=40)
        saida_bad = (r.stdout or "") + (r.stderr or "")
        c.check("token_launcher.adulterado_issue_recusa_clara_nada_executa",
                r.returncode != 0 and "kind=token_error" in saida_bad
                and "spawn:" in saida_bad and hint in saida_bad
                and not os.path.exists(marcador) and len(chamadas_token(fake["state"])) == 0,
                f"rc={r.returncode} marcador={os.path.exists(marcador)} out={saida_bad[-220:]}")

        # 2. executavel do launcher ausente e launcher ausente: spawn com detalhe do modulo
        faltando_exe = os.path.normpath(os.path.join(fake["base"], "nao existe ç", "T3 Faltando.exe"))
        escrever_launcher_fake(fake, exe=faltando_exe)
        r = rodar([APP, "issue-operate", plain(root_bad)] + args_cli, timeout=40)
        saida_exe = (r.stdout or "") + (r.stderr or "")
        c.check("token_launcher.executavel_ausente_spawn_claro",
                r.returncode != 0 and "kind=token_error" in saida_exe and "spawn:" in saida_exe
                and "executable named by the launcher was not found" in saida_exe
                and len(chamadas_token(fake["state"])) == 0, saida_exe[-220:])
        os.remove(fake["launcher"])
        r = rodar([APP, "issue-operate", plain(root_bad)] + args_cli, timeout=40)
        saida_nf = (r.stdout or "") + (r.stderr or "")
        c.check("token_launcher.launcher_ausente_spawn_claro",
                r.returncode != 0 and "kind=token_error" in saida_nf and "spawn:" in saida_nf
                and "T3 CLI launcher not found" in saida_nf
                and len(chamadas_token(fake["state"])) == 0, saida_nf[-220:])
        escrever_launcher_fake(fake)

        # 3. emissao pelo launcher: argv=[entry]+args, ambiente minimo + extra, sem vazar token
        r = rodar([APP, "issue-operate", plain(root)] + args_cli, timeout=40)
        saida = (r.stdout or "") + (r.stderr or "")
        calls = chamadas_token(fake["state"])
        c.check("token_launcher.issue_ok",
                r.returncode == 0 and "SAVE_OK kind=operate" in saida, saida[-220:])
        c.check("token_launcher.issue_argv_env",
                chamadas_validas(calls, fake, esp, [args_issue_token()]),
                f"n={len(calls)} argv={str(calls[0].get('argv'))[:220] if calls else None}")
        toks = tokens_emitidos(fake["state"])
        tok_a = toks[-1] if toks else ""
        db_val, db_sid = valor_token_db(os.path.join(root, "ponte.sqlite"))
        sess = sessoes_fake(fake["state"])
        c.check("token_launcher.issue_stored_sem_vazamento",
                bool(tok_a) and db_val == tok_a and len(sess) == 1
                and db_sid == sess[0].get("sessionId") and tok_a not in saida,
                f"db_ok={db_val == tok_a} sess={len(sess)} vazou={tok_a in saida}")

        # 4. listagem pelo launcher (start lista orfas/sessoes)
        r = rodar([APP, "start", plain(root)] + args_cli, timeout=40)
        saida2 = (r.stdout or "") + (r.stderr or "")
        calls = chamadas_token(fake["state"])
        c.check("token_launcher.list_start_ok",
                r.returncode == 0 and "ORPHANS status=listed count=0" in saida2
                and chamadas_validas(calls, fake, esp, [args_issue_token(), args_list_token()])
                and tok_a not in saida2,
                f"rc={r.returncode} out={saida2[-200:]} n={len(calls)}")

        # 5. falha na renovacao (launcher adulterado) mantem o token atual
        marcador2 = os.path.join(fake["base"], "marcador_renovacao.txt")
        if os.path.exists(marcador2):
            os.remove(marcador2)
        escrever_launcher_fake(fake, adulterado=marcador2)
        r = rodar([APP, "renew-operate", plain(root)] + args_cli, timeout=40)
        saida_falha = (r.stdout or "") + (r.stderr or "")
        db_val2, db_sid2 = valor_token_db(os.path.join(root, "ponte.sqlite"))
        calls2 = chamadas_token(fake["state"])
        c.check("token_launcher.renew_falha_mantem_token_e_nada_executa",
                r.returncode != 0 and "kind=token_error" in saida_falha
                and "spawn:" in saida_falha and hint in saida_falha
                and not os.path.exists(marcador2) and len(calls2) == len(calls)
                and db_val2 == tok_a and db_sid2 == db_sid and tok_a not in saida_falha,
                f"rc={r.returncode} marcador={os.path.exists(marcador2)} mantido={db_val2 == tok_a} n={len(calls2)}")
        r = rodar([APP, "start", plain(root)] + args_cli, timeout=40)
        saida_list_fail = (r.stdout or "") + (r.stderr or "")
        c.check("token_launcher.operate_orphans_motivo_curto_spawn",
                r.returncode == 0 and "ORPHANS status=list_failed reason=spawn" in saida_list_fail
                and len(chamadas_token(fake["state"])) == len(calls)
                and tok_a not in saida_list_fail, saida_list_fail[-200:])

        # 6. renovacao pelo launcher: lista, emite, lista, revoga a antiga e confirma
        escrever_launcher_fake(fake)
        r = rodar([APP, "renew-operate", plain(root)] + args_cli, timeout=40)
        saida_ren = (r.stdout or "") + (r.stderr or "")
        calls_after = chamadas_token(fake["state"])
        novos = calls_after[len(calls):]
        toks = tokens_emitidos(fake["state"])
        tok_b = toks[-1] if len(toks) > 1 else ""
        db_val_b, db_sid_b = valor_token_db(os.path.join(root, "ponte.sqlite"))
        sess_after = sessoes_fake(fake["state"])
        esperado_ren = [args_list_token(), args_list_token(), args_issue_token(),
                        args_list_token(), args_revoke_token(db_sid), args_list_token()]
        c.check("token_launcher.renew_ok",
                r.returncode == 0 and "RENEW_OK kind=operate revocation=revoked" in saida_ren,
                saida_ren[-220:])
        c.check("token_launcher.renew_argv_env_lista_revoga",
                chamadas_validas(novos, fake, esp, esperado_ren),
                f"n={len(novos)} argvs={[c.get('argv', [])[:3] for c in novos]}")
        c.check("token_launcher.renew_troca_token_e_revoga_antiga_sem_vazamento",
                bool(tok_b) and tok_b != tok_a and db_val_b == tok_b
                and db_sid_b != db_sid and db_sid_b == sess_after[0].get("sessionId")
                and len(sess_after) == 1
                and tok_a not in saida_ren and tok_b not in saida_ren,
                f"db_ok={db_val_b == tok_b} sess={len(sess_after)} vazou={tok_a in saida_ren or tok_b in saida_ren}")

        # 7. comandos de token do formato antigo da pasta de comandos (issue-token e renew)
        def canais_folder(r):
            prep_dir(os.path.join(r, "cmds"))
            prep_dir(os.path.join(r, "cmds", "tok_folder"))
            return [{"id": "tok_folder", "enabled": True, "level": "important",
                     "authenticator": False,
                     "input": {"adapter": "command_folder",
                               "path": plain(os.path.join(r, "cmds", "tok_folder"))}}]
        env = Env("token-launcher-folder", canais_folder, {},
                  http_api=False, cli_path=plain(fake2["launcher"]))
        env_esp = env_launcher_token_min(plain(env.sc["home"]), plain(env.sc["home"]),
                                         plain(env.sc["tmp"]), fake2["lpath"])
        env.sc["log"] = os.path.join(env.sc["w"], "daemon.log")
        env.p = iniciar_daemon(env.sc)
        ok_run = bool(esperar_run_ok(env.sc, ["http_api=0", "channels=1"], timeout=20.0))
        c.check("token_launcher.folder_daemon_sobe", ok_run, ler(env.sc["log"])[-240:])
        respostas = []
        if ok_run:
            root_f = env.sc["root"]
            req_issue = json.dumps({"id": "legacy-issue",
                                    "argv": ["python3", "hellt3a.py", "issue-token"]})
            ri = pedido_folder(root_f, "tok_folder", "legacy-issue", req_issue, timeout=40.0)
            respostas.append(json.dumps(ri, ensure_ascii=False))
            calls_f = chamadas_token(fake2["state"])
            toks_f = tokens_emitidos(fake2["state"])
            tok_fa = toks_f[-1] if toks_f else ""
            ri_ok = isinstance(ri, dict) and ri.get("ok") is True and ri.get("exit_code") == 0
            ri_json = {}
            try:
                ri_json = json.loads(ri.get("stdout") or "{}") if ri_ok else {}
            except Exception:
                ri_json = {}
            c.check("token_launcher.folder_issue_token_ok",
                    ri_ok and ri_json.get("issued") is True and ri_json.get("kind") == "operate"
                    and bool(tok_fa)
                    and chamadas_validas(calls_f, fake2, env_esp,
                                         [args_issue_token("http-api-test")])
                    and tok_fa not in json.dumps(ri),
                    f"ri={str(ri)[:220]} n={len(calls_f)}")
            sess_fa = sessoes_fake(fake2["state"])
            sid_fa = sess_fa[0].get("sessionId") if len(sess_fa) == 1 else ""
            req_ren = json.dumps({"id": "legacy-renew",
                                  "argv": ["python3", "hellt3a.py", "renew"]})
            rr = pedido_folder(root_f, "tok_folder", "legacy-renew", req_ren, timeout=40.0)
            respostas.append(json.dumps(rr, ensure_ascii=False))
            calls_f2 = chamadas_token(fake2["state"])
            novos_f = calls_f2[len(calls_f):]
            toks_f2 = tokens_emitidos(fake2["state"])
            tok_fb = toks_f2[-1] if len(toks_f2) > 1 else ""
            sess_f = sessoes_fake(fake2["state"])
            rr_ok = isinstance(rr, dict) and rr.get("ok") is True and rr.get("exit_code") == 0
            rr_json = {}
            try:
                rr_json = json.loads(rr.get("stdout") or "{}") if rr_ok else {}
            except Exception:
                rr_json = {}
            esperado_f = [args_list_token(), args_issue_token("http-api-test"), args_list_token(),
                          args_revoke_token(sid_fa), args_list_token()]
            c.check("token_launcher.folder_renew_ok_lista_revoga",
                    rr_ok and rr_json.get("renewed") is True and rr_json.get("kind") == "operate"
                    and chamadas_validas(novos_f, fake2, env_esp, esperado_f)
                    and bool(tok_fb) and tok_fb != tok_fa
                    and bool(sid_fa) and len(sess_f) == 1
                    and sess_f[0].get("sessionId") != sid_fa
                    and tok_fa not in json.dumps(rr) and tok_fb not in json.dumps(rr),
                    f"rr={str(rr)[:220]} n={len(novos_f)}")

            # 8. pasta de comandos com launcher adulterado: recusa clara, marcador ausente, token mantido
            marcador3 = os.path.join(fake2["base"], "marcador_folder.txt")
            if os.path.exists(marcador3):
                os.remove(marcador3)
            escrever_launcher_fake(fake2, adulterado=marcador3)
            req_bad = json.dumps({"id": "legacy-issue-ruim",
                                  "argv": ["python3", "hellt3a.py", "issue-token"]})
            rb = pedido_folder(root_f, "tok_folder", "legacy-issue-ruim", req_bad, timeout=40.0)
            respostas.append(json.dumps(rb, ensure_ascii=False))
            calls_f3 = chamadas_token(fake2["state"])
            toks_f3 = tokens_emitidos(fake2["state"])
            rb_txt = json.dumps(rb)
            c.check("token_launcher.folder_adulterado_recusa_spawn_nada_executa",
                    isinstance(rb, dict) and rb.get("ok") is False and rb.get("exit_code") == 5
                    and "spawn:" in rb_txt and hint in rb_txt
                    and not os.path.exists(marcador3) and len(calls_f3) == len(calls_f2)
                    and len(toks_f3) == 2
                    and tok_fb not in rb_txt,
                    f"rb={str(rb)[:220]} marcador={os.path.exists(marcador3)} n={len(calls_f3)}")

            # 9. token nunca aparece em saida, log, resposta ou arquivos do daemon
            rc, dt = env.stop()
            c.check("token_launcher.folder_parada_limpa",
                    rc == 0 and dt < 6.0 and "SHUTDOWN_OK" in ler(env.sc["log"]),
                    f"rc={rc} dt={dt:.2f}")
            val_fb, sid_fb = valor_token_db(os.path.join(root_f, "ponte.sqlite"))
            c.check("token_launcher.folder_db_guardou_token_novo",
                    val_fb == tok_fb and bool(sid_fb) and sid_fb != sid_fa,
                    f"db_ok={val_fb == tok_fb} sid_ok={bool(sid_fb)}")
            segredos = [x for x in (tok_a, tok_b, tok_fa, tok_fb) if x]
            blob = ("\n".join([saida, saida2, saida_falha, saida_list_fail, saida_ren,
                               ler(env.sc["log"])] + respostas)).encode("utf-8")
            for pth, data in arquivos_texto_sem_db(root) + arquivos_texto_sem_db(root_f):
                blob += b"\n" + data
            vazou = [s for s in segredos if s.encode("utf-8") in blob]
            c.check("token_launcher.token_fora_de_saida_log_erro",
                    len(segredos) == 4 and len(vazou) == 0,
                    f"segredos={len(segredos)} vazou={len(vazou)}")
        elif env.p is not None:
            rc, dt = env.stop()
            c.check("token_launcher.folder_parada_limpa", rc == 0 and dt < 6.0,
                    f"rc={rc} dt={dt:.2f}")

    finally:
        if env is not None:
            if env.p is not None:
                matar_daemon(env.p)
            env.close()
        srv.stop()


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
    parte_threads(c)
    parte_threads_launcher(c)
    parte_paths(c)
    parte_token_launcher(c)
    parte_shutdown(c)
    parte_shutdown_comando(c)
    parte_queda(c)
    return c.fim()


if __name__ == "__main__":
    sys.exit(main())
