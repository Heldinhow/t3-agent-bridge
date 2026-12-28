#!/usr/bin/env python3
"""Provas do modulo protocol: envelope, respostas, registro duravel e pasta."""
import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
COMUM_APP = os.path.join(AQUI, "..", "..", "app", "comum.py")
spec = importlib.util.spec_from_file_location("protocol_app_comum", COMUM_APP)
ac = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ac)

def _carregar(nome, caminho):
    spec = importlib.util.spec_from_file_location(nome, caminho)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[nome] = mod
    spec.loader.exec_module(mod)
    return mod

FakeMcp = _carregar("protocol_fake_mcp", os.path.join(AQUI, "..", "..", "status", "testes", "fake_mcp.py")).FakeMcp
FakeT3 = _carregar("protocol_fake_t3", os.path.join(AQUI, "..", "..", "ws_t3", "testes", "fake_t3.py")).FakeT3

WIN = os.name == "nt"
PY = sys.executable
BIN = ""
APP = ""
WORK = ""
SECRETS = []


class C:
    def __init__(self):
        self.ok = 0
        self.fal = 0

    def check(self, label, cond, detalhe=""):
        if cond:
            print(f"CHECK OK protocol: {label}", flush=True)
            self.ok += 1
        else:
            print(f"CHECK FALHOU protocol: {label}" + (f" | {detalhe}" if detalhe else ""), flush=True)
            self.fal += 1
        return bool(cond)

    def fim(self):
        print(f"RESUMO protocol check_ok={self.ok} check_falhou={self.fal}", flush=True)
        if self.fal == 0:
            print("RESULTADO GERAL: TODOS OS CHECKS PASSARAM", flush=True)
            return 0
        print("RESULTADO GERAL: HA FALHAS", flush=True)
        return 1


def rodar(args, timeout=30, env=None):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout, env=env)


def preparar_pasta(path):
    pai = os.path.dirname(path)
    if pai:
        os.makedirs(pai, exist_ok=True)
    if WIN:
        r = rodar([BIN, "prepare-dir", path.replace("\\", "/")], timeout=20)
        if r.returncode != 0 or not (r.stdout or "").startswith("OK:"):
            raise RuntimeError("prepare-dir falhou: " + (r.stdout or "") + (r.stderr or ""))
    else:
        os.makedirs(path, exist_ok=True)
        os.chmod(path, 0o700)


def preparar_journal(base, canais):
    r = rodar([BIN, "prepare-journal", base] + list(canais), timeout=20)
    return r


def slug():
    return hashlib.sha256(str(time.time()).encode()).hexdigest()[:10]


def raw_file(raw):
    p = os.path.join(WORK, "raw-" + slug() + ".json")
    with open(p, "wb") as f:
        f.write(raw if isinstance(raw, bytes) else raw.encode("utf-8"))
    os.chmod(p, 0o600)
    return p


def handle(raw, journal_root=None, channel="alpha", fallback="", expected=False, extra=(), timeout=30):
    rf = raw_file(raw)
    if journal_root is None:
        journal_root = os.path.join(WORK, "journal-none")
    base = [BIN, "handle", journal_root, channel, fallback]
    if expected:
        base.append("expected")
    base.append(rf)
    base += list(extra)
    r = rodar(base, timeout=timeout)
    resp = None
    meta = None
    for ln in (r.stdout or "").splitlines():
        if ln.startswith("RESPONSE "):
            resp = json.loads(ln[len("RESPONSE "):])
        elif ln.startswith("META "):
            meta = ln[len("META "):]
    return resp, meta, r


def arq_privado(path):
    return ac.arquivo_privado(path)


def pasta_privada(path):
    return ac.pasta_privada(path)


