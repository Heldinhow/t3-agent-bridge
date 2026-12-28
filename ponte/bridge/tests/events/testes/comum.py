#!/usr/bin/env python3
"""Utilidades comuns das provas do modulo events (sem imprimir segredos).

Reutiliza tests/mcp/testes/comum.py e fake.py para T3 isolado, agente ACP falso,
servidor HTTP falso e medicoes de CPU/RSS.
"""
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time

WIN = os.name == "nt"
AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ_EVENTS = os.path.dirname(AQUI)
RAIZ_TESTES = os.path.dirname(RAIZ_EVENTS)
RAIZ_BRIDGE = os.path.dirname(RAIZ_TESTES)
import importlib.util  # noqa: E402


def _carregar(nome, caminho):
    spec = importlib.util.spec_from_file_location(nome, caminho)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[nome] = mod
    spec.loader.exec_module(mod)
    return mod


# Carrega as utilidades de tests/mcp/testes com nomes proprios (evita colisao com comum.py local).
mc = _carregar("events_mcp_comum", os.path.join(RAIZ_TESTES, "mcp", "testes", "comum.py"))
mf = _carregar("events_mcp_fake", os.path.join(RAIZ_TESTES, "mcp", "testes", "fake.py"))
sys.path.insert(0, os.path.join(RAIZ_TESTES, "mcp", "testes"))
sys.path.insert(0, AQUI)
import fake_mcp as fm  # noqa: E402

PY = sys.executable
BIN = os.environ.get("EVENTS_PROVA", os.path.join(RAIZ_EVENTS, "events_prova.exe" if WIN else "events_prova"))
T3ISO = os.environ.get("T3ISO", os.path.join(RAIZ_BRIDGE, "..", "t3iso-win.py"))

CHANNELS = "alpha:important,beta:all,gamma:requests"
RULES = [("alpha", "important"), ("beta", "all"), ("gamma", "requests")]
NOTICE_TAGS = {"run.completed", "run.failed", "run.cancelled", "request.opened", "request.resolved", "bridge.alert"}


class Contador:
    def __init__(self, nome):
        self.nome = nome
        self.ok = 0
        self.falhou = 0

    def check(self, label, cond, detalhe=""):
        if cond:
            print(f"CHECK OK {self.nome}: {label}", flush=True)
            self.ok += 1
        else:
            print(f"CHECK FALHOU {self.nome}: {label}" + (f" | {detalhe}" if detalhe else ""), flush=True)
            self.falhou += 1
        return bool(cond)

    def fim(self):
        print(f"RESUMO {self.nome} check_ok={self.ok} check_falhou={self.falhou}", flush=True)
        if self.falhou == 0:
            print(f"PARTE {self.nome} OK", flush=True)
            return 0
        print(f"PARTE {self.nome} FALHOU", flush=True)
        return 1


def texto(r):
    return (r.stdout or "") + (r.stderr or "")


def rodar(args, timeout=30, cwd=None, env=None):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          timeout=timeout, cwd=cwd, env=env, encoding="utf-8", errors="replace")


def wpath(p):
    return str(p).replace("\\", "/")


def winpath(p):
    # Git Bash path -> Windows path for Blood binaries argv
    return wpath(os.path.abspath(p))


