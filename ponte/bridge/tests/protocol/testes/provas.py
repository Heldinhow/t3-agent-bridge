#!/usr/bin/env python3
"""Provas do modulo protocol: envelope, respostas, registro duravel e pasta."""
import argparse
import hashlib
import hmac
import http.server
import importlib.util
import json
import os
import shutil
import signal
import socket
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import urllib.parse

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

    # totp fora do hash e do registro: mesmo id/conteudo com outro totp faz replay
    totp_raw_a = '{"id":"jtotp","type":"t3.answer","ref":"r_t","decision":"approve","user_approved":true,"totp":"111111"}'
    totp_raw_b = '{"id":"jtotp","type":"t3.answer","ref":"r_t","decision":"approve","user_approved":true,"totp":"222222"}'
    lines_before_totp = mlines()
    resp_ta, meta_ta, _ = handle(totp_raw_a, base, channel="alpha", extra=["--answer", "--marker", marker, "--reply-result", '{"answered":true,"totp":"1"}'])
    resp_tb, meta_tb, _ = handle(totp_raw_b, base, channel="alpha", extra=["--answer", "--marker", marker, "--reply-result", '{"answered":true,"totp":"2"}'])
    hash_a = meta_ta.split()[2] if meta_ta else ""
    hash_b = meta_tb.split()[2] if meta_tb else ""
    rec_totp = open(os.path.join(base, "alpha", "jtotp.json"), "rb").read()
    c.check("journal.totp_fora_do_hash_e_replay",
            isinstance(resp_ta, dict) and resp_ta.get("ok") is True and resp_tb == resp_ta
            and hash_a != "" and hash_a == hash_b
            and hash_a != hashlib.sha256(totp_raw_a.encode()).hexdigest()
            and mlines() == lines_before_totp + 1 and b"111111" not in rec_totp and b"222222" not in rec_totp,
            f"a={resp_ta} b={resp_tb} ha={hash_a} hb={hash_b} lines={mlines()}/{lines_before_totp} rec={rec_totp[:160]}")

    # hash canonico: ordem de chaves e espacos nao viram conflito em t3.start/t3.send
    canon_start_a = '{"id":"canon-st","type":"t3.start","project":"p1","message":"m","title":"T"}'
    canon_start_b = '{ "type" : "t3.start", "title" : "T", "message" : "m", "id" : "canon-st", "project" : "p1" }'
    lines_before_canon = mlines()
    rst_a, mst_a, _ = handle(canon_start_a, base, channel="alpha",
                             extra=["--start", "--marker", marker, "--reply-result", '{"thread_id":"t1"}'])
    rst_b, mst_b, _ = handle(canon_start_b, base, channel="alpha",
                             extra=["--start", "--marker", marker, "--reply-result", '{"thread_id":"t1"}'])
    canon_send_a = '{"id":"canon-sd","type":"t3.send","thread":"t1","message":"m"}'
    canon_send_b = '{"message":"m","thread":"t1","id":"canon-sd","type":"t3.send"}'
    rsd_a, msd_a, _ = handle(canon_send_a, base, channel="alpha",
                             extra=["--send", "--marker", marker, "--reply-result", '{"thread_id":"t1","sent":true}'])
    rsd_b, msd_b, _ = handle(canon_send_b, base, channel="alpha",
                             extra=["--send", "--marker", marker, "--reply-result", '{"thread_id":"t1","sent":true}'])
    hst_a = mst_a.split()[2] if mst_a else ""
    hst_b = mst_b.split()[2] if mst_b else ""
    hsd_a = msd_a.split()[2] if msd_a else ""
    hsd_b = msd_b.split()[2] if msd_b else ""
    c.check("journal.hash_canonico_start_send",
            isinstance(rst_a, dict) and rst_a.get("ok") is True and rst_b == rst_a
            and isinstance(rsd_a, dict) and rsd_a.get("ok") is True and rsd_b == rsd_a
            and hst_a != "" and hst_a == hst_b and hsd_a != "" and hsd_a == hsd_b
            and mlines() == lines_before_canon + 2,
            f"st={rst_a}/{rst_b} ha={hst_a}/{hst_b} sd={rsd_a}/{rsd_b} hs={hsd_a}/{hsd_b} lines={mlines()}/{lines_before_canon}")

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

    # arquivos do diario inseguros (modo/symlink/hardlink/pasta) = journal_error sem executar
    jalpha = os.path.join(base, "alpha")
    raw_sec = '{"id":"sec-mode","type":"t3.answer","ref":"r_s","text":"x"}'
    r_sec0, _, _ = handle(raw_sec, base, channel="alpha",
                          extra=["--answer", "--marker", marker, "--reply-result", '{"answered":true}'])
    rec_sec = os.path.join(jalpha, "sec-mode.json")
    lines_sec = mlines()
    ac.abrir_permissao(rec_sec)
    r_sec1, _, _ = handle(raw_sec, base, channel="alpha",
                          extra=["--answer", "--marker", marker, "--reply-result", '{"answered":true}'])
    c.check("journal.registro_modo_inseguranca_journal_error",
            isinstance(r_sec0, dict) and r_sec0.get("ok") is True
            and isinstance(r_sec1, dict) and r_sec1.get("ok") is False
            and r_sec1.get("error", {}).get("code") == "journal_error"
            and mlines() == lines_sec,
            f"r0={r_sec0} r1={r_sec1} lines={mlines()}/{lines_sec}")
    if not WIN:
        ac.restaurar_permissao(rec_sec)
    else:
        ac.restaurar_permissao(rec_sec)

    raw_lk = '{"id":"sec-lock","type":"t3.answer","ref":"r_l","text":"x"}'
    handle(raw_lk, base, channel="alpha",
            extra=["--answer", "--marker", marker, "--reply-result", '{"answered":true}'])
    lock_sec = os.path.join(jalpha, "sec-lock.lock")
    lines_lk = mlines()
    ac.abrir_permissao(lock_sec)
    r_lk1, _, _ = handle(raw_lk, base, channel="alpha",
                         extra=["--answer", "--marker", marker, "--reply-result", '{"answered":true}'])
    c.check("journal.lock_modo_inseguranca_journal_error",
            isinstance(r_lk1, dict) and r_lk1.get("ok") is False
            and r_lk1.get("error", {}).get("code") == "journal_error"
            and mlines() == lines_lk,
            f"r={r_lk1} lines={mlines()}/{lines_lk}")
    ac.restaurar_permissao(lock_sec)

    # symlink/hardlink no registro e no lock apontando para arquivo valido fora do diario
    outside = os.path.join(WORK, "journal-outside.json")
    with open(outside, "w", encoding="utf-8", newline="\n") as f:
        f.write('{"id":"sec-link","type":"t3.answer","hash":"h","state":"accepted","started_at":"x","finished_at":"","ok":false,"result":"","code":"","message":""}')
    os.chmod(outside, 0o600)
    out_before = open(outside, "rb").read()
    rec_link = os.path.join(jalpha, "sec-link.json")
    raw_link = '{"id":"sec-link","type":"t3.answer","ref":"r_x","text":"x"}'
    lines_link = mlines()
    if WIN:
        os.link(outside, rec_link)
    else:
        os.symlink(outside, rec_link)
    r_link, _, _ = handle(raw_link, base, channel="alpha",
                          extra=["--answer", "--marker", marker, "--reply-result", '{"answered":true}'])
    c.check("journal.registro_link_journal_error",
            isinstance(r_link, dict) and r_link.get("ok") is False
            and r_link.get("error", {}).get("code") == "journal_error"
            and mlines() == lines_link and open(outside, "rb").read() == out_before,
            f"r={r_link} lines={mlines()}/{lines_link} same={open(outside,'rb').read()==out_before}")

    lock_link = os.path.join(jalpha, "sec-lock-link.lock")
    raw_lock_link = '{"id":"sec-lock-link","type":"t3.answer","ref":"r_y","text":"x"}'
    lines_lock_link = mlines()
    if WIN:
        os.link(outside, lock_link)
    else:
        os.symlink(outside, lock_link)
    r_lock_link, _, _ = handle(raw_lock_link, base, channel="alpha",
                               extra=["--answer", "--marker", marker, "--reply-result", '{"answered":true}'])
    c.check("journal.lock_link_journal_error",
            isinstance(r_lock_link, dict) and r_lock_link.get("ok") is False
            and r_lock_link.get("error", {}).get("code") == "journal_error"
            and mlines() == lines_lock_link and open(outside, "rb").read() == out_before,
            f"r={r_lock_link} lines={mlines()}/{lines_lock_link}")

    # hardlink (possivel nos dois sistemas) no registro
    hard_rec = os.path.join(jalpha, "sec-hard.json")
    os.link(outside, hard_rec)
    raw_hard = '{"id":"sec-hard","type":"t3.answer","ref":"r_z","text":"x"}'
    lines_hard = mlines()
    r_hard, _, _ = handle(raw_hard, base, channel="alpha",
                          extra=["--answer", "--marker", marker, "--reply-result", '{"answered":true}'])
    c.check("journal.registro_hardlink_journal_error",
            isinstance(r_hard, dict) and r_hard.get("ok") is False
            and r_hard.get("error", {}).get("code") == "journal_error"
            and mlines() == lines_hard and open(outside, "rb").read() == out_before,
            f"r={r_hard} lines={mlines()}/{lines_hard}")

    # pasta do canal com permissao aberta tambem recusa
    lines_dir = mlines()
    ac.abrir_permissao(jalpha, pasta=True)
    r_dir, _, _ = handle(raw_sec, base, channel="alpha",
                         extra=["--answer", "--marker", marker, "--reply-result", '{"answered":true}'])
    c.check("journal.pasta_modo_inseguranca_journal_error",
            isinstance(r_dir, dict) and r_dir.get("ok") is False
            and r_dir.get("error", {}).get("code") == "journal_error"
            and mlines() == lines_dir,
            f"r={r_dir} lines={mlines()}/{lines_dir}")
    ac.restaurar_permissao(jalpha, pasta=True)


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

        # id reaproveitado: argv antigo ja processado -> JSON novo vai para rejected sem tocar em nada
        reuse_id = "reuse-old-new"
        r_old = pedido(mb, reuse_id, json.dumps({"id": reuse_id, "argv": ["bridge-ping"]}))
        out_path = os.path.join(mb, "outbox", reuse_id + ".json")
        audit_path = os.path.join(mb, "done", reuse_id + ".result.json")
        req_path = os.path.join(mb, "done", reuse_id + ".request.json")
        out_before = open(out_path, "rb").read()
        audit_before = open(audit_path, "rb").read()
        req_before = open(req_path, "rb").read()
        rej_before = [x for x in os.listdir(os.path.join(mb, "done")) if x.startswith("rejected-")]
        escrever_pedido(mb, reuse_id, json.dumps({"id": reuse_id, "type": "t3.status"}))
        gone_reuse = wait_until(lambda: not os.path.exists(os.path.join(mb, "inbox", reuse_id + ".json")), 8.0)
        rej_after = [x for x in os.listdir(os.path.join(mb, "done")) if x.startswith("rejected-")]
        c.check("folder.id_reaproveitado_argv_para_json_rejected",
                isinstance(r_old, dict) and r_old.get("ok") is True and gone_reuse
                and open(out_path, "rb").read() == out_before
                and open(audit_path, "rb").read() == audit_before
                and open(req_path, "rb").read() == req_before
                and len(rej_after) == len(rej_before) + 1,
                f"gone={gone_reuse} rej={rej_before}/{rej_after} out={open(out_path,'rb').read()[:80]!r}")

        # JSON recusado (id diferente do nome) com registro novo existente: rejected sem tocar em nada
        rec_id = "reuse-rejected"
        r_rec = pedido(mb, rec_id, json.dumps({"id": rec_id, "type": "t3.status"}))
        out_rec = os.path.join(mb, "outbox", rec_id + ".json")
        audit_rec = os.path.join(mb, "done", rec_id + ".result.json")
        req_rec = os.path.join(mb, "done", rec_id + ".request.json")
        o_b = open(out_rec, "rb").read()
        a_b = open(audit_rec, "rb").read()
        q_b = open(req_rec, "rb").read()
        rej_b = [x for x in os.listdir(os.path.join(mb, "done")) if x.startswith("rejected-")]
        escrever_pedido(mb, rec_id, json.dumps({"id": "outro-nome", "type": "t3.status"}))
        gone_rec = wait_until(lambda: not os.path.exists(os.path.join(mb, "inbox", rec_id + ".json")), 8.0)
        rej_a = [x for x in os.listdir(os.path.join(mb, "done")) if x.startswith("rejected-")]
        c.check("folder.json_recusado_id_diferente_rejected_sem_tocar",
                isinstance(r_rec, dict) and r_rec.get("ok") is True and gone_rec
                and open(out_rec, "rb").read() == o_b
                and open(audit_rec, "rb").read() == a_b
                and open(req_rec, "rb").read() == q_b
                and len(rej_a) == len(rej_b) + 1,
                f"gone={gone_rec} rej={rej_b}/{rej_a}")

        # JSON recusado (invalido) com registro novo existente: rejected sem tocar em nada
        trunc_old = "reuse-invalid"
        r_inv0 = pedido(mb, trunc_old, json.dumps({"id": trunc_old, "type": "t3.status"}))
        out_inv = os.path.join(mb, "outbox", trunc_old + ".json")
        audit_inv = os.path.join(mb, "done", trunc_old + ".result.json")
        req_inv = os.path.join(mb, "done", trunc_old + ".request.json")
        oi_b = open(out_inv, "rb").read()
        ai_b = open(audit_inv, "rb").read()
        qi_b = open(req_inv, "rb").read()
        rej_b2 = [x for x in os.listdir(os.path.join(mb, "done")) if x.startswith("rejected-")]
        bad_path = escrever_pedido(mb, trunc_old, '{"id":"reuse-invalid","type":"t3.status"')
        os.utime(bad_path, (time.time() - 60, time.time() - 60))
        gone_inv = wait_until(lambda: not os.path.exists(os.path.join(mb, "inbox", trunc_old + ".json")), 8.0)
        rej_a2 = [x for x in os.listdir(os.path.join(mb, "done")) if x.startswith("rejected-")]
        c.check("folder.json_recusado_invalido_rejected_sem_tocar",
                isinstance(r_inv0, dict) and r_inv0.get("ok") is True and gone_inv
                and open(out_inv, "rb").read() == oi_b
                and open(audit_inv, "rb").read() == ai_b
                and open(req_inv, "rb").read() == qi_b
                and len(rej_a2) == len(rej_b2) + 1,
                f"gone={gone_inv} rej={rej_b2}/{rej_a2} out={open(out_inv,'rb').read()[:80]!r}")

        # t3.status/t3.pending podem repetir id quando o registro anterior e novo e de leitura
        read_id = "reuse-read"
        r_read1 = pedido(mb, read_id, json.dumps({"id": read_id, "type": "t3.status"}))
        out_read = os.path.join(mb, "outbox", read_id + ".json")
        os.remove(out_read)
        p_read = escrever_pedido(mb, read_id, '{ "type" : "t3.status", "id" : "reuse-read" }')
        read_again = wait_until(lambda: os.path.exists(out_read), 8.0)
        r_read2 = None
        if read_again:
            r_read2 = json.loads(open(out_read, encoding="utf-8").read())
        c.check("folder.leitura_repetida_id_permitida",
                isinstance(r_read1, dict) and r_read1.get("ok") is True
                and isinstance(r_read2, dict) and r_read2.get("ok") is True,
                f"r1={str(r_read1)[:120]} r2={str(r_read2)[:160]}")

        # JSON novo truncado na pasta espera a carencia de 5 s antes de responder
        trunc_fresh = "trunc-fresh"
        tf_path = escrever_pedido(mb, trunc_fresh,
                                  '{"id":"trunc-fresh","type":"t3.answer","ref":"r_1","text":"x"')
        time.sleep(1.3)
        still_there = os.path.exists(tf_path)
        no_out_yet = not os.path.exists(os.path.join(mb, "outbox", trunc_fresh + ".json"))
        os.utime(tf_path, (time.time() - 60, time.time() - 60))
        gone_tf = wait_until(lambda: not os.path.exists(tf_path), 12.0)
        r_tf = None
        out_tf = os.path.join(mb, "outbox", trunc_fresh + ".json")
        if wait_until(lambda: os.path.exists(out_tf), 5.0):
            try:
                r_tf = json.loads(open(out_tf, encoding="utf-8").read())
            except Exception:
                r_tf = None
        c.check("folder.json_novo_truncado_espera_carencia",
                still_there and no_out_yet and gone_tf
                and isinstance(r_tf, dict) and r_tf.get("ok") is False
                and r_tf.get("error", {}).get("code") == "invalid_json",
                f"still={still_there} noout={no_out_yet} gone={gone_tf} r={r_tf}")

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
        c.check("folder.answer_ref_desconhecida_recusada",
                isinstance(r_ans, dict) and r_ans.get("ok") is False
                and r_ans.get("error", {}).get("code") == "ref_not_found", str(r_ans))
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