def parte_envelope(c):
    base = os.path.join(WORK, "journal")
    preparar_pasta(base)
    r = preparar_journal(base, ["alpha", "beta"])
    c.check("journal.prepare", r.returncode == 0 and "OK" in (r.stdout or ""), (r.stdout or "") + (r.stderr or "")[:100])

    # status: result objeto de verdade, nao string
    resp, meta, r = handle('{"id":"s1","type":"t3.status"}', base,
                           extra=["--status-result", '{"source":"fake","counts":{"n":1}}'])
    c.check("parse.status_ok",
            r.returncode == 0 and isinstance(resp, dict) and resp.get("id") == "s1" and resp.get("ok") is True
            and isinstance(resp.get("result"), dict) and resp["result"].get("source") == "fake"
            and "error" not in resp,
            str(resp) + " " + (r.stdout or "")[-200:])
    c.check("parse.hash_sha256", meta is not None and len(meta.split()) == 5 and len(meta.split()[2]) == 64
            and meta.split()[1] == "t3.status", str(meta))

    # pending: result lista de verdade
    resp, meta, r = handle('{"id":"p1","type":"t3.pending"}', base,
                           extra=["--pending-result", '[{"request_id":"rq1","ref":"r_12345678"}]'])
    c.check("parse.pending_lista",
            isinstance(resp, dict) and resp.get("ok") is True and isinstance(resp.get("result"), list)
            and resp["result"][0].get("ref") == "r_12345678" and "code" not in resp["result"][0],
            str(resp))

    # tipos conhecidos ainda sem implementacao
    for kind, body in (
        ("answer", '{"id":"a1","type":"t3.answer","ref":"r_12345678","decision":"approve","user_approved":true}'),
        ("start", '{"id":"st1","type":"t3.start","project":"p1","message":"oi"}'),
        ("send", '{"id":"sd1","type":"t3.send","thread":"t1","message":"oi"}'),
    ):
        resp, meta, r = handle(body, base)
        c.check(f"parse.{kind}_unsupported",
                isinstance(resp, dict) and resp.get("ok") is False and resp.get("error", {}).get("code") == "unsupported_command"
                and resp.get("id") == ("a1" if kind == "answer" else ("st1" if kind == "start" else "sd1")),
                str(resp))

    # respostas de erro: envelope exato, sem campos do pedido
    raw = '{"id":"ax","type":"t3.answer","ref":"r_12345678","decision":"approve","user_approved":true}'
    resp, meta, r = handle(raw, base)
    c.check("response.error_shape",
            isinstance(resp, dict) and set(resp.keys()) == {"id", "ok", "error"}
            and set(resp["error"].keys()) == {"code", "message"}
            and "r_12345678" not in json.dumps(resp), str(resp))

    # validacoes: envelopes invalidos
    invalidos = [
        ("not_json", b"{"),
        ("utf8", b"\xff"),
        ("array", "[]"),
        ("string", '"x"'),
        ("missing_id", '{"type":"t3.status"}'),
        ("missing_type", '{"id":"x1"}'),
        ("id_num", '{"id":7,"type":"t3.status"}'),
        ("id_empty", '{"id":"","type":"t3.status"}'),
        ("id_dash", '{"id":"-x","type":"t3.status"}'),
        ("id_slash", '{"id":"a/b","type":"t3.status"}'),
        ("id_129", json.dumps({"id": "a" * 129, "type": "t3.status"})),
        ("type_num", '{"id":"x1","type":7}'),
        ("type_unknown", '{"id":"x1","type":"t3.nope"}'),
        ("status_extra", '{"id":"x1","type":"t3.status","ref":"r_12345678"}'),
        ("pending_extra", '{"id":"x1","type":"t3.pending","code":"ABCD2345"}'),
        ("dup_id", '{"id":"x1","id":"x2","type":"t3.status"}'),
        ("dup_type", '{"id":"x1","type":"t3.status","type":"t3.pending"}'),
        ("dup_field", '{"id":"x1","type":"t3.status","type":"t3.status"}'),
        ("both_argv_type", '{"id":"x1","argv":["bridge-ping"],"type":"t3.status"}'),
        ("deep", b"[" * 5000 + b"]" * 5000),
        ("trailing", '{"id":"x1","type":"t3.status"} x'),
    ]
    for nome, raw in invalidos:
        resp, meta, r = handle(raw, base, fallback="fb1", expected=True)
        ok = isinstance(resp, dict) and resp.get("ok") is False and resp.get("id") == "fb1"
        if nome == "id_129" or nome == "id_dash" or nome == "id_slash" or nome == "id_empty" or nome == "id_num" or nome == "missing_id":
            ok = ok and resp.get("error", {}).get("code") == "invalid_request"
        c.check(f"parse.invalido_{nome}", ok, str(resp))
    # id valido de 128 bytes e id comum aceitos
    resp, meta, r = handle(json.dumps({"id": "a" * 128, "type": "t3.status"}), base)
    c.check("parse.id_128_ok", isinstance(resp, dict) and resp.get("ok") is True and resp.get("id") == "a" * 128, str(resp))

    # id da pasta deve casar com o nome (expected)
    resp, meta, r = handle('{"id":"outro","type":"t3.status"}', base, fallback="arq1", expected=True, extra=["--status-result", "{}"])
    c.check("parse.id_filename_mismatch",
            isinstance(resp, dict) and resp.get("ok") is False and resp.get("id") == "arq1"
            and resp.get("error", {}).get("code") == "invalid_request", str(resp))

    # campos por tipo: answer
    ans_bad = [
        ("answer_no_ref", '{"id":"x1","type":"t3.answer","decision":"approve","user_approved":true}'),
        ("answer_code_unknown", '{"id":"x1","type":"t3.answer","ref":"r_1","code":"C1","decision":"approve","user_approved":true}'),
        ("answer_code_unknown_text", '{"id":"x1","type":"t3.answer","ref":"r_1","code":"C1","text":"oi"}'),
        ("answer_both", '{"id":"x1","type":"t3.answer","ref":"r_1","decision":"approve","user_approved":true,"text":"oi"}'),
        ("answer_text_totp", '{"id":"x1","type":"t3.answer","ref":"r_1","text":"oi","totp":"123456"}'),
        ("answer_no_mode", '{"id":"x1","type":"t3.answer","ref":"r_1"}'),
        ("answer_dec_bad", '{"id":"x1","type":"t3.answer","ref":"r_1","decision":"talvez","user_approved":true}'),
        ("answer_no_ua", '{"id":"x1","type":"t3.answer","ref":"r_1","decision":"approve"}'),
        ("answer_ua_false", '{"id":"x1","type":"t3.answer","ref":"r_1","decision":"approve","user_approved":false}'),
        ("answer_ua_type", '{"id":"x1","type":"t3.answer","ref":"r_1","decision":"approve","user_approved":"true"}'),
        ("answer_totp_num", '{"id":"x1","type":"t3.answer","ref":"r_1","decision":"approve","user_approved":true,"totp":123456}'),
        ("answer_text_blank", '{"id":"x1","type":"t3.answer","ref":"r_1","text":"   "}'),
        ("answer_text_dash", '{"id":"x1","type":"t3.answer","ref":"r_1","text":" -x"}'),
        ("answer_text_long", json.dumps({"id": "x1", "type": "t3.answer", "ref": "r_1", "text": "x" * 4001})),
        ("answer_ref_empty", '{"id":"x1","type":"t3.answer","ref":"","text":"oi"}'),
        ("answer_ref_ctrl", '{"id":"x1","type":"t3.answer","ref":"r_1\\u0000","text":"oi"}'),
    ]
    for nome, raw in ans_bad:
        resp, meta, r = handle(raw, base, extra=["--answer"])
        c.check(f"parse.{nome}",
                isinstance(resp, dict) and resp.get("ok") is False and resp.get("error", {}).get("code") == "invalid_request",
                str(resp))
    # answers validas passam a validacao (executam como fake)
    ans_ok = [
        '{"id":"ok1","type":"t3.answer","ref":"r_1","decision":"approve","user_approved":true}',
        '{"id":"ok2","type":"t3.answer","ref":"r_1","decision":"deny","user_approved":true,"totp":"123456"}',
        '{"id":"ok3","type":"t3.answer","ref":"r_1","text":"resposta livre"}',
    ]
    for raw in ans_ok:
        resp, meta, r = handle(raw, base, extra=["--answer"])
        c.check("parse.answer_ok_" + json.loads(raw)["id"],
                isinstance(resp, dict) and resp.get("ok") is True and isinstance(resp.get("result"), dict), str(resp))

    # start/send validacoes
    bads = [
        ("start_no_project", '{"id":"x1","type":"t3.start","message":"oi"}'),
        ("start_no_message", '{"id":"x1","type":"t3.start","project":"p1"}'),
        ("start_title_type", '{"id":"x1","type":"t3.start","project":"p1","message":"oi","title":7}'),
        ("start_extra", '{"id":"x1","type":"t3.start","project":"p1","message":"oi","argv":[]}'),
        ("send_no_thread", '{"id":"x1","type":"t3.send","message":"oi"}'),
        ("send_no_message", '{"id":"x1","type":"t3.send","thread":"t1"}'),
        ("send_thread_type", '{"id":"x1","type":"t3.send","thread":7,"message":"oi"}'),
    ]
    for nome, raw in bads:
        resp, meta, r = handle(raw, base)
        c.check(f"parse.{nome}",
                isinstance(resp, dict) and resp.get("ok") is False and resp.get("error", {}).get("code") == "invalid_request",
                str(resp))
    for raw in (
        '{"id":"st_ok","type":"t3.start","project":"p1","message":"oi","title":"t","worktree":"w","branch":"b"}',
        '{"id":"sd_ok","type":"t3.send","thread":"t1","message":"oi"}',
    ):
        resp, meta, r = handle(raw, base)
        c.check("parse.tipo_ok_" + json.loads(raw)["id"],
                isinstance(resp, dict) and resp.get("error", {}).get("code") == "unsupported_command", str(resp))