def preparar_raiz(path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    r = rodar([BIN, "prepare-dir", winpath(path)], timeout=20)
    if r.returncode != 0 or "OK:" not in (r.stdout or ""):
        raise RuntimeError(f"prepare-dir falhou: {texto(r)[:300]}")
    return path


def init_db(root, channels=CHANNELS, db="ponte.sqlite"):
    r = rodar([BIN, "init", "--root", winpath(root), "--db", db, "--channels", channels], timeout=20)
    if r.returncode != 0 or not (r.stdout or "").startswith("INIT ok=1"):
        raise RuntimeError(f"init falhou: {texto(r)[:300]}")
    return os.path.join(root, db)


def escrever_token(secrets, nome, valor):
    # valor diferente do nome do arquivo: o nome aparece nos argumentos do processo
    valor = "segredo-" + hashlib.sha256(valor.encode()).hexdigest()
    os.makedirs(secrets, exist_ok=True)
    p = os.path.join(secrets, nome)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(valor + "\n")
    return p


def args_run(root, base, token_file, channels=CHANNELS, locale="pt-BR", duration_ms=3000,
             reconcile_ms=60000, retry_ms=1000, alert_ms=120000, ttl_ms=86400000, db="ponte.sqlite",
             tick_ms=25, page_limit=10, max_total=5000, max_pages=1000, extra=()):
    return [BIN, "run", "--root", winpath(root), "--db", db, "--base", base, "--token-file", token_file,
            "--channels", channels, "--locale", locale, "--duration-ms", str(duration_ms),
            "--reconcile-ms", str(reconcile_ms), "--retry-ms", str(retry_ms),
            "--unreachable-alert-ms", str(alert_ms), "--request-ttl-ms", str(ttl_ms), "--tick-ms", str(tick_ms),
            "--heartbeat-ms", "1000", "--min-backoff-ms", "100", "--max-backoff-ms", "300",
            "--refused-retry-ms", "400", "--page-limit", str(page_limit), "--max-total", str(max_total),
            "--max-pages", str(max_pages)] + list(extra)


def iniciar_bridge(args, saida_path, env=None):
    f = open(saida_path, "w", encoding="utf-8")
    p = subprocess.Popen(args, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env)
    p._saida = f
    p._saida_path = saida_path
    return p


def parar_bridge(p, timeout=5.0):
    if p is None:
        return None
    try:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=3)
    except Exception:
        pass
    try:
        p._saida.close()
    except Exception:
        pass
    return p.returncode