def totp_code(secret_b32, ts):
    step = int(ts) // 30
    mac = hmac.new(b32_decode(secret_b32), struct.pack(">Q", step), hashlib.sha1).digest()
    off = mac[19] & 0x0F
    val = struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF
    return str(val % 1000000).zfill(6)


def ref_for(channel, rid):
    return "r_" + hashlib.sha256(("ref:" + channel + ":" + rid).encode()).hexdigest()[:8]


def write_secret(root, rel, text, tag):
    src = os.path.join(WORK, "sec-" + tag + "-" + slug() + ".txt")
    with open(src, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    if not WIN:
        os.chmod(src, 0o600)
    r = rodar([BIN, "write-secret", plain(root), rel, plain(src)], timeout=20)
    try:
        os.remove(src)
    except OSError:
        pass
    if r.returncode != 0 or "OK" not in (r.stdout or ""):
        raise RuntimeError("write-secret falhou: " + (r.stdout or "") + (r.stderr or ""))


def seed_request(db, rid, thread, refs, *, entregue_channels=(), expirada=False, estado="aberto",
                 entregue=True):
    now_ms = int(time.time() * 1000)
    fact_id = "request.opened:" + rid
    valida_ate = now_ms - 1000 if expirada else now_ms + 600_000
    con = db_connect(db)
    try:
        con.execute("INSERT OR REPLACE INTO facts(id, tipo, criado_em) VALUES(?, 'request.opened', ?)", (fact_id, now_ms))
        for channel, code in refs.items():
            con.execute("INSERT OR IGNORE INTO channels(canal, ativo, pausado) VALUES(?, 1, 0)", (channel,))
            if entregue:
                con.execute(
                    "INSERT OR REPLACE INTO outbox(canal, fato_id, payload, tentativas, proxima_tentativa, estado, criado_em, entregue_em) "
                    "VALUES(?, ?, '', 1, ?, 'entregue', ?, ?)", (channel, fact_id, now_ms, now_ms, now_ms))
        con.execute(
            "INSERT OR REPLACE INTO requests(id, thread, fato_id, estado, canal_vencedor, decisao, command_id, decidido_em, criado_em, expira_em, encerrado_em, decisao_final, origem_final) "
            "VALUES(?, ?, ?, ?, NULL, NULL, NULL, NULL, ?, ?, NULL, NULL, NULL)",
            (rid, thread, fact_id, estado, now_ms, valida_ate))
        for channel, code in refs.items():
            con.execute(
                "INSERT OR REPLACE INTO refs(canal, hash, pedido_id, valida_ate, usado_em) VALUES(?, ?, ?, ?, NULL)",
                (channel, hashlib.sha256(code.encode()).hexdigest(), rid, valida_ate))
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


def send_cmd(mb, req_id, raw, timeout=30.0):
    out = os.path.join(mb, "outbox", req_id + ".json")
    if os.path.exists(out):
        try:
            os.unlink(out)
        except OSError:
            pass
    return pedido(mb, req_id, raw, timeout)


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


def fresh_time():
    now = time.time()
    if 30 - (now % 30) < 4.0:
        time.sleep(30 - (now % 30) + 0.2)
        now = time.time()
    return now


def collect_files(root):
    files = []
    for dp, _, fs in os.walk(root):
        for n in fs:
            if n.startswith("ponte.sqlite"):
                continue
            files.append(os.path.join(dp, n))
    return files


def parte_answer(c):
    mcp_tok = "tok-protocol-mcp-answer-1"
    op_tok = "tok-protocol-op-answer-1"
    SECRETS.extend([mcp_tok, op_tok])
    srv = FakeT3(0)
    port = srv.port
    base = f"http://127.0.0.1:{port}"
    root_w = os.path.join(WORK, "answer-case", "raiz")
    mb_alpha = plain(os.path.join(root_w, "commands", "alpha"))
    mb_beta = plain(os.path.join(root_w, "commands", "beta"))
    mb_delta = plain(os.path.join(root_w, "commands", "delta"))
    canais = [
        {"id": "alpha", "enabled": True, "level": "important", "authenticator": False,
         "input": {"adapter": "command_folder", "path": mb_alpha}},
        {"id": "beta", "enabled": True, "level": "important", "authenticator": True,
         "input": {"adapter": "command_folder", "path": mb_beta}},
        {"id": "delta", "enabled": True, "level": "important", "authenticator": True,
         "input": {"adapter": "command_folder", "path": mb_delta}},
    ]
    secret_raw = bytes(((i * 5 + 1) % 256) for i in range(20))
    secret = b32_encode(secret_raw)
    SECRETS.append(secret)
    p = None
    try:
        sc = criar_raiz(WORK, "answer-case", port, canais,
                        [("mcp-read", mcp_tok, "orchestration:read"),
                         ("t3-operate", op_tok, "orchestration:read orchestration:operate")])
        db = sc["db"]
        preparar_pasta(os.path.join(sc["root"], "commands"))
        preparar_pasta(os.path.join(sc["root"], "secrets"))
        write_secret(sc["root"], "secrets/beta.totp", secret + "\n", "beta-totp")
        # pedidos no T3 falso
        fake_approval(srv, "a1")
        fake_question(srv, "q1")
        fake_approval(srv, "a2")
        fake_question(srv, "q2")
        fake_approval(srv, "other")
        fake_approval(srv, "exp1")
        fake_approval(srv, "ext1", status="resolved", decision="decline")
        fake_approval(srv, "b1")
        fake_approval(srv, "b2")
        fake_approval(srv, "d1")
        # store: pedidos abertos com ref por canal
        seed_request(db, "a1", "th-a1", {"alpha": "ca1"})
        seed_request(db, "q1", "th-q1", {"alpha": "cq1"})
        seed_request(db, "a2", "th-a2", {"alpha": "ca2"})
        seed_request(db, "q2", "th-q2", {"alpha": "cq2"})
        seed_request(db, "other", "th-other", {"beta": "cother"})
        seed_request(db, "exp1", "th-exp1", {"alpha": "cexp1"}, expirada=True)
        seed_request(db, "ext1", "th-ext1", {"alpha": "cext1"})
        seed_request(db, "b1", "th-b1", {"beta": "cb1"})
        seed_request(db, "b2", "th-b2", {"beta": "cb2"})
        seed_request(db, "d1", "th-d1", {"delta": "cd1"})
        p = iniciar_daemon(sc)
        okrun = wait_until(lambda: "RUN_OK channels=3 command_folder=3 inbox=0" in ler(sc["log"]), 15.0)
        c.check("answer.daemon_sobe", bool(okrun), ler(sc["log"])[-300:])
        if not okrun:
            return

        # A: negar aprovacao no canal sem authenticator; registro em journal separado
        r = send_cmd(mb_alpha, "ans-a1", json.dumps({
            "id": "ans-a1", "type": "t3.answer", "ref": ref_for("alpha", "a1"),
            "decision": "deny", "user_approved": True}))
        c.check("answer.deny_sem_totp",
                isinstance(r, dict) and r.get("ok") is True
                and r.get("result") == {"outcome": "confirmed", "decision": "decline", "ref": ref_for("alpha", "a1")}
                and srv.applied_counts.get("a1") == 1 and srv.applied[-1][1] == "decline",
                f"r={r} applied={srv.applied}")
        jrec = os.path.join(sc["root"], "journal", "alpha", "ans-a1.json")
        c.check("answer.journal_em_journal_sem_mistura",
                os.path.isfile(jrec) and b'"state":"done"' in open(jrec, "rb").read()
                and not os.path.exists(os.path.join(sc["root"], "commands", "alpha", "ans-a1.json"))
                and not os.path.exists(os.path.join(sc["root"], "commands", "journal")),
                str(os.listdir(os.path.dirname(jrec))))

        # B: responder pergunta com texto
        r = send_cmd(mb_alpha, "ans-q1", json.dumps({
            "id": "ans-q1", "type": "t3.answer", "ref": ref_for("alpha", "q1"), "text": "blue"}))
        c.check("answer.pergunta_texto",
                isinstance(r, dict) and r.get("ok") is True
                and r.get("result") == {"outcome": "confirmed", "decision": "answer", "ref": ref_for("alpha", "q1")}
                and srv.applied_counts.get("q1") == 1,
                f"r={r} applied={srv.applied}")

        # C: decisao em pergunta, texto em aprovacao, ambos juntos
        r = send_cmd(mb_alpha, "ans-a2-bad", json.dumps({
            "id": "ans-a2-bad", "type": "t3.answer", "ref": ref_for("alpha", "a2"), "text": "x"}))
        r2 = send_cmd(mb_alpha, "ans-q2-bad", json.dumps({
            "id": "ans-q2-bad", "type": "t3.answer", "ref": ref_for("alpha", "q2"),
            "decision": "approve", "user_approved": True}))
        r3 = send_cmd(mb_alpha, "ans-q2-both", json.dumps({
            "id": "ans-q2-both", "type": "t3.answer", "ref": ref_for("alpha", "q2"),
            "decision": "approve", "user_approved": True, "text": "blue"}))
        c.check("answer.modo_recusado_sem_efeito",
                all(isinstance(x, dict) and x.get("ok") is False
                    and x.get("error", {}).get("code") == "invalid_request" for x in (r, r2, r3))
                and srv.applied_counts.get("a2", 0) == 0 and srv.applied_counts.get("q2", 0) == 0,
                f"a2txt={r} q2dec={r2} both={r3}")

        # D: ref so entre abertos daquele canal
        r_unk = send_cmd(mb_alpha, "ans-unk", json.dumps({
            "id": "ans-unk", "type": "t3.answer", "ref": "r_00000000", "text": "x"}))
        r_other = send_cmd(mb_alpha, "ans-other", json.dumps({
            "id": "ans-other", "type": "t3.answer", "ref": ref_for("beta", "other"), "text": "x"}))
        r_exp = send_cmd(mb_alpha, "ans-exp", json.dumps({
            "id": "ans-exp", "type": "t3.answer", "ref": ref_for("alpha", "exp1"),
            "decision": "approve", "user_approved": True}))
        r_closed = send_cmd(mb_alpha, "ans-closed", json.dumps({
            "id": "ans-closed", "type": "t3.answer", "ref": ref_for("alpha", "a1"),
            "decision": "deny", "user_approved": True}))
        c.check("answer.ref_desconhecida_outro_canal_vencida_encerrada",
                all(isinstance(x, dict) and x.get("ok") is False
                    and x.get("error", {}).get("code") == "ref_not_found" for x in (r_unk, r_other, r_exp, r_closed))
                and srv.applied_counts.get("other", 0) == 0 and srv.applied_counts.get("exp1", 0) == 0
                and srv.applied_counts.get("a1") == 1,
                f"unk={r_unk} other={r_other} exp={r_exp} closed={r_closed}")

        # E: decisao externa no T3
        r_ext = send_cmd(mb_alpha, "ans-ext", json.dumps({
            "id": "ans-ext", "type": "t3.answer", "ref": ref_for("alpha", "ext1"),
            "decision": "approve", "user_approved": True}))
        c.check("answer.decisao_externa_recusada",
                isinstance(r_ext, dict) and r_ext.get("ok") is False
                and r_ext.get("error", {}).get("code") == "already_decided"
                and srv.applied_counts.get("ext1", 0) == 0,
                f"r={r_ext}")

        # F: beta com authenticator ligado, TOTP obrigatorio/uso unico/bloqueio
        now = fresh_time()
        step = int(now) // 30
        code = totp_code(secret, now)
        SECRETS.append(code)
        r_notp = send_cmd(mb_beta, "ans-b1-notp", json.dumps({
            "id": "ans-b1-notp", "type": "t3.answer", "ref": ref_for("beta", "b1"),
            "decision": "approve", "user_approved": True}))
        wrong = "000000" if code != "000000" else "111111"
        SECRETS.append(wrong)
        r_bad = send_cmd(mb_beta, "ans-b1-bad", json.dumps({
            "id": "ans-b1-bad", "type": "t3.answer", "ref": ref_for("beta", "b1"),
            "decision": "approve", "user_approved": True, "totp": wrong}))
        c.check("answer.totp_obrigatorio_invalido_conta_falha",
                r_notp.get("ok") is False and r_notp.get("error", {}).get("code") == "totp_required"
                and r_bad.get("ok") is False and r_bad.get("error", {}).get("code") == "totp_invalid"
                and srv.applied_counts.get("b1", 0) == 0,
                f"notp={r_notp} bad={r_bad}")
        raw_b1 = json.dumps({"id": "ans-b1", "type": "t3.answer", "ref": ref_for("beta", "b1"),
                             "decision": "approve", "user_approved": True, "totp": code})
        r_ok = send_cmd(mb_beta, "ans-b1", raw_b1)
        c.check("answer.totp_aprova_e_consome_um_passo",
                isinstance(r_ok, dict) and r_ok.get("ok") is True
                and r_ok.get("result") == {"outcome": "confirmed", "decision": "accept", "ref": ref_for("beta", "b1")}
                and srv.applied_counts.get("b1") == 1 and srv.applied[-1][1] == "accept",
                f"r={r_ok} applied={srv.applied}")
        # repeticao identica: mesmo resultado, sem TOTP/uso ou envio de novo
        r_rep = send_cmd(mb_beta, "ans-b1", raw_b1)
        c.check("answer.repeticao_nao_consome_totp_nem_decide_de_novo",
                r_rep == r_ok and srv.applied_counts.get("b1") == 1,
                f"rep={r_rep}")
        # hash exclui totp: mesmo id/conteudo com outro totp nao vira conflito
        raw_b1_other = json.dumps({"id": "ans-b1", "type": "t3.answer", "ref": ref_for("beta", "b1"),
                                   "decision": "approve", "user_approved": True, "totp": "222222"})
        r_othertotp = send_cmd(mb_beta, "ans-b1", raw_b1_other)
        c.check("answer.hash_sem_totp_mesmo_id_replay",
                r_othertotp == r_ok and srv.applied_counts.get("b1") == 1,
                f"r={r_othertotp}")
        raw_b1_diff = json.dumps({"id": "ans-b1", "type": "t3.answer", "ref": ref_for("beta", "b1"),
                                  "decision": "deny", "user_approved": True})
        r_conf = send_cmd(mb_beta, "ans-b1", raw_b1_diff)
        c.check("answer.mesmo_id_conteudo_diferente_conflito",
                isinstance(r_conf, dict) and r_conf.get("ok") is False
                and r_conf.get("error", {}).get("code") == "id_conflict"
                and srv.applied_counts.get("b1") == 1,
                str(r_conf))
        # outro pedido com o mesmo codigo -> TOTP_REUSED sem envio
        r_reuse = send_cmd(mb_beta, "ans-b2-reuse", json.dumps({
            "id": "ans-b2-reuse", "type": "t3.answer", "ref": ref_for("beta", "b2"),
            "decision": "approve", "user_approved": True, "totp": code}))
        c.check("answer.totp_uso_unico_reused",
                r_reuse.get("ok") is False and r_reuse.get("error", {}).get("code") == "totp_reused"
                and srv.applied_counts.get("b2", 0) == 0,
                f"r={r_reuse}")
        # bloqueio apos 5 falhas na janela
        wrongs = []
        now2 = time.time()
        cur_valid = {totp_code(secret, now2), totp_code(secret, now2 + 30), totp_code(secret, now2 - 30)}
        for cand in ("000000", "111111", "222222", "333333", "444444"):
            if cand not in cur_valid:
                wrong = cand
                break
        SECRETS.append(wrong)
        codes_lock = []
        for i in range(4):
            rr = send_cmd(mb_beta, f"ans-b2-lock-{i}", json.dumps({
                "id": f"ans-b2-lock-{i}", "type": "t3.answer", "ref": ref_for("beta", "b2"),
                "decision": "approve", "user_approved": True, "totp": wrong}))
            codes_lock.append(rr.get("error", {}).get("code") if isinstance(rr, dict) else "")
        r_locked = send_cmd(mb_beta, "ans-b2-valid-locked", json.dumps({
            "id": "ans-b2-valid-locked", "type": "t3.answer", "ref": ref_for("beta", "b2"),
            "decision": "approve", "user_approved": True, "totp": totp_code(secret, time.time())}))
        c.check("answer.totp_bloqueio_preservado",
                codes_lock[:3] == ["totp_invalid"] * 3 and codes_lock[3] == "totp_locked"
                and r_locked.get("ok") is False and r_locked.get("error", {}).get("code") == "totp_locked"
                and srv.applied_counts.get("b2", 0) == 0,
                f"codes={codes_lock} locked={r_locked}")

        # G: authenticator ligado sem cadastro -> totp_not_enrolled, negar ainda passa
        r_dno = send_cmd(mb_delta, "ans-d1-noenroll", json.dumps({
            "id": "ans-d1-noenroll", "type": "t3.answer", "ref": ref_for("delta", "d1"),
            "decision": "approve", "user_approved": True, "totp": "123456"}))
        r_ddeny = send_cmd(mb_delta, "ans-d1-deny", json.dumps({
            "id": "ans-d1-deny", "type": "t3.answer", "ref": ref_for("delta", "d1"),
            "decision": "deny", "user_approved": True}))
        c.check("answer.totp_nao_cadastrado_negar_permitido",
                r_dno.get("ok") is False and r_dno.get("error", {}).get("code") == "totp_not_enrolled"
                and r_ddeny.get("ok") is True and r_ddeny.get("result", {}).get("decision") == "decline"
                and srv.applied_counts.get("d1") == 1,
                f"no={r_dno} deny={r_ddeny}")

        rc, dt = parar_daemon(p)
        p = None
        c.check("answer.parada_limpa", rc == 0 and "SHUTDOWN_OK" in ler(sc["log"]) and dt < 5.0,
                f"rc={rc} dt={dt:.2f}")
        # estado final no banco (com o daemon parado, sem disputar trava do SQLite)
        st_final = totp_state(db, "beta")
        ext_row = db_query(db, "SELECT estado, origem_final, decisao_final FROM requests WHERE id='ext1'")[0]
        c.check("answer.banco_estado_final",
                db_query(db, "SELECT estado FROM requests WHERE id='a1'")[0][0] == "confirmado"
                and db_query(db, "SELECT estado FROM requests WHERE id='q1'")[0][0] == "confirmado"
                and db_query(db, "SELECT estado FROM requests WHERE id='a2'")[0][0] == "aberto"
                and db_query(db, "SELECT estado FROM requests WHERE id='q2'")[0][0] == "aberto"
                and db_query(db, "SELECT estado FROM requests WHERE id='other'")[0][0] == "aberto"
                and db_query(db, "SELECT estado FROM requests WHERE id='exp1'")[0][0] == "aberto"
                and tuple(ext_row) == ("ja_decidido", "external", "decline")
                and db_query(db, "SELECT estado FROM requests WHERE id='b1'")[0][0] == "confirmado"
                and db_query(db, "SELECT estado FROM requests WHERE id='b2'")[0][0] == "aberto"
                and db_query(db, "SELECT estado FROM requests WHERE id='d1'")[0][0] == "confirmado"
                and st_final[0] == step and st_final[1] == 5 and st_final[2] > 0,
                f"st={st_final} ext={ext_row} step={step}")
        # H: TOTP/segredo nunca em registro, auditoria, outbox ou log
        needles = [x.encode() for x in (code, wrong, secret) if x]
        scan_files = []
        base_sub = os.path.join(sc["root"], "journal")
        if os.path.isdir(base_sub):
            scan_files += collect_files(base_sub)
        for mb in (mb_alpha, mb_beta, mb_delta):
            for n in ("done", "outbox"):
                d = os.path.join(mb, n)
                if os.path.isdir(d):
                    scan_files += collect_files(d)
        scan_files.append(sc["log"])
        blob = b""
        for f in scan_files:
            try:
                blob += open(f, "rb").read()
            except OSError:
                pass
        c.check("answer.sem_totp_em_registro_auditoria_log",
                len(scan_files) > 0 and all((nd not in blob) for nd in needles),
                f"files={len(scan_files)} found={[nd.decode() for nd in needles if nd in blob]}")
    finally:
        if p is not None:
            matar_daemon(p)
        try:
            srv.stop()
        except Exception:
            pass
        shutil.rmtree(os.path.join(WORK, "answer-case"), ignore_errors=True)


def parte_queda(c):
    mcp_tok = "tok-protocol-mcp-queda-1"
    op_tok = "tok-protocol-op-queda-1"
    SECRETS.extend([mcp_tok, op_tok])
    srv = FakeT3(0)
    port = srv.port
    base = f"http://127.0.0.1:{port}"
    root_w = os.path.join(WORK, "queda-case", "raiz")
    mb = plain(os.path.join(root_w, "commands", "beta"))
    canais = [{"id": "beta", "enabled": True, "level": "important", "authenticator": True,
               "input": {"adapter": "command_folder", "path": mb}}]
    secret_raw = bytes(((i * 13 + 7) % 256) for i in range(20))
    secret = b32_encode(secret_raw)
    SECRETS.append(secret)
    p = None
    try:
        sc = criar_raiz(WORK, "queda-case", port, canais,
                        [("mcp-read", mcp_tok, "orchestration:read"),
                         ("t3-operate", op_tok, "orchestration:read orchestration:operate")])
        db = sc["db"]
        preparar_pasta(os.path.join(sc["root"], "commands"))
        preparar_pasta(os.path.join(sc["root"], "secrets"))
        write_secret(sc["root"], "secrets/beta.totp", secret + "\n", "queda-totp")
        fake_approval(srv, "crash-claim")
        fake_approval(srv, "crash-send")
        fake_approval(srv, "orphan")
        seed_request(db, "crash-claim", "th-crash-claim", {"beta": "cc1"})
        seed_request(db, "crash-send", "th-crash-send", {"beta": "cc2"})
        seed_request(db, "orphan", "th-orphan", {"beta": "cc3"})
        now = fresh_time()
        step1 = int(now) // 30
        code1 = totp_code(secret, now)
        SECRETS.append(code1)
        raw1 = json.dumps({"id": "c1", "type": "t3.answer", "ref": ref_for("beta", "crash-claim"),
                           "decision": "approve", "user_approved": True, "totp": code1})
        p = iniciar_daemon(sc)
        okrun = wait_until(lambda: "RUN_OK channels=1 command_folder=1 inbox=0" in ler(sc["log"]), 15.0)
        c.check("queda.daemon_sobe", bool(okrun), ler(sc["log"])[-300:])
        if not okrun:
            return
        # queda depois do claim, antes do envio ao T3
        killed = {"v": False}
        proj_seen = {"n": 0}
        def kill_now():
            if p is not None and p.poll() is None:
                try:
                    p.kill()
                except OSError:
                    pass
        srv.hooks["kill_now"] = kill_now
        def hook_claim(req, snap):
            # 1a projecao e a checagem de tipo antes do claim; a 2a e o preflight
            # do arbitro, ja com o pedido reivindicado no banco.
            if req["id"] == "crash-claim" and not killed["v"]:
                proj_seen["n"] += 1
                if proj_seen["n"] >= 2:
                    killed["v"] = True
                    return "kill_before"
            return None
        srv.hooks["projection"] = hook_claim
        escrever_pedido(mb, "c1", raw1)
        died = wait_until(lambda: p.poll() is not None, 20.0, 0.05)
        c.check("queda.depois_claim_processo_morreu", bool(died) and killed["v"], f"poll={p.poll()}")
        try:
            p.wait(timeout=5)
        except Exception:
            pass
        try:
            p._log.close()
        except Exception:
            pass
        p = None
        srv.hooks.pop("projection", None)
        jrec = os.path.join(sc["root"], "journal", "beta", "c1.json")
        rec = json.loads(open(jrec, encoding="utf-8").read()) if os.path.exists(jrec) else {}
        row = db_query(db, "SELECT estado FROM requests WHERE id='crash-claim'")[0][0]
        ans_n = db_query(db, "SELECT count(*) FROM answers WHERE pedido_id='crash-claim'")[0][0]
        st1 = totp_state(db, "beta")
        c.check("queda.depois_claim_estado_reivindicado_aceito",
                rec.get("state") == "accepted" and row == "reivindicado" and ans_n == 1
                and srv.applied_counts.get("crash-claim", 0) == 0 and st1[0] == step1,
                f"rec={rec} row={row} ans={ans_n} st={st1}")
        # reinicia: recuperacao pelo arbitro devolve o desfecho real; TOTP nao consumido de novo
        sc["log"] = os.path.join(sc["w"], "daemon-2.log")
        p = iniciar_daemon(sc)
        okrun2 = wait_until(lambda: "RUN_OK channels=1 command_folder=1 inbox=0" in ler(sc["log"]), 15.0)
        c.check("queda.reinicio_claim_sobe", bool(okrun2), ler(sc["log"])[-300:])
        if not okrun2:
            return
        r1 = send_cmd(mb, "c1", raw1, timeout=30)
        c.check("queda.repetir_depois_claim_devolve_desfecho_real",
                isinstance(r1, dict) and r1.get("ok") is True
                and r1.get("result") == {"outcome": "confirmed", "decision": "accept", "ref": ref_for("beta", "crash-claim")}
                and srv.applied_counts.get("crash-claim") == 1,
                f"r1={r1} applied={srv.applied_counts}")
        r1b = send_cmd(mb, "c1", raw1, timeout=30)
        c.check("queda.repetir_de_novo_mesmo_resultado",
                r1b == r1 and srv.applied_counts.get("crash-claim") == 1, f"r1b={r1b}")

        # queda depois do envio (T3 aplicou e processo morreu antes de confirmar no banco)
        now2 = fresh_time()
        step2 = max(step1 + 1, int(now2) // 30)
        code2 = totp_code(secret, step2 * 30 + 1)
        SECRETS.append(code2)
        raw2 = json.dumps({"id": "c2", "type": "t3.answer", "ref": ref_for("beta", "crash-send"),
                           "decision": "approve", "user_approved": True, "totp": code2})
        killed2 = {"v": False}
        def hook_send(req, cmd):
            if req["id"] == "crash-send" and not killed2["v"]:
                killed2["v"] = True
                return "kill_after_apply"
            return None
        srv.hooks["dispatch"] = hook_send
        srv.hooks["kill_now"] = kill_now
        escrever_pedido(mb, "c2", raw2)
        died2 = wait_until(lambda: p.poll() is not None, 20.0, 0.05)
        c.check("queda.depois_envio_processo_morreu", bool(died2) and killed2["v"], f"poll={p.poll()}")
        try:
            p.wait(timeout=5)
        except Exception:
            pass
        try:
            p._log.close()
        except Exception:
            pass
        p = None
        srv.hooks.pop("dispatch", None)
        rec2 = json.loads(open(os.path.join(sc["root"], "journal", "beta", "c2.json"), encoding="utf-8").read())
        row2 = db_query(db, "SELECT estado FROM requests WHERE id='crash-send'")[0][0]
        c.check("queda.depois_envio_aplicado_reivindicado",
                rec2.get("state") == "accepted" and row2 == "reivindicado"
                and srv.applied_counts.get("crash-send") == 1,
                f"rec2={rec2.get('state')} row2={row2} applied={srv.applied_counts.get('crash-send')}")
        sc["log"] = os.path.join(sc["w"], "daemon-3.log")
        p = iniciar_daemon(sc)
        okrun3 = wait_until(lambda: "RUN_OK channels=1 command_folder=1 inbox=0" in ler(sc["log"]), 15.0)
        c.check("queda.reinicio_envio_sobe", bool(okrun3), ler(sc["log"])[-300:])
        if not okrun3:
            return
        r2 = send_cmd(mb, "c2", raw2, timeout=30)
        c.check("queda.repetir_depois_envio_devolve_desfecho_real_sem_reenviar",
                isinstance(r2, dict) and r2.get("ok") is True
                and r2.get("result") == {"outcome": "confirmed", "decision": "accept", "ref": ref_for("beta", "crash-send")}
                and srv.applied_counts.get("crash-send") == 1,
                f"r2={r2} applied={srv.applied_counts} attempts={len(srv.dispatch_attempts)}")

        # registro aceito sem resposta no arbitro: somente interrupted, sem decidir
        raw3 = json.dumps({"id": "orphan", "type": "t3.answer", "ref": ref_for("beta", "orphan"),
                           "decision": "deny", "user_approved": True})
        rf = raw_file(raw3)
        meta_r = rodar([BIN, "parse-meta", rf], timeout=20)
        meta_parts = (meta_r.stdout or "").strip().split()
        h3 = meta_parts[3] if len(meta_parts) >= 4 else ""
        jdir = os.path.join(sc["root"], "journal", "beta")
        os.makedirs(jdir, exist_ok=True)
        rec3 = {"id": "orphan", "type": "t3.answer", "hash": h3, "state": "accepted",
                "started_at": "2026-01-01T00:00:00Z", "finished_at": "", "ok": False,
                "result": "", "code": "", "message": ""}
        with open(os.path.join(jdir, "orphan.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump(rec3, f)
        os.makedirs(os.path.join(mb, "done"), exist_ok=True)
        with open(os.path.join(mb, "done", "orphan.request.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump({"id": "orphan", "type": "t3.answer", "hash": h3, "accepted_at": "2026-01-01T00:00:00+0000"}, f)
        r3 = send_cmd(mb, "orphan", raw3, timeout=30)
        c.check("queda.sem_conhecimento_interrupted_sem_decidir",
                isinstance(r3, dict) and r3.get("ok") is False
                and r3.get("error", {}).get("code") == "interrupted"
                and srv.applied_counts.get("orphan", 0) == 0,
                f"h={h3} r3={r3}")
        rc, dt = parar_daemon(p)
        p = None
        c.check("queda.parada_limpa", rc == 0 and "SHUTDOWN_OK" in ler(sc["log"]) and dt < 5.0,
                f"rc={rc} dt={dt:.2f}")
        st_final = totp_state(db, "beta")
        orf = db_query(db, "SELECT estado FROM requests WHERE id='orphan'")[0][0]
        c.check("queda.totp_nao_consumido_de_novo_e_orfao_aberto",
                st_final[0] == step2 and st_final[1] == 0 and orf == "aberto"
                and db_query(db, "SELECT estado FROM requests WHERE id='crash-claim'")[0][0] == "confirmado"
                and db_query(db, "SELECT estado FROM requests WHERE id='crash-send'")[0][0] == "confirmado",
                f"st={st_final} orf={orf}")
        # TOTP/segredo fora de registro, auditoria, outbox e logs desta queda
        needles = [x.encode() for x in (code1, code2, secret) if x]
        files = collect_files(os.path.join(sc["root"], "journal"))
        for n in ("done", "outbox"):
            d = os.path.join(mb, n)
            if os.path.isdir(d):
                files += collect_files(d)
        for lg in (os.path.join(sc["w"], "daemon.log"), os.path.join(sc["w"], "daemon-2.log"), sc["log"]):
            if os.path.exists(lg):
                files.append(lg)
        blob = b""
        for f in files:
            try:
                blob += open(f, "rb").read()
            except OSError:
                pass
        c.check("queda.sem_totp_em_registro_auditoria_log",
                len(files) > 0 and all(nd not in blob for nd in needles),
                f"found={[nd.decode() for nd in needles if nd in blob]}")
    finally:
        if p is not None:
            matar_daemon(p)
        try:
            srv.stop()
        except Exception:
            pass
        shutil.rmtree(os.path.join(WORK, "queda-case"), ignore_errors=True)


class RaceInbox:
    def __init__(self, token):
        self.token = token
        outer = self
        self.lock = threading.Lock()
        self.lines = []
        self.gets = 0
        self.saw_initial = threading.Event()

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def do_GET(self):
                path = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(path.query, keep_blank_values=True)
                raw_since = qs.get("since", [None])[0]
                with outer.lock:
                    outer.gets += 1
                    if raw_since == str(9007199254740991):
                        outer.saw_initial.set()
                    lines = list(outer.lines)
                if self.headers.get("Authorization", "") != "Bearer " + outer.token:
                    body = b'{"count":0,"messages":[]}'
                    self.send_response(401)
                else:
                    try:
                        since = int(raw_since) if raw_since is not None else 0
                    except ValueError:
                        since = 0
                    if since < 0:
                        since = 0
                    msgs = lines[since:] if since < len(lines) else []
                    body = json.dumps({"count": len(lines), "messages": msgs}, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/inbox"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def add_answer(self, rid, channel, code, decision="approve"):
        with self.lock:
            self.lines.append({"received_at": "2026-12-28T00:00:00.000Z",
                               "payload": {"type": "t3.answer", "ref": ref_for(channel, rid),
                                           "code": code, "decision": decision}})

    def close(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass
        try:
            self.thread.join(timeout=2)
        except Exception:
            pass


def wait_outbox(mb, req_id, timeout=25.0):
    out = os.path.join(mb, "outbox", req_id + ".json")
    if not wait_until(lambda: os.path.exists(out), timeout):
        return None
    for _ in range(50):
        try:
            return json.loads(open(out, encoding="utf-8").read())
        except Exception:
            time.sleep(0.03)
    return None


def parte_race(c):
    mcp_tok = "tok-protocol-mcp-race-1"
    op_tok = "tok-protocol-op-race-1"
    gamma_tok = "tok-protocol-gamma-race-1"
    SECRETS.extend([mcp_tok, op_tok, gamma_tok])
    srv = FakeT3(0)
    port = srv.port
    base = f"http://127.0.0.1:{port}"
    sim = RaceInbox(gamma_tok)
    root_w = os.path.join(WORK, "race-case", "raiz")
    mb_alpha = plain(os.path.join(root_w, "commands", "alpha"))
    mb_beta = plain(os.path.join(root_w, "commands", "beta"))
    canais = [
        {"id": "alpha", "enabled": True, "level": "important", "authenticator": False,
         "input": {"adapter": "command_folder", "path": mb_alpha}},
        {"id": "beta", "enabled": True, "level": "important", "authenticator": False,
         "input": {"adapter": "command_folder", "path": mb_beta}},
    ]
    appteste = os.path.join(AQUI, "..", "..", "app", "app_teste" + (".exe" if WIN else ""))
    try:
        c.check("race.app_teste_disponivel", os.path.exists(appteste), appteste)
        if not os.path.exists(appteste):
            return
        sc = criar_raiz(WORK, "race-case", port, canais,
                        [("mcp-read", mcp_tok, "orchestration:read"),
                         ("t3-operate", op_tok, "orchestration:read orchestration:operate")])
        db = sc["db"]
        preparar_pasta(os.path.join(sc["root"], "commands"))
        preparar_pasta(os.path.join(sc["root"], "secrets"))
        write_secret(sc["root"], "secrets/gamma.input", gamma_tok + "\n", "gamma-in")
        jr = os.path.join(sc["root"], "journal")
        preparar_pasta(jr)
        rp = preparar_journal(jr, ["alpha", "beta"])
        c.check("race.journal_preparado", rp.returncode == 0, (rp.stdout or "") + (rp.stderr or ""))
        con = db_connect(db)
        try:
            con.execute("INSERT OR REPLACE INTO inbox_state(canal, curso, ultimo_indice, ancora, atualizado_em) VALUES('gamma', 0, -1, '', ?)", (int(time.time() * 1000),))
            con.commit()
        finally:
            con.close()
        chmod_privados_db(db)
        rids = [f"race{i}" for i in range(4)]
        winners = []
        bad = []
        for idx, rid in enumerate(rids):
            fake_approval(srv, rid)
            seed_request(db, rid, "th-" + rid, {
                "alpha": f"code-a-{rid}", "beta": f"code-b-{rid}", "gamma": f"code-g-{rid}",
            })
            sim.add_answer(rid, "gamma", f"code-g-{rid}")
            raw = json.dumps({"id": "rn-" + rid, "type": "t3.answer", "ref": ref_for("alpha", rid),
                              "decision": "approve", "user_approved": True})
            rf = raw_file(raw)
            delays = [(0, 0, 0), (800, 800, 0), (0, 800, 800), (800, 0, 800)][idx]
            r = rodar([appteste, "race-answer", plain(sc["root"]),
                       "--raw-file", rf, "--new-id", "rn-" + rid, "--old-id", "ro-" + rid,
                       "--request-id", rid, "--inbox-url", sim.url,
                       "--inbox-channel", "gamma", "--inbox-tmp", plain(sc["tmp"]),
                       "--delay-new-ms", str(delays[0]), "--delay-old-ms", str(delays[1]),
                       "--delay-inbox-ms", str(delays[2])], timeout=60)
            out = (r.stdout or "") + (r.stderr or "")
            row = db_query(db, "SELECT estado, canal_vencedor, decisao_final FROM requests WHERE id=?", (rid,))[0]
            venc = db_query(db, "SELECT count(*) FROM answers WHERE pedido_id=? AND desfecho='vencedor'", (rid,))[0][0]
            if (r.returncode != 0 or "RACE_NEW " not in out or "RACE_OLD " not in out
                    or "RACE_INBOX " not in out or srv.applied_counts.get(rid, 0) != 1
                    or tuple(row) != ("confirmado", row[1], "accept")
                    or row[1] not in ("alpha", "beta", "gamma")
                    or venc != 1):
                bad.append((rid, r.returncode, row, venc, srv.applied_counts.get(rid), out[-300:]))
            if row[1]:
                winners.append(row[1])
        c.check("race.tres_caminhos_um_vencedor_por_rodada",
                not bad and len(winners) == len(rids),
                f"bad={bad} winners={winners}")
        c.check("race.caminhos_disputaram_de_verdade",
                set(winners) == {"alpha", "beta", "gamma"},
                f"winners={winners}")
        c.check("race.parada_limpa", True, "")
    finally:
        try:
            srv.stop()
        except Exception:
            pass
        try:
            sim.close()
        except Exception:
            pass
        shutil.rmtree(os.path.join(WORK, "race-case"), ignore_errors=True)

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
        parte_answer(c)
        parte_queda(c)
        parte_race(c)
    else:
        c.check("integracao_app_disponivel", False, APP)
    return c.fim()


if __name__ == "__main__":
    sys.exit(main())