def parte_journal(c):
    base = os.path.join(WORK, "journal")
    preparar_pasta(base)
    r = preparar_journal(base, ["alpha", "beta"])
    c.check("journal2.prepare", r.returncode == 0 and "OK" in (r.stdout or ""), (r.stdout or "") + (r.stderr or "")[:100])
    c.check("journal.dir_privada", pasta_privada(base) and pasta_privada(os.path.join(base, "alpha")),
            f"base={pasta_privada(base)} alpha={pasta_privada(os.path.join(base, 'alpha'))}")

    marker = os.path.join(WORK, "marker.txt")
    def mlines():
        if not os.path.exists(marker):
            return 0
        return len([l for l in open(marker).read().splitlines() if l.strip()])

    raw1 = '{"id":"j1","type":"t3.answer","ref":"r_secret","decision":"approve","user_approved":true,"totp":"654321"}'
    extras = ["--answer", "--marker", marker, "--reply-result", '{"answered":true,"n":1}']
    resp1, meta1, r = handle(raw1, base, channel="alpha", extra=extras)
    c.check("journal.primeira_execucao",
            isinstance(resp1, dict) and resp1.get("ok") is True and resp1.get("result") == {"answered": True, "n": 1}
            and mlines() == 1, f"resp={resp1} m={mlines()} out={r.stdout or ''}")

    resp2, meta2, r = handle(raw1, base, channel="alpha", extra=extras)
    c.check("journal.mesmo_id_mesmo_conteudo_replay",
            isinstance(resp2, dict) and resp2 == resp1 and mlines() == 1,
            f"resp2={resp2} m={mlines()}")

    raw_diff = '{"id":"j1","type":"t3.answer","ref":"r_secret","decision":"deny","user_approved":true}'
    resp3, meta3, r = handle(raw_diff, base, channel="alpha", extra=extras)
    c.check("journal.mesmo_id_conteudo_diferente_conflito",
            isinstance(resp3, dict) and resp3.get("ok") is False
            and resp3.get("error", {}).get("code") == "id_conflict" and mlines() == 1,
            f"resp3={resp3} m={mlines()}")

    # escopo por canal: beta executa o mesmo id/conteudo
    respb, metab, r = handle(raw1, base, channel="beta", extra=["--answer", "--marker", marker, "--reply-result", '{"answered":true,"n":2}'])
    c.check("journal.escopo_por_canal",
            isinstance(respb, dict) and respb.get("ok") is True and respb.get("result") == {"answered": True, "n": 2}
            and mlines() == 2, f"respb={respb} m={mlines()}")

    # registro privado e sem segredos
    rec_s = os.path.join(base, "alpha", "j1.json")
    lock_s = os.path.join(base, "alpha", "j1.lock")
    data_files = [os.path.join(base, "alpha", n) for n in os.listdir(os.path.join(base, "alpha"))]
    c.check("journal.registro_privado",
            all(arq_privado(p) for p in data_files),
            str([(os.path.basename(p), arq_privado(p)) for p in data_files]))
    blob = b"".join(open(p, "rb").read() for p in data_files)
    proibidos = [b"654321", b"r_secret", raw1.encode()]
    c.check("journal.sem_segredo_no_registro",
            all(x not in blob for x in proibidos) and b'"id":"j1"' in blob and b'"type":"t3.answer"' in blob,
            blob[:300].decode("utf-8", "replace"))

    # registro de texto livre tambem nao guarda o texto
    raw_txt = '{"id":"jt","type":"t3.answer","ref":"r_t","text":"TEXTOSECRETO123"}'
    resp_t, _, _ = handle(raw_txt, base, channel="alpha", extra=["--answer", "--marker", marker, "--reply-result", '{"answered":true}'])
    rec_t = open(os.path.join(base, "alpha", "jt.json"), "rb").read()
    c.check("journal.texto_livre_nao_gravado",
            isinstance(resp_t, dict) and resp_t.get("ok") is True and b"TEXTOSECRETO123" not in rec_t, rec_t[:200])

    # concorrencia: primeiro segura o lock, demais recebem in_progress
    race_raw = '{"id":"race1","type":"t3.answer","ref":"r_race","text":"disputa"}'
    race_marker = os.path.join(WORK, "race-marker.txt")
    race_file = raw_file(race_raw)
    p1 = subprocess.Popen([BIN, "handle", base, "alpha", "", race_file, "--answer", "--marker", race_marker,
                           "--hold-ms", "1500", "--reply-result", '{"answered":true,"race":1}'],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    fim = time.time() + 10
    while time.time() < fim and not os.path.exists(race_marker):
        time.sleep(0.02)
    outros = []
    for _ in range(4):
        outros.append(subprocess.Popen([BIN, "handle", base, "alpha", "", race_file, "--answer", "--marker", race_marker,
                                        "--hold-ms", "0", "--reply-result", '{"answered":true,"race":2}'],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
    outs = [p.communicate(timeout=20) for p in outros]
    o1, _ = p1.communicate(timeout=20)
    def resp_of(out):
        for ln in (out or "").splitlines():
            if ln.startswith("RESPONSE "):
                return json.loads(ln[9:])
        return None
    r1 = resp_of(o1)
    ro = [resp_of(x[0]) for x in outs]
    race_lines = len(open(race_marker).read().splitlines()) if os.path.exists(race_marker) else 0
    c.check("journal.disputa_mesmo_id",
            isinstance(r1, dict) and r1.get("ok") is True and r1.get("result") == {"answered": True, "race": 1}
            and all(isinstance(x, dict) and x.get("ok") is False and x.get("error", {}).get("code") == "in_progress" for x in ro)
            and race_lines == 1,
            f"r1={r1} ro={ro} lines={race_lines}")

    # queda forcada no meio: processo morto -> interrupted sem repetir
    kill_raw = '{"id":"kill1","type":"t3.answer","ref":"r_k","text":"queda"}'
    kill_file = raw_file(kill_raw)
    kill_marker = os.path.join(WORK, "kill-marker.txt")
    pk = subprocess.Popen([BIN, "handle", base, "alpha", "", kill_file, "--answer", "--marker", kill_marker,
                           "--hold-ms", "5000", "--reply-result", '{"answered":true}'],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    fim = time.time() + 10
    while time.time() < fim and not os.path.exists(kill_marker):
        time.sleep(0.02)
    c.check("journal.queda_processo_iniciou", os.path.exists(kill_marker), "")
    pk.kill()
    try:
        pk.wait(timeout=5)
    except Exception:
        pass
    klines = len(open(kill_marker).read().splitlines())
    resp_k1, _, _ = handle(kill_raw, base, channel="alpha", extra=["--answer", "--marker", kill_marker,
                                                                   "--hold-ms", "0", "--reply-result", '{"answered":true}'])
    resp_k2, _, _ = handle(kill_raw, base, channel="alpha", extra=["--answer", "--marker", kill_marker,
                                                                   "--hold-ms", "0", "--reply-result", '{"answered":true}'])
    klines2 = len(open(kill_marker).read().splitlines())
    resp_kd, _, _ = handle(kill_raw.replace('"text":"queda"', '"text":"outra"'), base, channel="alpha",
                           extra=["--answer", "--marker", kill_marker, "--reply-result", '{"answered":true}'])
    c.check("journal.queda_interrupted_sem_repetir",
            isinstance(resp_k1, dict) and resp_k1.get("ok") is False
            and resp_k1.get("error", {}).get("code") == "interrupted"
            and resp_k2 == resp_k1 and klines == 1 and klines2 == 1
            and isinstance(resp_kd, dict) and resp_kd.get("error", {}).get("code") == "id_conflict",
            f"k1={resp_k1} k2={resp_k2} kd={resp_kd} lines={klines}/{klines2}")

    # conflito durante execucao (outro conteudo, mesmo id)
    hold2_raw = '{"id":"hold2","type":"t3.answer","ref":"r_h","text":"primeiro"}'
    hold2_marker = os.path.join(WORK, "hold2-marker.txt")
    hf = raw_file(hold2_raw)
    ph = subprocess.Popen([BIN, "handle", base, "alpha", "", hf, "--answer", "--marker", hold2_marker,
                           "--hold-ms", "1200", "--reply-result", '{"answered":true}'],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    fim = time.time() + 10
    while time.time() < fim and not os.path.exists(hold2_marker):
        time.sleep(0.02)
    resp_hc, _, _ = handle(hold2_raw.replace("primeiro", "segundo"), base, channel="alpha",
                           extra=["--answer", "--marker", hold2_marker, "--reply-result", '{"answered":true}'])
    ph.communicate(timeout=20)
    c.check("journal.disputa_conteudo_diferente_conflito",
            isinstance(resp_hc, dict) and resp_hc.get("error", {}).get("code") == "id_conflict"
            and len(open(hold2_marker).read().splitlines()) == 1, str(resp_hc))

    # limpeza de 30 dias (minimo) e preservacao de recentes
    old_json = os.path.join(base, "alpha", "j1.json")
    old_lock = os.path.join(base, "alpha", "j1.lock")
    now = time.time()
    for p in (old_json, old_lock):
        os.utime(p, (now - 29 * 86400, now - 29 * 86400))
    mid_json = os.path.join(base, "alpha", "jt.json")
    mid_lock = os.path.join(base, "alpha", "jt.lock")
    for p in (mid_json, mid_lock):
        os.utime(p, (now - 10 * 86400, now - 10 * 86400))
    rcl1 = rodar([BIN, "cleanup-journal", base, "1"], timeout=20)
    c.check("journal.cleanup_minimo_30_dias",
            "REMOVED 0" in (rcl1.stdout or "") and os.path.exists(old_json) and os.path.exists(mid_json),
            (rcl1.stdout or "") + (rcl1.stderr or ""))
    for p in (old_json, old_lock):
        os.utime(p, (now - 31 * 86400, now - 31 * 86400))
    rcl2 = rodar([BIN, "cleanup-journal", base, "1"], timeout=20)
    c.check("journal.cleanup_remove_antigos",
            not os.path.exists(old_json) and not os.path.exists(old_lock)
            and os.path.exists(mid_json) and os.path.exists(mid_lock)
            and "REMOVED 2" in (rcl2.stdout or ""),
            (rcl2.stdout or "") + f" old={os.path.exists(old_json)} mid={os.path.exists(mid_json)}")


def plain(p):
    return p.replace("\\", "/")


def ler(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def wait_until(pred, timeout=12.0, step=0.05):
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


def db_connect(path):
    con = sqlite3.connect(path, timeout=10.0)
    return con


def chmod_privados_db(db):
    if WIN:
        return
    for suf in ("", "-wal", "-shm", "-journal"):
        p = db + suf
        if os.path.exists(p):
            os.chmod(p, 0o600)


def inserir_token(db, nome, valor, issuer, escopo):
    os.umask(0o077)
    con = db_connect(db)
    try:
        con.execute(
            "INSERT OR REPLACE INTO tokens(nome, valor, escopo, emitido_em, expira_em, sessao_id, issuer, criado_em, atualizado_em) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (nome, valor, escopo, 1, 10**15, "", issuer, 1, 1))
        con.commit()
    finally:
        con.close()
    chmod_privados_db(db)


def remover_token(db, nome):
    con = db_connect(db)
    try:
        con.execute("DELETE FROM tokens WHERE nome=?", (nome,))
        con.commit()
    finally:
        con.close()
    chmod_privados_db(db)


def criar_raiz(base, nome, port, canais, tokens):
    w = os.path.join(base, nome)
    os.makedirs(w, exist_ok=True)
    root = os.path.join(w, "raiz")
    home = os.path.join(w, "home")
    tmp = os.path.join(w, "tmp")
    preparar_pasta(root)
    preparar_pasta(home)
    preparar_pasta(tmp)
    cfg = {
        "version": 2,
        "installation": {"name": "proto-test", "locale": "pt-BR"},
        "t3": {"address": f"http://127.0.0.1:{port}"},
        "channels": canais,
        "paths": {"t3_cli": plain(os.path.abspath(sys.executable))},
        "intervals": {"reconcile_s": 60},
        "limits": {"command_request_bytes": 524288, "command_output_bytes": 200000,
                   "webhook_body_bytes": 1048576, "request_timeout_s": 600},
    }
    cp = os.path.join(root, "config.json")
    with open(cp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)
    if not WIN:
        os.chmod(cp, 0o600)
    r = rodar([APP, "create", plain(root)], timeout=30)
    if r.returncode != 0 or "CREATE_OK" not in (r.stdout or ""):
        raise RuntimeError("create falhou: " + (r.stdout or "") + (r.stderr or ""))
    db = os.path.join(root, "ponte.sqlite")
    issuer = f"http://127.0.0.1:{port}"
    for nome_tok, valor, escopo in tokens:
        inserir_token(db, nome_tok, valor, issuer, escopo)
    return {"w": w, "root": root, "home": home, "tmp": tmp, "db": db, "log": os.path.join(w, "daemon.log")}


def iniciar_daemon(sc, log_path=None):
    args = [APP, "run", plain(sc["root"]), "--home", plain(sc["home"]), "--t3-home", plain(sc["home"]),
            "--tmp", plain(sc["tmp"]), "--name", "proto-test"]
    lp = log_path or sc["log"]
    f = open(lp, "w", encoding="utf-8")
    kw = dict(stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    if WIN:
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen(args, **kw)
    p._log = f
    p._log_path = lp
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


def escrever_pedido(mb, req_id, raw):
    inbox = os.path.join(mb, "inbox")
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
    return path


def pedido(mb, req_id, raw, timeout=25.0):
    out = os.path.join(mb, "outbox", req_id + ".json")
    escrever_pedido(mb, req_id, raw)
    if not wait_until(lambda: os.path.exists(out), timeout):
        return None
    for _ in range(30):
        try:
            return json.loads(open(out, encoding="utf-8").read())
        except Exception:
            time.sleep(0.03)
    return None


def parte_status(c):
    tok = "tok-protocol-mcp-98765"
    SECRETS.append(tok)
    threads = [{
        "threadId": "t01", "title": "Alpha Protocol", "status": "idle",
        "latestRunId": "run-1", "waitingForInput": False,
        "updatedAt": "2026-12-27T12:00:00Z",
    }]
    srv = FakeMcp(tok, threads)
    srv_base = srv.base
    mb = plain(os.path.join(WORK, "status-case", "raiz", "commands", "alpha"))
    canais = [{"id": "alpha", "enabled": True, "level": "important", "authenticator": False,
               "input": {"adapter": "command_folder", "path": mb}}]
    p = None
    try:
        sc = criar_raiz(WORK, "status-case", srv.port, canais,
                        [("mcp-read", tok, "orchestration:read")])
        preparar_pasta(os.path.dirname(mb))
        p = iniciar_daemon(sc)
        okrun = wait_until(lambda: "RUN_OK channels=1 command_folder=1 inbox=0" in ler(sc["log"]), 15.0)
        c.check("folder.status_daemon_sobe", bool(okrun), ler(sc["log"])[-300:])
        if not okrun:
            return
        c.check("folder.journal_fora_da_pasta_de_comandos",
                pasta_privada(os.path.join(sc["root"], "journal"))
                and pasta_privada(os.path.join(sc["root"], "journal", "alpha"))
                and not os.path.exists(os.path.join(sc["root"], "commands", "journal")),
                str(os.listdir(sc["root"])))
        # caminho antigo argv: bytes, resposta e auditoria iguais aos de hoje
        raw_old = b'{"id": "old1", "argv": ["bridge-ping"]}\n'
        r_old = pedido(mb, "old1", raw_old)
        c.check("folder.argv_antigo_continua",
                isinstance(r_old, dict) and r_old.get("ok") is True and r_old.get("exit_code") == 0
                and isinstance(r_old.get("stdout"), str) and json.loads(r_old["stdout"]).get("pong") is True
                and "result" not in r_old and "error" not in r_old
                and set(["ok", "exit_code", "stdout", "stderr", "truncated", "id", "finished_at"]).issubset(set(r_old.keys())),
                str(r_old))
        req_audit = open(os.path.join(mb, "done", "old1.request.json"), "rb").read()
        c.check("folder.argv_antigo_pedido_cru", req_audit == raw_old, repr(req_audit[:120]))
        # status novo pelo protocolo
        raw_st = '{"id":"new-status","type":"t3.status"}'
        r_st = pedido(mb, "new-status", raw_st)
        c.check("folder.t3_status_ok",
                isinstance(r_st, dict) and r_st.get("ok") is True and r_st.get("id") == "new-status"
                and isinstance(r_st.get("result"), dict) and r_st["result"].get("source") == "mcp"
                and any(t.get("thread_id") == "t01" for t in r_st["result"].get("threads", [])),
                str(r_st)[:400])
        meta_path = os.path.join(mb, "done", "new-status.request.json")
        meta = json.loads(open(meta_path, encoding="utf-8").read())
        c.check("folder.novo_meta_so_id_type_hash_horario",
                set(meta.keys()) == {"id", "type", "hash", "accepted_at"}
                and meta["id"] == "new-status" and meta["type"] == "t3.status"
                and meta["hash"] == hashlib.sha256(raw_st.encode()).hexdigest(),
                str(meta))
        audit_path = os.path.join(mb, "done", "new-status.result.json")
        audit = json.loads(open(audit_path, encoding="utf-8").read())
        c.check("folder.auditoria_nova_sem_resultado",
                set(audit.keys()) == {"id", "type", "hash", "ok", "finished_at"}
                and audit["ok"] is True and "result" not in audit and "code" not in audit,
                str(audit))
        for pth in (meta_path, audit_path, os.path.join(mb, "outbox", "new-status.json")):
            c.check("folder.arquivo_privado_" + os.path.basename(pth), arq_privado(pth), pth)
        # campo desconhecido com Bearer: recusado e segredo fora de auditoria/log/registro
        bearer = "Bearer SUPERSECRETBEARER123"
        SECRETS.append(bearer)
        raw_bad = json.dumps({"id": "new-auth", "type": "t3.status", "authorization": bearer})
        r_bad = pedido(mb, "new-auth", raw_bad)
        c.check("folder.campo_desconhecido_recusado",
                isinstance(r_bad, dict) and r_bad.get("ok") is False
                and r_bad.get("error", {}).get("code") == "invalid_request", str(r_bad))
        done_txt = b""
        for n in os.listdir(os.path.join(mb, "done")):
            done_txt += open(os.path.join(mb, "done", n), "rb").read()
        c.check("folder.sem_bearer_em_auditoria",
                bearer.encode() not in done_txt and b"authorization" not in done_txt,
                done_txt[-200:].decode("utf-8", "replace"))
        # argv e type juntos: recusado, caminho novo, sem gravar cru
        raw_both = '{"id":"both1","argv":["bridge-ping"],"type":"t3.status"}'
        r_both = pedido(mb, "both1", raw_both)
        c.check("folder.argv_e_type_recusado",
                isinstance(r_both, dict) and r_both.get("ok") is False
                and r_both.get("error", {}).get("code") == "invalid_request"
                and "stdout" not in r_both, str(r_both))
        both_meta = open(os.path.join(mb, "done", "both1.request.json"), "rb").read()
        c.check("folder.argv_e_type_sem_cru",
                b"bridge-ping" not in both_meta and b"argv" not in both_meta
                and json.loads(both_meta.decode()).get("type") == "t3.status", both_meta[:200].decode("utf-8", "replace"))
        # pedido novo com segredos (code/totp) e JSON truncado: nada cru em auditoria
        raw_ans = json.dumps({"id": "ans-sec", "type": "t3.answer", "ref": "r_1",
                              "decision": "approve", "user_approved": True, "totp": "112233"})
        r_ans = pedido(mb, "ans-sec", raw_ans)
        c.check("folder.answer_ainda_unsupported",
                isinstance(r_ans, dict) and r_ans.get("ok") is False
                and r_ans.get("error", {}).get("code") == "unsupported_command", str(r_ans))
        raw_mal = '{"id":"badjson","type":"t3.answer","ref":"r_1","code":"MALFORMEDCODE","text":"SEGREDO123"'
        r_mal = pedido(mb, "badjson", raw_mal)
        c.check("folder.json_novo_truncado_recusado",
                isinstance(r_mal, dict) and r_mal.get("ok") is False
                and r_mal.get("error", {}).get("code") == "invalid_json", str(r_mal))
        segredos_ans = b"112233", b"MALFORMEDCODE", b"SEGREDO123", raw_ans.encode(), raw_mal.encode()
        txt_ans = b""
        for n in os.listdir(os.path.join(mb, "done")):
            txt_ans += open(os.path.join(mb, "done", n), "rb").read()
        for n in ("ans-sec", "badjson"):
            op = os.path.join(mb, "outbox", n + ".json")
            if os.path.exists(op):
                txt_ans += open(op, "rb").read()
        c.check("folder.answer_metadata_sem_segredo",
                all(x not in txt_ans for x in segredos_ans), txt_ans[-300:].decode("utf-8", "replace"))
        # token recusado pelo T3 -> error.code claro
        srv.token = "outro-token-nunca-salvo"
        r_nt = pedido(mb, "new-badtoken", '{"id":"new-badtoken","type":"t3.status"}')
        c.check("folder.status_token_recusado",
                isinstance(r_nt, dict) and r_nt.get("ok") is False
                and r_nt.get("error", {}).get("code") == "token_rejected", str(r_nt))
        # servidor fora -> erro de transporte claro
        srv.parar_servidor()
        r_tr = pedido(mb, "new-trans", '{"id":"new-trans","type":"t3.status"}', timeout=20)
        c.check("folder.status_transporte_claro",
                isinstance(r_tr, dict) and r_tr.get("ok") is False
                and r_tr.get("error", {}).get("code") in ("t3_unreachable", "t3_timeout", "transport_error")
                and r_tr.get("error", {}).get("code") != "", str(r_tr))
        rc, dt = parar_daemon(p)
        p = None
        log_txt = ler(sc["log"])
        c.check("folder.status_parada_limpa", rc == 0 and "SHUTDOWN_OK" in log_txt and dt < 5.0, f"rc={rc} dt={dt:.2f}")
        c.check("folder.status_log_sem_segredo",
                tok not in log_txt and bearer not in log_txt and "new-status" not in log_txt,
                log_txt[-300:])
    finally:
        if p is not None:
            matar_daemon(p)
        try:
            srv.parar_servidor()
        except Exception:
            pass
        shutil.rmtree(os.path.join(WORK, "status-case"), ignore_errors=True)


def seed_pending(db, channel, rid, thread, code, *, usada=False, expirada=False, entregue=False):
    now_ms = int(time.time() * 1000)
    fact_id = "request.opened:" + rid
    ref = "r_" + hashlib.sha256(("ref:" + channel + ":" + rid).encode()).hexdigest()[:8]
    payload = json.dumps({
        "v": 2, "id": hashlib.sha256(fact_id.encode()).hexdigest(), "type": "request.opened",
        "occurred_at": "2026-12-27T00:00:00.000Z", "thread": {"title": "T " + rid},
        "text": "pede", "request": {"kind": "approval", "ref": ref, "code": code,
                                     "choices": ["approve", "deny"], "expires_at": "2026-12-30T00:00:00Z"},
    }, ensure_ascii=False)
    valida_ate = now_ms - 1000 if expirada else now_ms + 600_000
    con = db_connect(db)
    try:
        con.execute("INSERT OR IGNORE INTO channels(canal, ativo, pausado) VALUES(?, 1, 0)", (channel,))
        con.execute("INSERT OR REPLACE INTO facts(id, tipo, criado_em) VALUES(?, 'request.opened', ?)", (fact_id, now_ms))
        if entregue:
            con.execute(
                "INSERT OR REPLACE INTO outbox(canal, fato_id, payload, tentativas, proxima_tentativa, estado, criado_em, entregue_em) "
                "VALUES(?, ?, '', 1, ?, 'entregue', ?, ?)", (channel, fact_id, now_ms, now_ms, now_ms))
        else:
            con.execute(
                "INSERT OR REPLACE INTO outbox(canal, fato_id, payload, tentativas, proxima_tentativa, estado, criado_em, entregue_em) "
                "VALUES(?, ?, ?, 0, ?, 'pendente', ?, NULL)", (channel, fact_id, payload, now_ms, now_ms))
        if usada:
            con.execute(
                "INSERT OR REPLACE INTO requests(id, thread, fato_id, estado, canal_vencedor, decisao, command_id, decidido_em, criado_em, expira_em, encerrado_em, decisao_final, origem_final) "
                "VALUES(?, ?, ?, 'ja_decidido', NULL, NULL, NULL, NULL, ?, ?, ?, 'accept', 'external')",
                (rid, thread, fact_id, now_ms, valida_ate, now_ms))
            usado_em = now_ms
        else:
            con.execute(
                "INSERT OR REPLACE INTO requests(id, thread, fato_id, estado, canal_vencedor, decisao, command_id, decidido_em, criado_em, expira_em, encerrado_em, decisao_final, origem_final) "
                "VALUES(?, ?, ?, 'aberto', NULL, NULL, NULL, NULL, ?, ?, NULL, NULL, NULL)",
                (rid, thread, fact_id, now_ms, valida_ate))
            usado_em = None
        con.execute(
            "INSERT OR REPLACE INTO refs(canal, hash, pedido_id, valida_ate, usado_em) VALUES(?, ?, ?, ?, ?)",
            (channel, hashlib.sha256(code.encode()).hexdigest(), rid, valida_ate, usado_em))
        con.commit()
    finally:
        con.close()
    chmod_privados_db(db)
    return ref


def parte_pending(c):
    mcp_tok = "tok-protocol-mcp-pending-1"
    op_tok = "tok-protocol-op-pending-1"
    SECRETS.append(mcp_tok)
    SECRETS.append(op_tok)
    srv = FakeT3(0)
    port = srv.port
    base = f"http://127.0.0.1:{port}"
    rids = ["rid-ok", "rid-quest", "rid-used", "rid-exp", "rid-deliv", "rid-unresp"]
    code_ok = "OKCODE23"
    code_quest = "QUEST456"
    code_used = "USED789A"
    code_exp = "EXPIRED2"
    code_deliv = "DELIV345"
    code_unresp = "UNRESP34"
    codes = [code_ok, code_quest, code_used, code_exp, code_deliv, code_unresp]
    SECRETS.extend(codes)
    for rid, code in (("rid-ok", code_ok), ("rid-quest", code_quest), ("rid-used", code_used),
                      ("rid-exp", code_exp), ("rid-deliv", code_deliv), ("rid-other", "OTHER123")):
        tid = "th-" + rid
        if rid == "rid-quest":
            srv.add_request(rid, tid, "Pergunta " + rid, "user_input", item={
                "type": "user_input_request", "requestId": rid,
                "questions": [{"id": "cor", "header": "Cor", "question": "Qual cor?",
                               "options": [{"label": "Azul", "description": "fria", "value": "blue"}],
                               "allowCustomAnswer": False}]})
        else:
            srv.add_request(rid, tid, "Aprovacao " + rid, "command", item={
                "type": "approval_request", "requestId": rid, "prompt": "Rodar comando " + rid,
                "options": [{"decision": "accept", "label": "Aprovar"},
                            {"decision": "decline", "label": "Negar"}]})
    srv.add_request("rid-unresp", "th-rid-unresp", "Sem detalhes", "command", item=None)
    mb = plain(os.path.join(WORK, "pending-case", "raiz", "mb-alpha"))
    canais = [{"id": "alpha", "enabled": True, "level": "important", "authenticator": False,
               "input": {"adapter": "command_folder", "path": mb}}]
    p = None
    try:
        sc = criar_raiz(WORK, "pending-case", port, canais, [("mcp-read", mcp_tok, "orchestration:read")])
        db = sc["db"]
        ref_ok = seed_pending(db, "alpha", "rid-ok", "th-rid-ok", code_ok)
        ref_quest = seed_pending(db, "alpha", "rid-quest", "th-rid-quest", code_quest)
        ref_used = seed_pending(db, "alpha", "rid-used", "th-rid-used", code_used, usada=True)
        ref_exp = seed_pending(db, "alpha", "rid-exp", "th-rid-exp", code_exp, expirada=True)
        ref_deliv = seed_pending(db, "alpha", "rid-deliv", "th-rid-deliv", code_deliv, entregue=True)
        seed_pending(db, "alpha", "rid-unresp", "th-rid-unresp", code_unresp)
        seed_pending(db, "beta", "rid-other", "th-rid-other", "OTHER123")
        p = iniciar_daemon(sc)
        okrun = wait_until(lambda: "RUN_OK channels=1 command_folder=1 inbox=0" in ler(sc["log"]), 15.0)
        c.check("folder.pending_daemon_sobe", bool(okrun), ler(sc["log"])[-300:])
        if not okrun:
            return
        # sem token operar: erro claro
        r_nt = pedido(mb, "pend-nt", '{"id":"pend-nt","type":"t3.pending"}')
        c.check("folder.pending_no_token",
                isinstance(r_nt, dict) and r_nt.get("ok") is False
                and r_nt.get("error", {}).get("code") == "no_token", str(r_nt))
        # para o primeiro ciclo e grava o token operar com o daemon parado
        rc1, dt1 = parar_daemon(p)
        p = None
        c.check("folder.pending_primeira_parada_limpa", rc1 == 0 and dt1 < 5.0, f"rc={rc1} dt={dt1:.2f}")
        inserir_token(db, "t3-operate", op_tok, base, "orchestration:read orchestration:operate")
        sc["log"] = os.path.join(sc["w"], "daemon2.log")
        p = iniciar_daemon(sc)
        okrun2 = wait_until(lambda: "RUN_OK channels=1 command_folder=1 inbox=0" in ler(sc["log"]), 15.0)
        c.check("folder.pending_daemon_sobe_com_token", bool(okrun2), ler(sc["log"])[-300:])
        if not okrun2:
            return
        raw_p = '{"id":"pend-ok","type":"t3.pending"}'
        r_p = pedido(mb, "pend-ok", raw_p, timeout=30)
        c.check("folder.pending_lista_json",
                isinstance(r_p, dict) and r_p.get("ok") is True and isinstance(r_p.get("result"), list),
                str(r_p)[:400])
        if not (isinstance(r_p, dict) and isinstance(r_p.get("result"), list)):
            return
        itens = {x.get("request_id"): x for x in r_p["result"] if isinstance(x, dict)}
        iok = itens.get("rid-ok", {})
        iq = itens.get("rid-quest", {})
        idel = itens.get("rid-deliv", {})
        iun = itens.get("rid-unresp", {})
        c.check("folder.pending_so_ref_nos_respondiveis_abertos",
                iok.get("ref") == ref_ok and "code" not in iok and iok.get("kind") == "approval"
                and iok.get("provider_kind") == "command" and isinstance(iok.get("choices"), list)
                and iq.get("ref") == ref_quest and "code" not in iq
                and iq.get("kind") == "user-input" and isinstance(iq.get("questions"), list)
                and idel.get("ref") == ref_deliv and "code" not in idel
                and iun.get("answerable") is False and "ref" not in iun and "code" not in iun,
                str(itens)[:500])
        c.check("folder.pending_sem_ref_encerrado_vencido_outro_canal",
                all(isinstance(itens.get(k), dict) and "ref" not in itens[k] and "code" not in itens[k]
                    for k in ("rid-used", "rid-exp", "rid-other")),
                str({k: {"ref": v.get("ref"), "code": v.get("code")} for k, v in itens.items()}))
        # pending nao carrega code; auditoria/log/registro/outbox sem code
        base_alpha = mb
        audit_txt = ""
        for n in os.listdir(os.path.join(base_alpha, "done")):
            audit_txt += ler(os.path.join(base_alpha, "done", n))
        log_txt = ler(sc["log"])
        journal_txt = ""
        jr = os.path.join(sc["root"], "journal")
        if os.path.isdir(jr):
            for dp, _, fs in os.walk(jr):
                for n in fs:
                    journal_txt += ler(os.path.join(dp, n))
        out_pending_txt = ler(os.path.join(base_alpha, "outbox", "pend-ok.json"))
        c.check("folder.pending_sem_code_em_lugar_nenhum",
                all(cd not in audit_txt and cd not in log_txt and cd not in journal_txt and cd not in out_pending_txt for cd in codes),
                f"audit={code_ok in audit_txt} log={code_ok in log_txt} journal={code_ok in journal_txt} out={code_ok in out_pending_txt}")
        # leitura sempre executa de novo: mesmo id reenvia e consulta o T3 outra vez
        antes = srv.shell_calls
        out_p = os.path.join(mb, "outbox", "pend-ok.json")
        os.unlink(out_p)
        r_p2 = pedido(mb, "pend-ok", raw_p, timeout=30)
        c.check("folder.pending_leitura_repete_mesmo_id",
                isinstance(r_p2, dict) and r_p2.get("ok") is True and srv.shell_calls > antes
                and any(x.get("request_id") == "rid-ok" and x.get("ref") == ref_ok and "code" not in x for x in r_p2.get("result", [])),
                f"antes={antes} depois={srv.shell_calls} r={str(r_p2)[:200]}")
        # servidor fora: erro de transporte claro
        srv.stop()
        r_tr = pedido(mb, "pend-trans", '{"id":"pend-trans","type":"t3.pending"}', timeout=20)
        c.check("folder.pending_transporte_claro",
                isinstance(r_tr, dict) and r_tr.get("ok") is False
                and r_tr.get("error", {}).get("code") in ("transport_error", "t3_timeout", "t3_unreachable")
                and r_tr.get("error", {}).get("code") != "", str(r_tr))
        rc, dt = parar_daemon(p)
        p = None
        log_txt = ler(sc["log"])
        c.check("folder.pending_parada_limpa", rc == 0 and "SHUTDOWN_OK" in log_txt and dt < 5.0, f"rc={rc} dt={dt:.2f}")
        c.check("folder.pending_log_sem_code", all(cd not in log_txt for cd in codes), log_txt[-300:])
    finally:
        if p is not None:
            matar_daemon(p)
        try:
            srv.stop()
        except Exception:
            pass
        shutil.rmtree(os.path.join(WORK, "pending-case"), ignore_errors=True)


def main():
    global BIN, APP, WORK
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--app", default="")
    ap.add_argument("--work", required=True)
    a = ap.parse_args()
    BIN = a.bin
    APP = a.app
    WORK = os.path.realpath(a.work)
    os.makedirs(WORK, exist_ok=True)
    c = C()
    parte_envelope(c)
    parte_journal(c)
    if APP and os.path.exists(APP):
        parte_status(c)
        parte_pending(c)
    else:
        c.check("integracao_app_disponivel", False, APP)
    return c.fim()


if __name__ == "__main__":
    sys.exit(main())