def matar_pid_bruto(p):
    """TerminateProcess no Windows (so o PID criado aqui); kill -9 no POSIX."""
    if p.poll() is not None:
        return
    if WIN:
        import ctypes
        import ctypes.wintypes as wt
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = wt.HANDLE
        k.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
        k.CloseHandle.argtypes = [wt.HANDLE]
        h = k.OpenProcess(1, False, p.pid)
        if h:
            k.TerminateProcess(h, 9)
            k.CloseHandle(h)
    else:
        import signal
        try:
            os.kill(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        p.wait(timeout=5)
    except Exception:
        pass


def ler_texto(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def abrir_db(dbpath):
    con = sqlite3.connect(dbpath, timeout=10.0)
    con.row_factory = sqlite3.Row
    return con


def snapshot(dbpath):
    con = abrir_db(dbpath)
    try:
        facts = [(r["id"], r["tipo"]) for r in con.execute("SELECT id, tipo FROM facts ORDER BY id")]
        outbox = [dict(r) for r in con.execute("SELECT id, canal, fato_id, payload, estado FROM outbox ORDER BY id")]
        cursors = {r["stream"]: r["valor"] for r in con.execute("SELECT stream, valor FROM cursors")}
        reqs = [dict(r) for r in con.execute("SELECT id, thread, estado, decisao_final, origem_final FROM requests ORDER BY id")]
        refs = [tuple(r) for r in con.execute("SELECT canal, hash, pedido_id, valida_ate, usado_em FROM refs ORDER BY canal, hash")]
        return {"facts": facts, "outbox": outbox, "cursors": cursors, "requests": reqs, "refs": refs}
    finally:
        con.close()


def allowable(level, tag):
    if tag == "bridge.alert":
        return True
    if tag in ("request.opened", "request.resolved"):
        return True
    if tag == "run.failed":
        return level in ("all", "important")
    if tag in ("run.completed", "run.cancelled"):
        return level == "all"
    return False


def canais_elegiveis(tag, rules=RULES):
    return [cid for cid, lv in rules if allowable(lv, tag)]


def verificar_payload(payload, fact_id, tag_esperado=None, kind_esperado=None):
    """Valida o JSON canonico; devolve (ok, motivo, obj)."""
    try:
        obj = json.loads(payload)
    except Exception as e:
        return False, f"json invalido: {e}", None
    esperadas = {"v", "id", "type", "occurred_at", "thread", "text"}
    if tag_esperado in ("request.opened", "request.resolved") or "request" in obj:
        esperadas.add("request")
    if set(obj.keys()) != esperadas:
        return False, f"chaves {sorted(obj.keys())} != {sorted(esperadas)}", obj
    import hashlib
    if obj["v"] != 2:
        return False, "v!=2", obj
    if obj["id"] != hashlib.sha256(fact_id.encode("utf-8")).hexdigest():
        return False, "id nao e sha256(fact_id)", obj
    if not isinstance(obj["type"], str) or obj["type"] not in NOTICE_TAGS:
        return False, "type invalido", obj
    if tag_esperado and obj["type"] != tag_esperado:
        return False, f"type {obj['type']} != {tag_esperado}", obj
    if not isinstance(obj["occurred_at"], str) or "T" not in obj["occurred_at"] or not obj["occurred_at"].endswith("Z"):
        return False, "occurred_at invalido", obj
    if not isinstance(obj["thread"], dict) or set(obj["thread"].keys()) != {"title"}:
        return False, "thread.title ausente", obj
    if obj["thread"]["title"] is not None and (not isinstance(obj["thread"]["title"], str) or len(obj["thread"]["title"]) == 0):
        return False, "title vazio", obj
    if not isinstance(obj["text"], str) or not obj["text"]:
        return False, "text vazio", obj
    if obj["type"] == "request.opened":
        req = obj.get("request")
        sintetico = fact_id.startswith("thread.waiting:")
        if not isinstance(req, dict):
            return False, "request ausente", obj
        if sintetico:
            if set(req.keys()) != {"kind"}:
                return False, f"request sintetico chaves {sorted(req.keys())}", obj
        else:
            if set(req.keys()) != {"kind", "ref", "code", "choices", "expires_at"}:
                return False, f"request chaves {sorted(req.keys())}", obj
            if not (isinstance(req["ref"], str) and re.fullmatch(r"r_[0-9a-f]{8}", req["ref"])):
                return False, "request.ref invalido", obj
            if not (isinstance(req["code"], str) and re.fullmatch(r"[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]{8}", req["code"])):
                return False, "request.code invalido", obj
            if req["choices"] != ["approve", "deny"]:
                return False, "request.choices invalido", obj
            if not (isinstance(req["expires_at"], str) and "T" in req["expires_at"] and req["expires_at"].endswith("Z")):
                return False, "request.expires_at invalido", obj
        if req["kind"] not in ("question", "approval", "unknown"):
            return False, "kind invalido", obj
        if kind_esperado and req["kind"] != kind_esperado:
            return False, f"kind {req['kind']} != {kind_esperado}", obj
    elif obj["type"] == "request.resolved":
        req = obj.get("request")
        if not isinstance(req, dict) or set(req.keys()) != {"kind"}:
            return False, "request.kind ausente", obj
        if req["kind"] not in ("question", "approval", "unknown"):
            return False, "kind invalido", obj
        if kind_esperado and req["kind"] != kind_esperado:
            return False, f"kind {req['kind']} != {kind_esperado}", obj
    return True, "", obj


def checar_exatamente_uma_vez(snap, rules=RULES):
    """Fatos de aviso tem exatamente as linhas de outbox elegiveis, 1 por canal."""
    facts = dict(snap["facts"])
    erros = []
    out_por_fato = {}
    for row in snap["outbox"]:
        out_por_fato.setdefault(row["fato_id"], []).append(row)
    for fid, tipo in facts.items():
        if tipo in NOTICE_TAGS:
            canais = canais_elegiveis(tipo, rules)
            rows = out_por_fato.get(fid, [])
            got = sorted(r["canal"] for r in rows)
            if got != sorted(canais):
                erros.append(f"{fid}: canais {got} != {sorted(canais)}")
            for r in rows:
                if r["estado"] != "pendente":
                    erros.append(f"{fid}/{r['canal']}: estado {r['estado']}")
    for fid in out_por_fato:
        if fid not in facts:
            erros.append(f"outbox sem fato: {fid}")
    return erros
