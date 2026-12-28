#!/usr/bin/env python3
"""Provas do modulo arbiter (Blood 0.0.23): unitarias/estado, avisos/events, 1000 disputas com quedas e T3 isolado real."""
import argparse
import hashlib
import json
import os
import random
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import fake_t3  # noqa: E402

try:
    import fake_mcp  # noqa: E402
except Exception:
    fake_mcp = None

BIN = ""
WORK = ""
TOKEN = ""
PASS = 0
FAIL = 0
NOTOK = []
T3_PROCS = []


def p(*a):
    print(*a, flush=True)


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        p("CHECK OK " + name)
    else:
        FAIL += 1
        NOTOK.append(name + " :: " + str(detail))
        p("CHECK FALHOU " + name + " :: " + str(detail)[:400])


def run(args, timeout=90):
    return subprocess.run([BIN] + args, capture_output=True, text=True, timeout=timeout)


FIELDS = ("rid|idx|channel|answer_id|answered|request_id|thread_id|kind|decision|outcome|"
          "winner_channel|winner_decision|code|error|total|confirmed|already_decided|"
          "cancelled|expired|failed|transport|resent|thread|request|choices|answerable|"
          "summary|provider_kind")


def parse_kv(line):
    line = line.strip()
    for pref in ("RESULT ", "TASK ", "RECOVER ", "SEQ ", "PEND "):
        if line.startswith(pref):
            line = line[len(pref):]
            break
    parts = re.split(r" (?=(?:" + FIELDS + r")=)", line)
    out = {}
    for part in parts:
        if "=" in part:
            k, v = part.split("=", 1)
            out[k] = v
    return out


def last_result(r):
    for ln in reversed(r.stdout.splitlines()):
        if ln.startswith("RESULT "):
            return parse_kv(ln)
    return {}


def read_token_file(path):
    return open(path, "r", encoding="utf-8").read().strip()


class Env:
    def __init__(self, name, rules="alpha:all,beta:important,gamma:important", channels=None):
        self.name = name
        self.dir = os.path.join(WORK, name)
        os.makedirs(WORK, exist_ok=True)
        r = run(["prep-dir", "--dir", self.dir])
        if r.returncode != 0:
            raise RuntimeError("prep-dir " + r.stdout + r.stderr)
        self.db = os.path.join(self.dir, "ponte.sqlite")
        self.rules = rules
        r = run(["create-db", "--db", self.db, "--rules", rules])
        if r.returncode != 0:
            raise RuntimeError("create-db " + r.stdout + r.stderr)
        self.token = os.path.join(WORK, "token-arb.txt")
        if not os.path.exists(self.token):
            with open(self.token, "w", encoding="utf-8") as f:
                f.write("tok-arb-prova-0001\n")
        self.srv = fake_t3.FakeT3(0)
        self.base = f"http://127.0.0.1:{self.srv.port}"
        self.seeded = []

    def add_req(self, rid, thread=None, artist="approval", **kw):
        thread = thread or ("th-" + rid)
        if artist == "approval":
            opts = kw.pop("options", None)
            item = {"type": "approval_request", "requestId": rid,
                    "prompt": kw.pop("prompt", "Aprovar comando")}
            if opts is not None:
                item["options"] = opts
            req = self.srv.add_request(rid, thread, title=kw.pop("title", "Projeto " + rid),
                                       provider_kind="command", item=item, **kw)
        else:
            item = {"type": "user_input_request", "requestId": rid,
                    "questions": kw.pop("questions")}
            req = self.srv.add_request(rid, thread, title=kw.pop("title", "Projeto " + rid),
                                       provider_kind="user_input", item=item, **kw)
        self.seeded.append((rid, thread))
        return req

    def add_seed_only(self, rid, thread=None):
        thread = thread or ("th-" + rid)
        self.seeded.append((rid, thread))

    def seed_now(self):
        f = os.path.join(self.dir, "seed.txt")
        with open(f, "w", encoding="utf-8", newline="\n") as fp:
            for rid, th in self.seeded:
                fp.write(f"{rid}\t{th}\n")
        r = run(["seed", "--db", self.db, "--file", f])
        if "SEED_OK" not in r.stdout:
            raise RuntimeError("seed " + r.stdout + r.stderr)

    def answer(self, sub, rid, channel, response, aid, ua=False, code=None, mode="approval", timeout=60):
        args = [sub, "--db", self.db, "--token-file", self.token, "--base", self.base,
                "--rules", self.rules, "--channel", channel, "--request-id", rid,
                "--answer-id", aid]
        if sub == "answer-question":
            args += ["--text", response]
        else:
            args += ["--response", response]
        if ua:
            args.append("--user-approved")
        if code:
            args += ["--code", code]
        r = run(args, timeout=timeout)
        return r, last_result(r)

    def recover(self, timeout=90):
        args = ["recover", "--db", self.db, "--token-file", self.token, "--base", self.base,
                "--rules", self.rules]
        r = run(args, timeout=timeout)
        return r, parse_kv(r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "")

    def stop(self):
        self.srv.stop()


def q(db, sql, params=()):
    con = sqlite3.connect(db, timeout=10)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def db_req(db, rid):
    rows = q(db, "SELECT estado, canal_vencedor, decisao, decisao_final, origem_final, command_id, fato_id FROM requests WHERE id=?", (rid,))
    if not rows:
        return None
    return dict(zip(("estado", "canal_vencedor", "decisao", "decisao_final", "origem_final", "command_id", "fato_id"), rows[0]))


def fact_id(rid):
    return "thread.input_resolved:" + rid


def outbox_rows(db, rid):
    return q(db, "SELECT canal, payload FROM outbox WHERE fato_id=? ORDER BY canal", (fact_id(rid),))


def fact_count(db, rid):
    return q(db, "SELECT count(*), tipo FROM facts WHERE id=?", (fact_id(rid),))[0]


def cmd_id_for(rid):
    return "cmd-" + hashlib.sha256(("cmd:" + rid).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# A. validacao pura / antes do claim
# ---------------------------------------------------------------------------
def secao_a():
    p("=== A. validacao de argumentos antes do claim ===")
    e = Env("a")
    e.add_req("va1")
    e.seed_now()
    cases = [
        ("approve sem flag", "answer-approval", "approve", False, "USER_APPROVAL_REQUIRED"),
        ("approve espaco com flag", "answer-approval", "approve ", True, "USAGE"),
        ("approve espaco sem flag", "answer-approval", "approve ", False, "INVALID_APPROVAL_RESPONSE"),
        ("request id ruim", "answer-approval", "-ruim", False, "INVALID_REQUEST_ID"),
    ]
    ok_all = True
    for label, sub, resp, ua, code in cases:
        rid_arg = "-ruim" if code == "INVALID_REQUEST_ID" else "va1"
        r, res = e.answer(sub, rid_arg, "alpha", resp, "ans-a-" + label.replace(" ", "-"), ua=ua)
        ok = res.get("outcome") == "failed" and res.get("code") == code
        ok_all = ok_all and ok
        check(f"A: {label} recusado com {code} e sem envio", ok, res)
    r, res = e.answer("answer-question", "va1", "alpha", "   ", "ans-q-vazia")
    check("A: texto de pergunta vazio recusado", res.get("code") == "INVALID_ANSWER", res)
    r, res = e.answer("answer-question", "va1", "alpha", "texto", "ans-q-flag", ua=True)
    check("A: --user-approved com texto livre recusado", res.get("code") == "USAGE", res)
    ok = (len(e.srv.dispatch_attempts) == 0 and db_req(e.db, "va1")["estado"] == "aberto"
          and q(e.db, "SELECT count(*) FROM answers WHERE pedido_id='va1'")[0][0] == 0)
    check("A: nenhuma recusa tocou banco/envio", ok, (e.srv.dispatch_attempts, db_req(e.db, "va1")))
    e.stop()


# ---------------------------------------------------------------------------
# B. preflight: pedido, status, capability, opcoes, pergunta
# ---------------------------------------------------------------------------
def secao_b():
    p("=== B. preflight no T3 ===")
    e = Env("b")
    e.add_seed_only("b_missing")
    e.add_req("b_notres", capability={"type": "not_resumable", "reason": "Provider session was closed before this runtime request was resolved."})
    e.add_req("b_notoffered", options=[{"decision": "acceptAlways", "label": "Sempre"}, {"decision": "decline", "label": "Negar"}])
    e.add_req("b_notoffered_ok", options=[{"decision": "acceptAlways", "label": "Sempre"}, {"decision": "decline", "label": "Negar"}])
    e.add_req("b_noitem")
    e.srv.requests["b_noitem"]["item"] = None
    e.add_req("b_cancelled", status="cancelled")
    e.add_req("b_expired", status="expired")
    e.add_req("b_res_same", status="resolved", decision="accept")
    e.add_req("b_res_opp", status="resolved", decision="decline")
    # perguntas
    qopts = [{"label": "Vermelho", "description": "quente", "value": "red"},
             {"label": "Azul", "description": "fria", "value": "blue"}]
    def q_item(qs):
        return qs
    e.add_req("q_value", artist="question", questions=[{"id": "q1", "question": "Qual cor?", "header": "Cor", "options": qopts, "allowCustomAnswer": False}])
    e.add_req("q_label", artist="question", questions=[{"id": "q1", "question": "Qual cor?", "header": "Cor", "options": qopts, "allowCustomAnswer": False}])
    e.add_req("q_refused", artist="question", questions=[{"id": "q1", "question": "Qual cor?", "header": "Cor", "options": qopts, "allowCustomAnswer": False}])
    e.add_req("q_custom", artist="question", questions=[{"id": "q1", "question": "Qual cor?", "header": "Cor", "options": qopts, "allowCustomAnswer": True}])
    e.add_req("q_default_custom", artist="question", questions=[{"id": "q1", "question": "Qual cor?", "header": "Cor", "options": qopts}])
    e.add_req("q_multi", artist="question", questions=[{"id": "q1", "question": "Cores?", "header": "Cores", "options": qopts, "multiSelect": True, "allowCustomAnswer": False}])
    e.add_req("q_multiq", artist="question", questions=[
        {"id": "q1", "question": "Um?", "header": "H1", "options": qopts, "allowCustomAnswer": True},
        {"id": "q2", "question": "Dois?", "header": "H2", "options": qopts, "allowCustomAnswer": True},
    ])
    e.add_req("q_res_same", artist="question", status="resolved",
              answers={"q1": "red"},
              questions=[{"id": "q1", "question": "Qual cor?", "header": "Cor", "options": qopts, "allowCustomAnswer": False}])
    e.add_req("q_res_ext", artist="question", status="resolved",
              answers={"q1": "blue"},
              questions=[{"id": "q1", "question": "Qual cor?", "header": "Cor", "options": qopts, "allowCustomAnswer": False}])
    e.add_req("q_literal", artist="question",
              questions=[{"id": "q1", "question": "Qual cor?", "header": "Cor", "options": qopts, "allowCustomAnswer": True}])
    e.add_req("b_text_appr")
    e.add_req("b_ref")
    # canal desconhecido/inativo e expirado local
    e.add_req("b_unknown")
    e.add_req("b_inactive")
    e.add_req("b_local_expired")
    e.seed_now()
    # expirado local e canal inativo (gatilhos de estado)
    q_conn = sqlite3.connect(e.db)
    q_conn.execute("UPDATE requests SET expira_em=1 WHERE id='b_local_expired'")
    q_conn.commit()
    q_conn.close()

    r, res = e.answer("answer-approval", "b_missing", "alpha", "approve", "a-bm", True)
    check("B: pedido ausente no T3 -> failed REQUEST_NOT_FOUND", res.get("outcome") == "failed" and res.get("code") == "REQUEST_NOT_FOUND" and not any(a[0] == "b_missing" for a in e.srv.dispatch_attempts), res)
    check("B: pedido ausente fechou local e avisou", db_req(e.db, "b_missing")["estado"] == "falhou" and fact_count(e.db, "b_missing")[0] == 1 and len(outbox_rows(e.db, "b_missing")) == 3, db_req(e.db, "b_missing"))

    r, res = e.answer("answer-approval", "b_notres", "alpha", "approve", "a-bn", True)
    check("B: not_resumable -> failed NOT_ANSWERABLE sem envio", res.get("outcome") == "failed" and res.get("code") == "NOT_ANSWERABLE" and not any(a[0] == "b_notres" for a in e.srv.dispatch_attempts), res)

    r, res = e.answer("answer-approval", "b_notoffered", "alpha", "approve", "a-bno", True)
    check("B: decisao nao ofertada -> DECISION_NOT_OFFERED sem envio", res.get("outcome") == "failed" and res.get("code") == "DECISION_NOT_OFFERED" and not any(a[0] == "b_notoffered" for a in e.srv.dispatch_attempts), res)
    r, res = e.answer("answer-approval", "b_notoffered_ok", "beta", "deny", "a-bnok", True)
    check("B: decline ofertado (mesmo sem accept) -> confirmed decline", res.get("outcome") == "confirmed" and res.get("decision") == "decline", res)

    r, res = e.answer("answer-approval", "b_noitem", "alpha", "approve", "a-bni", True)
    check("B: sem detalhes -> DETAILS_UNAVAILABLE sem envio", res.get("outcome") == "failed" and res.get("code") == "DETAILS_UNAVAILABLE" and not any(a[0] == "b_noitem" for a in e.srv.dispatch_attempts), res)

    r, res = e.answer("answer-approval", "b_cancelled", "alpha", "approve", "a-bc", True)
    check("B: cancelled no T3 -> outcome cancelled", res.get("outcome") == "cancelled" and db_req(e.db, "b_cancelled")["estado"] == "cancelado", (res, db_req(e.db, "b_cancelled")))
    r, res = e.answer("answer-approval", "b_expired", "alpha", "approve", "a-be", True)
    check("B: expired no T3 -> outcome expired", res.get("outcome") == "expired" and db_req(e.db, "b_expired")["estado"] == "expirado", (res, db_req(e.db, "b_expired")))

    before = len(e.srv.dispatch_attempts)
    r, res = e.answer("answer-approval", "b_res_same", "alpha", "approve", "a-brs", True)
    dbr = db_req(e.db, "b_res_same")
    check("B: resolved com a mesma decisao -> preflight Confirmed sem envio", res.get("outcome") == "confirmed" and res.get("winner_channel") == "alpha" and dbr["estado"] == "confirmado" and dbr["origem_final"] == "alpha" and len(e.srv.dispatch_attempts) == before, (res, dbr))

    r, res = e.answer("answer-approval", "b_res_opp", "alpha", "approve", "a-bro", True)
    dbr = db_req(e.db, "b_res_opp")
    check("B: resolved com decisao oposta -> AlreadyDecided external", res.get("outcome") == "already_decided" and res.get("winner_channel") == "external" and res.get("winner_decision") == "decline" and dbr["estado"] == "ja_decidido" and dbr["origem_final"] == "external" and dbr["decisao_final"] == "decline", (res, dbr))

    r, res = e.answer("answer-question", "q_value", "alpha", "Vermelho", "a-qv")
    appl = [a for a in e.srv.applied if a[0] == "q_value"]
    check("B: pergunta casa label e envia value", res.get("outcome") == "confirmed" and appl and appl[0][1] == {"q1": "red"}, (res, appl))
    r, res = e.answer("answer-question", "q_label", "alpha", "blue", "a-ql")
    appl = [a for a in e.srv.applied if a[0] == "q_label"]
    check("B: pergunta casa value direto", res.get("outcome") == "confirmed" and appl and appl[0][1] == {"q1": "blue"}, (res, appl))
    r, res = e.answer("answer-question", "q_refused", "alpha", "verde", "a-qr")
    check("B: texto custom com allowCustomAnswer=false -> ANSWER_NOT_A_CHOICE", res.get("outcome") == "failed" and res.get("code") == "ANSWER_NOT_A_CHOICE" and not any(a[0] == "q_refused" for a in e.srv.applied), res)
    r, res = e.answer("answer-question", "q_custom", "alpha", "verde", "a-qc")
    appl = [a for a in e.srv.applied if a[0] == "q_custom"]
    check("B: texto custom permitido -> confirmed", res.get("outcome") == "confirmed" and appl and appl[0][1] == {"q1": "verde"}, (res, appl))
    r, res = e.answer("answer-question", "q_default_custom", "alpha", "roxo", "a-qdc")
    appl = [a for a in e.srv.applied if a[0] == "q_default_custom"]
    check("B: allowCustomAnswer ausente permite texto", res.get("outcome") == "confirmed" and appl and appl[0][1] == {"q1": "roxo"}, (res, appl))
    r, res = e.answer("answer-question", "q_multi", "alpha", "red", "a-qm")
    appl = [a for a in e.srv.applied if a[0] == "q_multi"]
    check("B: multiSelect envia lista", res.get("outcome") == "confirmed" and appl and appl[0][1] == {"q1": ["red"]}, (res, appl))
    r, res = e.answer("answer-question", "q_multiq", "alpha", "red", "a-qmq")
    check("B: duas perguntas -> MULTI_QUESTION", res.get("outcome") == "failed" and res.get("code") == "MULTI_QUESTION" and not any(a[0] == "q_multiq" for a in e.srv.applied), res)
    r, res = e.answer("answer-question", "q_res_same", "alpha", "Vermelho", "a-qrs")
    dbr = db_req(e.db, "q_res_same")
    check("B: pergunta resolved com nossa resposta -> Confirmed", res.get("outcome") == "confirmed" and dbr["estado"] == "confirmado" and dbr["origem_final"] == "alpha", (res, dbr))
    r, res = e.answer("answer-question", "q_res_ext", "alpha", "Vermelho", "a-qre")
    dbr = db_req(e.db, "q_res_ext")
    check("B: pergunta resolved com outra resposta -> AlreadyDecided external", res.get("outcome") == "already_decided" and dbr["estado"] == "ja_decidido" and dbr["origem_final"] == "external", (res, dbr))

    r, res = e.answer("answer-request", "q_literal", "alpha", "approve", "a-qlit", True)
    appl = [a for a in e.srv.applied if a[0] == "q_literal"]
    check("B: literal approve com flag em pergunta vira texto", res.get("outcome") == "confirmed" and appl and appl[0][1] == {"q1": "approve"}, (res, appl))
    before = len(e.srv.dispatch_attempts)
    r, res = e.answer("answer-request", "b_text_appr", "alpha", "texto livre", "a-bta", False)
    check("B: texto livre em aprovacao -> INVALID_APPROVAL_RESPONSE sem claim", res.get("outcome") == "failed" and res.get("code") == "INVALID_APPROVAL_RESPONSE" and db_req(e.db, "b_text_appr")["estado"] == "aberto" and len(e.srv.dispatch_attempts) == before, (res, db_req(e.db, "b_text_appr")))
    # claim_by_ref (fase 6): ref obrigatoria e usada uma vez
    code_ref = "codigo-ref-b"
    h = hashlib.sha256(code_ref.encode("utf-8")).hexdigest()
    con = sqlite3.connect(e.db)
    con.execute("INSERT INTO refs(canal, hash, pedido_id, valida_ate, usado_em) VALUES('alpha', ?, 'b_ref', ?, NULL)", (h, int(time.time() * 1000) + 600000))
    con.commit()
    con.close()
    r, res = e.answer("answer-approval", "b_ref", "alpha", "approve", "a-bref", True, code=code_ref)
    used = q(e.db, "SELECT usado_em FROM refs WHERE canal='alpha' AND hash=?", (h,))[0][0]
    check("B: claim_by_ref com code valido responde e marca ref usada", res.get("outcome") == "confirmed" and used is not None, (res, used))

    before = len(e.srv.dispatch_attempts)
    r, res = e.answer("answer-approval", "b_unknown", "delta", "approve", "a-bu", True)
    check("B: canal desconhecido -> failed UNKNOWN_CHANNEL", res.get("outcome") == "failed" and res.get("code") == "UNKNOWN_CHANNEL" and len(e.srv.dispatch_attempts) == before, res)
    q_conn = sqlite3.connect(e.db)
    q_conn.execute("UPDATE channels SET ativo=0 WHERE canal='gamma'")
    q_conn.commit()
    q_conn.close()
    r, res = e.answer("answer-approval", "b_inactive", "gamma", "approve", "a-bi", True)
    check("B: canal inativo -> failed CHANNEL_INACTIVE", res.get("outcome") == "failed" and res.get("code") == "CHANNEL_INACTIVE" and len(e.srv.dispatch_attempts) == before, res)
    r, res = e.answer("answer-approval", "b_local_expired", "alpha", "approve", "a-ble", True)
    check("B: expirado local -> outcome expired sem envio e aviso registrado", res.get("outcome") == "expired" and len(e.srv.dispatch_attempts) == before and fact_count(e.db, "b_local_expired")[0] == 1 and len(outbox_rows(e.db, "b_local_expired")) >= 2, (res, fact_count(e.db, "b_local_expired"), len(outbox_rows(e.db, "b_local_expired"))))
    e.stop()


# ---------------------------------------------------------------------------
# C. classificacao de Failure, transporte, previously rejected
# ---------------------------------------------------------------------------
def secao_c():
    p("=== C. Failure, transporte e previously rejected ===")
    e = Env("c")
    for rid in ("c_resolved", "c_notfound", "c_cancelled", "c_expired", "c_other",
                "c_drop_before", "c_drop_after", "c_prev"):
        e.add_req(rid)
    e.add_req("c_qkill", artist="question", questions=[{
        "id": "q1", "question": "Qual cor?", "header": "Cor",
        "options": [{"label": "Vermelho", "description": "q", "value": "red"},
                    {"label": "Azul", "description": "f", "value": "blue"}],
        "allowCustomAnswer": False}])
    e.seed_now()
    actions = {
        "c_resolved": "resolve_opp",
        "c_notfound": "remove",
        "c_cancelled": "cancel",
        "c_expired": "expire",
        "c_other": "other_failure",
    }

    def pre_dispatch(req, cmd):
        return actions.get(req["id"])

    def dispatch_hook(req, cmd):
        if req["id"] == "c_drop_before":
            return "drop_before_apply"
        if req["id"] == "c_drop_after":
            return "drop_after_apply"
        return None

    e.srv.hooks["pre_dispatch"] = pre_dispatch
    e.srv.hooks["dispatch"] = dispatch_hook

    r, res = e.answer("answer-approval", "c_resolved", "alpha", "approve", "a-cr", True)
    dbr = db_req(e.db, "c_resolved")
    check("C: Failure resolved (oposta) -> AlreadyDecided external", res.get("outcome") == "already_decided" and res.get("winner_channel") == "external" and res.get("winner_decision") == "decline" and dbr["estado"] == "ja_decidido" and dbr["origem_final"] == "external", (res, dbr))
    r, res = e.answer("answer-approval", "c_notfound", "alpha", "approve", "a-cnf", True)
    check("C: Failure not found -> failed REQUEST_NOT_FOUND", res.get("outcome") == "failed" and res.get("code") == "REQUEST_NOT_FOUND" and db_req(e.db, "c_notfound")["estado"] == "falhou", res)
    r, res = e.answer("answer-approval", "c_cancelled", "alpha", "approve", "a-cc", True)
    check("C: Failure cancelled -> outcome cancelled", res.get("outcome") == "cancelled" and db_req(e.db, "c_cancelled")["estado"] == "cancelado", res)
    r, res = e.answer("answer-approval", "c_expired", "alpha", "approve", "a-ce", True)
    check("C: Failure expired -> outcome expired", res.get("outcome") == "expired" and db_req(e.db, "c_expired")["estado"] == "expirado", res)
    r, res = e.answer("answer-approval", "c_other", "alpha", "approve", "a-co", True)
    check("C: Failure outro -> failed SERVER_REJECTED", res.get("outcome") == "failed" and res.get("code") == "SERVER_REJECTED" and db_req(e.db, "c_other")["estado"] == "falhou", res)

    # previouslyRejected: commandId ja com recibo rejeitado
    cmd = cmd_id_for("c_prev")
    e.srv.receipts[cmd] = {"status": "rejected", "error": "Runtime request old was not found."}
    r, res = e.answer("answer-approval", "c_prev", "alpha", "approve", "a-cp", True)
    check("C: previouslyRejected -> failed SERVER_REJECTED sem reenviar", res.get("outcome") == "failed" and res.get("code") == "SERVER_REJECTED" and db_req(e.db, "c_prev")["estado"] == "falhou", res)

    # pergunta: queda durante o preflight antes de enviar; recover reconstroi a resposta do texto salvo
    consumed_qk = {"v": False}

    def proj_hook(req, snap):
        if req["id"] == "c_qkill" and req["status"] == "pending" and not consumed_qk["v"]:
            consumed_qk["v"] = True
            return "kill_before"
        return None

    e.srv.hooks["projection"] = proj_hook
    qproc = {"p": None}

    def kill_q():
        if qproc["p"] is not None and qproc["p"].poll() is None:
            qproc["p"].kill()

    e.srv.hooks["kill_now"] = kill_q
    qp = subprocess.Popen([BIN, "dispute", "--db", e.db, "--token-file", e.token, "--base", e.base,
                           "--rules", e.rules, "--request-id", "c_qkill", "--mode", "question",
                           "--spec", "alpha:Vermelho:qck:no"],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    qproc["p"] = qp
    try:
        qp.communicate(timeout=20)
    except subprocess.TimeoutExpired:
        qp.kill()
        qp.communicate(timeout=5)
    e.srv.hooks.pop("projection", None)
    e.srv.hooks.pop("kill_now", None)
    dbr = db_req(e.db, "c_qkill")
    rrec, recq = e.recover()
    dbr2 = db_req(e.db, "c_qkill")
    applq = [a for a in e.srv.applied if a[0] == "c_qkill"]
    check("C: pergunta morta antes do envio recupera pelo texto salvo no claim",
          dbr["estado"] == "reivindicado" and recq.get("confirmed") == "1" and recq.get("resent") == "1"
          and dbr2["estado"] == "confirmado" and applq and applq[0][1] == {"q1": "red"}, (dbr, recq, dbr2, applq))

    # transporte: queda depois do envio antes da resposta
    before_attempts = len(e.srv.dispatch_attempts)
    r, res = e.answer("answer-approval", "c_drop_before", "alpha", "approve", "a-cdb", True)
    dbr = db_req(e.db, "c_drop_before")
    check("C: conexao caiu antes de aplicar -> Transport deixa reivindicado", res.get("outcome") == "transport" and dbr["estado"] == "reivindicado" and fact_count(e.db, "c_drop_before")[0] == 0, (res, dbr))
    e.srv.hooks["dispatch"] = None
    r, rec = e.recover()
    dbr = db_req(e.db, "c_drop_before")
    check("C: recover apos Transport reenvia mesmo commandId e confirma", rec.get("total") == "1" and rec.get("confirmed") == "1" and rec.get("resent") == "1" and dbr["estado"] == "confirmado" and dbr["decisao_final"] == "accept" and e.srv.applied_counts.get("c_drop_before", 0) == 1, (rec, dbr))

    e.srv.hooks["dispatch"] = dispatch_hook
    r, res = e.answer("answer-approval", "c_drop_after", "alpha", "approve", "a-cda", True)
    dbr = db_req(e.db, "c_drop_after")
    check("C: queda depois de aplicar -> Transport, ainda reivindicado", res.get("outcome") == "transport" and dbr["estado"] == "reivindicado" and e.srv.applied_counts.get("c_drop_after") == 1, (res, dbr))
    e.srv.hooks["dispatch"] = None
    r, rec = e.recover()
    dbr = db_req(e.db, "c_drop_after")
    check("C: recover confirma pela projecao sem reenviar", rec.get("confirmed") == "1" and rec.get("resent") == "0" and dbr["estado"] == "confirmado" and dbr["decisao_final"] == "accept", (rec, dbr))

    # anomalias: nenhum commandId com payload diferente
    check("C: nenhum commandId reutilizado com decisao diferente", len(e.srv.anomalies) == 0, e.srv.anomalies)
    e.stop()


# ---------------------------------------------------------------------------
# D. falha do banco no claim (trigger) e banco ocupado
# ---------------------------------------------------------------------------
def secao_d():
    p("=== D. falha do banco no claim ===")
    e = Env("d")
    e.add_req("d_trig")
    e.add_req("d_busy")
    e.seed_now()
    con = sqlite3.connect(e.db, timeout=10)
    con.execute("CREATE TRIGGER falha_claim BEFORE UPDATE ON requests BEGIN SELECT RAISE(ABORT, 'falha injetada'); END")
    con.commit()
    con.close()
    r, res = e.answer("answer-approval", "d_trig", "alpha", "approve", "a-dt", True)
    dbr = db_req(e.db, "d_trig")
    check("D: erro do store no claim -> failed STORE_ERROR sem envio", res.get("outcome") == "failed" and res.get("code") == "STORE_ERROR" and len(e.srv.dispatch_attempts) == 0 and dbr["estado"] == "aberto", (res, dbr, e.srv.dispatch_attempts))
    check("D: erro no claim nao gravou answer/fato/outbox", q(e.db, "SELECT count(*) FROM answers")[0][0] == 0 and q(e.db, "SELECT count(*) FROM facts")[0][0] == 0 and q(e.db, "SELECT count(*) FROM outbox")[0][0] == 0)
    con = sqlite3.connect(e.db, timeout=10)
    con.execute("DROP TRIGGER falha_claim")
    con.commit()
    con.close()
    r, res = e.answer("answer-approval", "d_trig", "alpha", "approve", "a-dt2", True)
    check("D: apos remover a falha o pedido responde normal", res.get("outcome") == "confirmed", res)

    # banco ocupado por escritor externo: store tenta 5 s e desiste sem enviar
    holder = sqlite3.connect(e.db, timeout=10)
    holder.execute("BEGIN IMMEDIATE")
    holder.execute("UPDATE channels SET pausado = pausado WHERE canal='alpha'")
    t0 = time.time()
    r, res = e.answer("answer-approval", "d_busy", "alpha", "approve", "a-db", True, timeout=30)
    dt = time.time() - t0
    holder.rollback()
    holder.close()
    before_busy = len([a for a in e.srv.dispatch_attempts if a[0] == "d_busy"])
    busy_no_send = before_busy == 0 and len([a for a in e.srv.dispatch_attempts if a[0] == "d_busy"]) == 0
    busy_ok = (res.get("outcome") == "failed" and res.get("code") == "STORE_ERROR" and busy_no_send) or ("OPEN_ERR error=busy" in r.stdout and busy_no_send)
    check("D: banco ocupado -> sem envio (tentou ~5 s)", busy_ok and dt >= 4.0 and db_req(e.db, "d_busy")["estado"] == "aberto", (r.stdout[-120:], round(dt, 2), db_req(e.db, "d_busy")))
    e.stop()


# ---------------------------------------------------------------------------
# E. avisos request.resolved, repeticao e dedupe com events real
# ---------------------------------------------------------------------------
def secao_e():
    p("=== E. request.resolved, repeticao de answer_id e dedupe com events ===")
    e = Env("e", rules="alpha:all,beta:important,gamma:requests")
    e.add_req("e1", thread="thread-e1", title="Projeto E")
    e.add_req("e2", thread="thread-e2", title="Projeto E2")
    e.add_req("e3", thread="thread-e3", title="Projeto E3", status="resolved", decision="decline")
    e.seed_now()
    r, res = e.answer("answer-approval", "e1", "alpha", "approve", "a-e1", True)
    check("E: e1 confirmado por alpha", res.get("outcome") == "confirmed" and res.get("winner_channel") == "alpha", res)
    rows = outbox_rows(e.db, "e1")
    check("E: request.resolved gravado uma vez por canal (3 canais)", len(rows) == 3 and [r[0] for r in rows] == ["alpha", "beta", "gamma"], [r[0] for r in rows])
    fid = fact_id("e1")
    h = hashlib.sha256(fid.encode("utf-8")).hexdigest()
    ok_payload = True
    for _, payload in rows:
        j = json.loads(payload)
        ok_payload = ok_payload and j.get("v") == 2 and j.get("id") == h and j.get("type") == "request.resolved"
        ok_payload = ok_payload and "e1" not in payload and "thread-e1" not in payload
        ok_payload = ok_payload and j.get("thread", {}).get("title") == "Projeto E"
        ok_payload = ok_payload and isinstance(j.get("text"), str) and len(j["text"]) > 0
    check("E: payload canonico com hash e sem ids internos", ok_payload, rows[0][1] if rows else "")
    check("E: fato unico com identidade do events", fact_count(e.db, "e1")[0] == 1 and fact_count(e.db, "e1")[1] == "request.resolved", fact_count(e.db, "e1"))

    before_disp = len(e.srv.dispatch_attempts)
    r, res = e.answer("answer-approval", "e1", "alpha", "approve", "a-e1", True)
    check("E: repeticao do mesmo answer_id devolve mesmo desfecho sem envio", res.get("outcome") == "confirmed" and res.get("winner_channel") == "alpha" and len(e.srv.dispatch_attempts) == before_disp and len(outbox_rows(e.db, "e1")) == 3, (res, len(e.srv.dispatch_attempts)))
    r, res = e.answer("answer-approval", "e1", "beta", "deny", "a-e1-beta", True)
    check("E: perdedor recebe already_decided com vencedor", res.get("outcome") == "already_decided" and res.get("winner_channel") == "alpha" and res.get("winner_decision") == "accept" and len(e.srv.dispatch_attempts) == before_disp and len(outbox_rows(e.db, "e1")) == 3, res)

    # decided outside via events real: e2 fechado pelo evento antes de qualquer canal
    if fake_mcp is None:
        check("E: fake_mcp disponivel", False, "import falhou")
    else:
        # porta livre para o MCP falso
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        mport = s.getsockname()[1]
        s.close()
        hub = fake_mcp.Hub(heartbeat_ms=500)
        hub.threads = {
            "thread-e1": {"title": "Projeto E", "status": "idle", "latestRunId": None, "relationshipToParent": None, "updatedAt": fake_mcp.TS},
            "thread-e2": {"title": "Projeto E2", "status": "idle", "latestRunId": None, "relationshipToParent": None, "updatedAt": fake_mcp.TS},
        }
        hub.add_event("thread.input_resolved", fake_mcp.resolved_data("thread.input_resolved:e1", "thread-e1", "e1", "approval", "resolved"))
        hub.add_event("thread.input_resolved", fake_mcp.resolved_data("thread.input_resolved:e2", "thread-e2", "e2", "approval", "resolved"))
        hub.start(mport)
        try:
            r = run(["events-run", "--db", e.db, "--token-file", e.token,
                     "--base", f"http://127.0.0.1:{mport}",
                     "--rules", e.rules, "--duration-ms", "1800"], timeout=30)
        finally:
            hub.parar()
        sent = [x for x in hub.requests if x[0] == "event_sent"]
        check("E: events recebeu os eventos reais", len(sent) >= 2 and "EVENTS_STOPPED" in r.stdout, (r.stdout[-200:], hub.requests[-5:]))
        check("E: events nao duplicou fato/aviso de e1", fact_count(e.db, "e1")[0] == 1 and fact_count(e.db, "e1")[1] == "request.resolved" and len(outbox_rows(e.db, "e1")) == 3, (fact_count(e.db, "e1"), len(outbox_rows(e.db, "e1"))))
        dbr2 = db_req(e.db, "e2")
        check("E: e2 decidido fora pelo events -> ja_decidido/external e aviso unico por canal",
              dbr2["estado"] == "ja_decidido" and dbr2["origem_final"] == "external" and fact_count(e.db, "e2")[0] == 1 and len(outbox_rows(e.db, "e2")) == 3, (dbr2, fact_count(e.db, "e2"), len(outbox_rows(e.db, "e2"))))
        r, res = e.answer("answer-approval", "e2", "alpha", "approve", "a-e2-alpha", True)
        check("E: canal que responde depois do decidido fora recebe already_decided/external sem envio", res.get("outcome") == "already_decided" and res.get("winner_channel") == "external" and not any(a[0] == "e2" for a in e.srv.dispatch_attempts) and len(outbox_rows(e.db, "e2")) == 3, (res, e.srv.dispatch_attempts))
        r, res = e.answer("answer-approval", "e2", "beta", "deny", "a-e2-beta", True)
        check("E: segundo canal tambem recebe already_decided sem duplicar aviso", res.get("outcome") == "already_decided" and res.get("winner_channel") == "external" and len(outbox_rows(e.db, "e2")) == 3, res)

    # decisao externa vista no preflight do proprio arbitro (e3 resolvido decline no T3)
    before_disp = len(e.srv.dispatch_attempts)
    r, res = e.answer("answer-approval", "e3", "alpha", "approve", "a-e3-alpha", True)
    dbr3 = db_req(e.db, "e3")
    check("E: decisao externa no preflight -> already_decided/external com aviso unico", res.get("outcome") == "already_decided" and res.get("winner_channel") == "external" and dbr3["estado"] == "ja_decidido" and dbr3["origem_final"] == "external" and len(outbox_rows(e.db, "e3")) == 3 and len(e.srv.dispatch_attempts) == before_disp, (res, dbr3))
    r, res = e.answer("answer-approval", "e3", "beta", "deny", "a-e3-beta", True)
    check("E: outro canal em e3 recebe already_decided sem envio/duplicacao", res.get("outcome") == "already_decided" and len(outbox_rows(e.db, "e3")) == 3, res)
    e.stop()


# ---------------------------------------------------------------------------
# F. 1000 disputas com quedas (T3 falso local + runner em processo separado)
# ---------------------------------------------------------------------------
def secao_f():
    p("=== F. 1000 disputas com quedas ===")
    SEED = 20261228
    rng = random.Random(SEED)
    N = 1000
    e = Env("f", rules="alpha:all,beta:important,gamma:requests")
    specs_by_rid = {}
    exp_mode = {}
    crash_marker = ["kill_before_send", "kill_before_apply", "kill_after_apply", "kill_after_confirm"]
    crash_ids = []
    crash_counter = 0
    for i in range(N):
        rid = f"d{i:04d}"
        th = f"thd{i:04d}"
        e.add_req(rid, thread=th, title="Projeto D")
        chans = ["alpha", "beta"]
        if i % 5 == 0:
            chans.append("gamma")
        first = rng.choice(["approve", "deny"])
        second = "deny" if first == "approve" else "approve"
        decisions = [first, second]
        if len(chans) == 3:
            decisions.append(rng.choice(["approve", "deny"]))
        parts = []
        for ch, dec in zip(chans, decisions):
            aid = f"a{i:04d}-{ch}"
            parts.append(f"{ch}:{dec}:{aid}:yes")
        specs_by_rid[rid] = parts
        if i % 40 == 13:
            exp_mode[rid] = crash_marker[crash_counter % 4]
            crash_ids.append(rid)
            crash_counter += 1
    e.seed_now()
    winner_map = {}

    # quedas forcadas primeiro (banco ainda pequeno: exige processo separado por queda)
    killed_ok = 0
    recover_ok = 0
    rerun_ok = 0
    crash_stats = {m: 0 for m in crash_marker}
    left_claimed_total = 0
    confirm_before_recover = 0
    for rid in crash_ids:
        mode = exp_mode[rid]
        parts = specs_by_rid[rid]
        spec = ";;".join(parts)
        consumed = {"v": False}
        proc_holder = {"p": None}

        def kill_now():
            pr = proc_holder["p"]
            if pr is not None and pr.poll() is None:
                pr.kill()

        def hook_proj(req, snap):
            if req["id"] != rid or consumed["v"]:
                return None
            if mode == "kill_before_send" and req["status"] == "pending":
                consumed["v"] = True
                return "kill_before"
            if mode == "kill_after_confirm" and req["status"] == "resolved":
                consumed["v"] = True
                return "kill_after"
            return None

        def hook_disp(req, cmd):
            if req["id"] != rid or consumed["v"]:
                return None
            if mode == "kill_before_apply":
                consumed["v"] = True
                return "kill_before_apply"
            if mode == "kill_after_apply":
                consumed["v"] = True
                return "kill_after_apply"
            return None

        e.srv.hooks["projection"] = hook_proj
        e.srv.hooks["dispatch"] = hook_disp
        e.srv.hooks["kill_now"] = kill_now
        pr = subprocess.Popen([BIN, "dispute", "--db", e.db, "--token-file", e.token,
                               "--base", e.base, "--rules", e.rules, "--request-id", rid,
                               "--mode", "approval", "--spec", spec],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        proc_holder["p"] = pr
        try:
            out, err = pr.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            pr.kill()
            out, err = pr.communicate(timeout=5)
        e.srv.hooks.pop("projection", None)
        e.srv.hooks.pop("dispatch", None)
        e.srv.hooks.pop("kill_now", None)
        was_killed = pr.returncode != 0 and "DISPUTE_DONE" not in out
        before_db = db_req(e.db, rid)
        before_applied = e.srv.applied_counts.get(rid, 0)
        expected_before = 1 if mode in ("kill_after_apply", "kill_after_confirm") else 0
        if was_killed and before_applied == expected_before and before_db["estado"] in ("reivindicado", "confirmado"):
            killed_ok += 1
        if before_db["estado"] == "confirmado":
            confirm_before_recover += 1
        else:
            left_claimed_total += 1
        rr = run(["recover", "--db", e.db, "--token-file", e.token, "--base", e.base, "--rules", e.rules], timeout=60)
        rec = parse_kv(rr.stdout.strip().splitlines()[-1] if rr.stdout.strip() else "")
        after_db = db_req(e.db, rid)
        after_applied = e.srv.applied_counts.get(rid, 0)
        if mode in ("kill_before_send", "kill_before_apply"):
            rec_ok = after_db["estado"] == "confirmado" and after_applied == 1 and int(rec.get("confirmed", "0")) >= 1 and int(rec.get("resent", "0")) >= 1
        else:
            rec_ok = after_db["estado"] == "confirmado" and after_applied == 1
            if before_db["estado"] == "reivindicado":
                rec_ok = rec_ok and int(rec.get("confirmed", "0")) >= 1 and int(rec.get("resent", "0")) == 0
        attempts = [x for x in e.srv.dispatch_attempts if x[0] == rid]
        if mode == "kill_before_apply":
            rec_ok = rec_ok and len(attempts) >= 2 and attempts[0][1] == attempts[1][1] and attempts[0][2].get("decision") == attempts[1][2].get("decision")
        if rec_ok and after_db["canal_vencedor"] in [pp.split(":")[0] for pp in parts] and after_db["decisao_final"] in ("accept", "decline") and after_db["origem_final"] == after_db["canal_vencedor"]:
            recover_ok += 1
        r2 = run(["dispute", "--db", e.db, "--token-file", e.token, "--base", e.base, "--rules", e.rules,
                  "--request-id", rid, "--mode", "approval", "--spec", spec], timeout=30)
        tl = [parse_kv(ln) for ln in r2.stdout.splitlines() if ln.startswith("TASK ")]
        conf2 = [t for t in tl if t.get("outcome") == "confirmed"]
        alr2 = [t for t in tl if t.get("outcome") == "already_decided"]
        attempts_after = len([x for x in e.srv.dispatch_attempts if x[0] == rid])
        if (len(tl) == len(parts) and len(conf2) == 1 and len(alr2) == len(parts) - 1
                and conf2[0].get("channel") == after_db["canal_vencedor"]
                and e.srv.applied_counts.get(rid) == 1 and len(outbox_rows(e.db, rid)) == 3
                and attempts_after == len(attempts)):
            rerun_ok += 1
            winner_map[rid] = (after_db["canal_vencedor"], after_db["decisao_final"])
        crash_stats[mode] += 1
    check("F: quedas forcadas aconteceram nos 4 pontos", killed_ok == len(crash_ids) and len(crash_ids) == 25, f"{killed_ok}/{len(crash_ids)}")
    check("F: recuperacao fechou 100% dos reivindicados com mesmo commandId", recover_ok == len(crash_ids), f"{recover_ok}/{len(crash_ids)}")
    check("F: rerun das respostas deu 1 confirmed + perdedores already_decided sem novo envio", rerun_ok == len(crash_ids), f"{rerun_ok}/{len(crash_ids)}")

    # disputas normais em lote
    normal_file = os.path.join(e.dir, "batch.txt")
    crash_set = set(crash_ids)
    with open(normal_file, "w", encoding="utf-8", newline="\n") as fp:
        for rid, parts in specs_by_rid.items():
            if rid in crash_set:
                continue
            fp.write(rid + "\t" + ";;".join(parts) + "\n")
    t0 = time.time()
    r = run(["dispute-batch", "--db", e.db, "--token-file", e.token, "--base", e.base,
             "--rules", e.rules, "--file", normal_file], timeout=180)
    t_batch = time.time() - t0
    tasks = {}
    for ln in r.stdout.splitlines():
        if ln.startswith("TASK "):
            d = parse_kv(ln)
            tasks.setdefault(d.get("rid"), []).append(d)
    check("F: lote normal rodou todas as disputas", r.returncode == 0 and "BATCH_DONE" in r.stdout and len(tasks) == N - len(crash_ids), (r.returncode, len(tasks), r.stderr[:200]))
    bad_norm = 0
    detail_bad = []
    con = sqlite3.connect(e.db, timeout=10)
    req_rows = {x[0]: x[1:] for x in con.execute("SELECT id, estado, canal_vencedor, decisao_final, origem_final FROM requests")}
    fact_set = {x[0] for x in con.execute("SELECT id FROM facts WHERE id LIKE 'thread.input_resolved:d%'")}
    outbox_count = {x[0]: x[1] for x in con.execute("SELECT fato_id, count(*) FROM outbox GROUP BY fato_id")}
    con.close()
    for rid, tlist in tasks.items():
        parts = specs_by_rid[rid]
        conf = [t for t in tlist if t.get("outcome") == "confirmed"]
        alr = [t for t in tlist if t.get("outcome") == "already_decided"]
        dbr_rows = req_rows.get(rid)
        ok = (len(tlist) == len(parts) and len(conf) == 1 and len(alr) == len(parts) - 1
              and dbr_rows is not None and dbr_rows[0] == "confirmado"
              and dbr_rows[1] == conf[0].get("channel")
              and dbr_rows[2] == conf[0].get("decision")
              and dbr_rows[3] == dbr_rows[1]
              and e.srv.applied_counts.get(rid) == 1
              and fact_id(rid) in fact_set and outbox_count.get(fact_id(rid)) == 3)
        for t in alr:
            ok = ok and t.get("winner_channel") == conf[0].get("channel") and t.get("winner_decision") == conf[0].get("decision")
        if not ok:
            bad_norm += 1
            if len(detail_bad) < 3:
                detail_bad.append((rid, tlist, dbr_rows))
        else:
            winner_map[rid] = (conf[0].get("channel"), conf[0].get("decision"))
    check("F: nas disputas normais 1 confirmado e perdedores already_decided coerentes", bad_norm == 0, detail_bad)
    attempts_by_rid = {}
    for rid, cmd_id, cmd in e.srv.dispatch_attempts:
        attempts_by_rid[rid] = attempts_by_rid.get(rid, 0) + 1
    bad_attempts = [rid for rid in tasks if attempts_by_rid.get(rid) != 1]
    check("F: exatamente 1 dispatch por pedido normal", len(bad_attempts) == 0, bad_attempts[:5])

    # recuperacao final sem pendencia
    r, rec = e.recover()
    check("F: recuperacao final nao tem reivindicado", rec.get("total") == "0" and q(e.db, "SELECT count(*) FROM requests WHERE estado='reivindicado'")[0][0] == 0, (rec, q(e.db, "SELECT estado, count(*) FROM requests GROUP BY estado")))

    # repeticao de answer_id apos encerrado (amostra) em um unico processo
    sample = list(range(0, N, 20))
    rep_file = os.path.join(e.dir, "repeats.txt")
    rep_meta = []
    with open(rep_file, "w", encoding="utf-8", newline="\n") as fp:
        for i in sample:
            rid = f"d{i:04d}"
            parts = specs_by_rid[rid]
            wch, wdec = winner_map[rid]
            win_aid = None
            lose_part = None
            for part in parts:
                ch, resp, aid, _ua = part.split(":")
                if ch == wch:
                    win_aid = (ch, resp, aid)
                else:
                    lose_part = (ch, resp, aid)
            rep_meta.append((rid, wch, wdec, win_aid, lose_part))
            fp.write(f"{rid}\t{win_aid[0]}\t{win_aid[1]}\t{win_aid[2]}\tyes\n")
            fp.write(f"{rid}\t{lose_part[0]}\t{lose_part[1]}\t{lose_part[2]}\tyes\n")
    rr = run(["answer-batch", "--db", e.db, "--token-file", e.token, "--base", e.base,
              "--rules", e.rules, "--file", rep_file], timeout=60)
    seql = [parse_kv(ln) for ln in rr.stdout.splitlines() if ln.startswith("SEQ ")]
    rep_ok = 0
    attempts_now = {}
    for rid0, _, _cmd in e.srv.dispatch_attempts:
        attempts_now[rid0] = attempts_now.get(rid0, 0) + 1
    for j, (rid, wch, wdec, win_aid, lose_part) in enumerate(rep_meta):
        if 2 * j + 1 >= len(seql):
            break
        sw = seql[2 * j]
        sl = seql[2 * j + 1]
        if (sw.get("rid") == rid and sw.get("channel") == win_aid[0] and sw.get("outcome") == "confirmed" and sw.get("winner_channel") == wch
                and sl.get("rid") == rid and sl.get("channel") == lose_part[0] and sl.get("outcome") == "already_decided" and sl.get("winner_channel") == wch
                and sl.get("winner_decision") == wdec and attempts_now.get(rid) == 1 and e.srv.applied_counts.get(rid) == 1):
            rep_ok += 1
    check("F: repeticao de answer_id devolve mesmo desfecho sem novo envio", rep_ok == len(rep_meta) and len(seql) == 2 * len(rep_meta), f"{rep_ok}/{len(rep_meta)}")

    # verificacao global no banco e no T3 falso
    all_rows = q(e.db, "SELECT id, estado, canal_vencedor, decisao_final, origem_final FROM requests")
    bad_final = []
    for rid, estado, cv, df, of in all_rows:
        if estado != "confirmado" or cv is None or df not in ("accept", "decline") or of != cv:
            bad_final.append((rid, estado, cv, df, of))
        w = winner_map.get(rid)
        if w and (w[0] != cv or w[1] != df):
            bad_final.append(("winner_mismatch", rid, w, cv, df))
    check("F: todos os 1000 pedidos confirmados e coerentes com o T3 falso", len(all_rows) == N and len(bad_final) == 0, bad_final[:5])
    applied_ok = all(e.srv.applied_counts.get(f"d{i:04d}", 0) == 1 for i in range(N))
    check("F: 0 decisoes aplicadas 2x e 0 pedidos com duas decisoes", applied_ok and len(e.srv.applied) == N and len(e.srv.anomalies) == 0,
          f"applied={len(e.srv.applied)} counts>1={[k for k,v in e.srv.applied_counts.items() if v!=1][:5]} anomalies={e.srv.anomalies[:3]}")
    facts_ok = q(e.db, "SELECT count(*) FROM facts WHERE id LIKE 'thread.input_resolved:d%'")[0][0] == N
    outbox_ok = q(e.db, "SELECT count(*) FROM outbox")[0][0] == 3 * N
    check("F: um request.resolved por pedido e um aviso por canal (3x1000)", facts_ok and outbox_ok, (q(e.db, "SELECT count(*) FROM facts")[0][0], q(e.db, "SELECT count(*) FROM outbox")[0][0]))
    p(f"F_NUM seed={SEED} disputas={N} normais={len(tasks)} quedas={len(crash_ids)} crashed={killed_ok} recuperados={recover_ok} rerun={rerun_ok} repeticao={rep_ok}/{len(rep_meta)} applied={len(e.srv.applied)} lote_s={round(t_batch,2)} stats={crash_stats} left_claimed={left_claimed_total} confirmed_before_recover={confirm_before_recover}")
    e.stop()


# ---------------------------------------------------------------------------
# G. T3 isolado real
# ---------------------------------------------------------------------------
def start_t3(base, port):
    t3iso = os.environ.get("T3ISO", "")
    if not t3iso:
        raise RuntimeError("T3ISO ausente")
    log = open(os.path.join(WORK, "serve-realb.log"), "a", encoding="utf-8")
    p_ = subprocess.Popen([sys.executable, t3iso, base, "serve", "--host", "127.0.0.1", "--port", str(port), "--no-browser"],
                          stdout=log, stderr=subprocess.STDOUT)
    p_._log = log
    T3_PROCS.append(p_)
    try:
        open(os.path.join(WORK, "t3-real.pid"), "w").write(str(p_.pid))
    except OSError:
        pass
    return p_


def stop_t3(proc):
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc._log.close()
    except Exception:
        pass


def wait_port(port, up=True, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        try:
            s = socket.create_connection(("127.0.0.1", port), timeout=0.3)
            s.close()
            if up:
                return True
        except OSError:
            if not up:
                return True
        time.sleep(0.1)
    return False


def free_t3_port():
    for port in range(49234, 49390):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", port))
            s.close()
            return port
        except OSError:
            s.close()
    raise RuntimeError("sem porta T3 livre")


def secao_g():
    p("=== G. T3 isolado real ===")
    t3iso = os.environ.get("T3ISO", "")
    if not t3iso or not os.path.exists(t3iso):
        check("G: T3ISO disponivel", False, "T3ISO ausente")
        return
    app = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "t3code")
    if not os.path.isdir(app):
        check("G: aplicativo T3 disponivel", False, "app ausente")
        return
    gdir = os.path.join(WORK, "g")
    base = os.path.join(gdir, "t3")
    proj = os.path.join(gdir, "proj")
    os.makedirs(os.path.join(base, "base", "userdata"), exist_ok=True)
    os.makedirs(proj, exist_ok=True)
    # wrapper cli_runner -> python mock_agent.py
    bake = os.path.join(gdir, "mock")
    os.makedirs(bake, exist_ok=True)
    runner = os.path.join(os.path.dirname(AQUI), "cli_runner.exe")
    if not os.path.exists(runner):
        raise RuntimeError("cli_runner.exe ausente")
    shutil.copyfile(runner, os.path.join(bake, "wrapper.exe"))
    agent_py = os.path.join(os.path.dirname(AQUI), "mock_agent.py")
    with open(os.path.join(bake, "wrapper.cfg"), "w", encoding="utf-8", newline="\n") as f:
        f.write("prog=" + sys.executable.replace("\\", "/") + "\n")
        f.write("arg=" + agent_py.replace("\\", "/") + "\n")
    alog = os.path.join(gdir, "agente.log")
    settings = {
        "defaultRuntimeMode": "approval-required",
        "providerInstances": {
            "fakeacp": {
                "driver": "acpRegistry", "displayName": "Fake ACP", "enabled": True,
                "environment": [{"name": "APROV_LOG", "value": alog}],
                "config": {"source": "local", "commandPath": os.path.join(bake, "wrapper.exe"),
                           "commandArgs": [], "enabled": True},
            }
        },
    }
    with open(os.path.join(base, "base", "userdata", "settings.json"), "w", encoding="utf-8") as f:
        json.dump(settings, f)
    port = free_t3_port()
    t3proc = [start_t3(base, port)]

    def t3cli(*args, timeout=60):
        return subprocess.run([sys.executable, t3iso, base] + list(args), capture_output=True, text=True, timeout=timeout)

    # espera servidor e registra projeto
    if not wait_port(port, True, 30):
        check("G: T3 isolado subiu", False, "porta nao abriu")
        stop_t3(t3proc[0])
        return
    time.sleep(1.5)
    r = t3cli("project", "add", proj)
    okproj = r.returncode == 0
    time.sleep(0.3)
    tok = ""
    for _ in range(10):
        r = t3cli("auth", "session", "issue", "--scope", "orchestration:read", "--scope", "orchestration:operate",
                  "--ttl", "1d", "--label", "arb-teste", "--subject", "arb-teste", "--token-only")
        lines = [x for x in r.stdout.strip().splitlines() if x.strip()]
        if r.returncode == 0 and lines:
            tok = lines[-1].strip()
            break
        time.sleep(0.3)
    if not okproj or not tok:
        check("G: T3 isolado pronto (projeto + token)", False, (r.returncode, r.stderr[:200]))
        stop_t3(t3proc[0])
        return
    tokfile = os.path.join(gdir, "token")
    with open(tokfile, "w", encoding="utf-8") as f:
        f.write(tok + "\n")
    e = Env("g_db", rules="alpha:all,beta:important")
    e.base = f"http://127.0.0.1:{port}"
    e.token = tokfile
    e.srv.stop()  # nao usamos o T3 falso nesta secao

    log_lock = threading.Lock()

    def agent_lines():
        if not os.path.exists(alog):
            return []
        out = []
        with open(alog, "r", encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    out.append(json.loads(ln))
                except Exception:
                    pass
        return out

    def start_thread(prompt, timeout=35):
        deadline = time.time() + timeout
        last = ""
        while time.time() < deadline:
            rr = t3cli("thread", "start", proj, prompt, "--provider", "fakeacp", "--model", "fake-model", "--json", timeout=30)
            try:
                data = json.loads(rr.stdout)
                if data.get("threadId"):
                    return data["threadId"]
            except Exception:
                last = (rr.returncode, rr.stdout[:120], rr.stderr[:120])
            time.sleep(0.25)
        raise RuntimeError("thread start falhou: " + str(last))

    def pending_ids():
        rr = run(["pending-ids", "--base", e.base, "--token-file", tokfile], timeout=30)
        out = []
        for ln in rr.stdout.splitlines():
            if ln.startswith("PEND "):
                out.append(parse_kv(ln))
        return out

    def wait_pending_for(threads, timeout=35):
        want = set(threads)
        deadline = time.time() + timeout
        got = {}
        while time.time() < deadline:
            cur = pending_ids()
            got = {x.get("thread"): x for x in cur if x.get("thread") in want}
            if len(got) == len(want):
                return got
            time.sleep(0.15)
        return got

    def seed_reqs(pairs):
        f = os.path.join(e.dir, "seed-real.txt")
        with open(f, "w", encoding="utf-8", newline="\n") as fp:
            for rid, th in pairs:
                fp.write(f"{rid}\t{th}\n")
        rr = run(["seed", "--db", e.db, "--file", f], timeout=30)
        if "SEED_OK" not in rr.stdout:
            raise RuntimeError("seed real: " + rr.stdout + rr.stderr)

    def tool_id_of(rid):
        m = re.search(r"cmd-[0-9a-f]+", rid)
        return m.group(0) if m else None

    def agent_for_tool(tid):
        return [x for x in agent_lines() if x.get("tool_call_id") == tid and x.get("event") in ("permission_response", "tool_executed")]

    # ---- G1: 30 disputas concorrentes reais ----
    p("G1: 30 disputas reais com 2 canais opostos")
    threads30 = []
    lock = threading.Lock()

    def mk(i):
        try:
            t = start_thread(f"APROVAR {i}")
            with lock:
                threads30.append(t)
        except Exception as exc:
            with lock:
                threads30.append(("ERR", str(exc)))

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(mk, range(30)))
    good_threads = [t for t in threads30 if isinstance(t, str)]
    pmap = wait_pending_for(good_threads)
    check("G1: 30 threads criadas com pedido pendente", len(good_threads) == 30 and len(pmap) == 30, f"{len(good_threads)} threads, {len(pmap)} pendentes")
    pairs = []
    req_of = {}
    for t in good_threads:
        info = pmap.get(t)
        if info:
            rid = info.get("request")
            req_of[t] = rid
            pairs.append((rid, t))
    seed_reqs(pairs)
    disp_ok = 0
    win_of = {}
    for idx, (rid, th) in enumerate(pairs):
        spec = f"alpha:approve:ga-{idx}:yes;;beta:deny:gb-{idx}:yes"
        rr = run(["dispute", "--db", e.db, "--token-file", tokfile, "--base", e.base,
                  "--rules", e.rules, "--request-id", rid, "--mode", "approval", "--spec", spec], timeout=40)
        tl = [parse_kv(ln) for ln in rr.stdout.splitlines() if ln.startswith("TASK ")]
        conf = [t for t in tl if t.get("outcome") == "confirmed"]
        alr = [t for t in tl if t.get("outcome") == "already_decided"]
        dbr = db_req(e.db, rid)
        if len(tl) == 2 and len(conf) == 1 and len(alr) == 1 and dbr["estado"] == "confirmado" and dbr["canal_vencedor"] == conf[0].get("channel") and dbr["decisao_final"] == conf[0].get("decision") and alr[0].get("winner_channel") == conf[0].get("channel"):
            disp_ok += 1
            win_of[rid] = (conf[0].get("channel"), conf[0].get("decision"))
    check("G1: 30/30 com um so vencedor confirmado e perdedor already_decided", disp_ok == 30, f"{disp_ok}/30")
    # agente: 1 decisao por pedido, coerente
    al = agent_lines()
    perm_by_tool = {}
    exec_by_tool = {}
    for x in al:
        tid = x.get("tool_call_id")
        if not tid:
            continue
        if x.get("event") == "permission_response":
            perm_by_tool.setdefault(tid, []).append(x)
        elif x.get("event") == "tool_executed":
            exec_by_tool[tid] = exec_by_tool.get(tid, 0) + 1
    agent_ok = 0
    for rid, (wch, wdec) in win_of.items():
        tid = tool_id_of(rid)
        ps = perm_by_tool.get(tid, [])
        if len(ps) == 1 and ps[0].get("decision") == wdec and exec_by_tool.get(tid, 0) == (1 if wdec == "accept" else 0):
            agent_ok += 1
    check("G1: 30/30 com 1 decisao no agente coerente com o vencedor (0 execucao dupla)", agent_ok == 30, f"{agent_ok}/30 perm_total={sum(len(v) for v in perm_by_tool.values())}")
    # projecao real coerente
    import t3raw
    cli = t3raw.T3Client(port, tok)
    proj_ok = 0
    for rid, (wch, wdec) in win_of.items():
        th = None
        for t, rr_ in req_of.items():
            if rr_ == rid:
                th = t
                break
        okp, val = cli.projection(th)
        if okp:
            reqs = val.get("runtimeRequests") or []
            r0 = reqs[0] if reqs else {}
            if r0.get("status") == "resolved" and r0.get("decision") == wdec:
                proj_ok += 1
    cli.close()
    check("G1: projecao do T3 real resolved/decisao bate 30/30", proj_ok == 30, f"{proj_ok}/30")

    # ---- G2: 10 kill -9 depois do envio antes da confirmacao ----
    p("G2: 10 mortes depois do envio antes da confirmacao")
    th10 = [start_thread(f"KILLAFTER {i}") for i in range(10)]
    pm10 = wait_pending_for(th10)
    check("G2: 10 pedidos pendentes", len(pm10) == 10, len(pm10))
    pairs10 = [(pm10[t]["request"], t) for t in th10 if t in pm10]
    seed_reqs(pairs10)
    k_after = 0
    agent_once = 0
    same_cmd = 0
    for idx, (rid, th) in enumerate(pairs10):
        sentfile = os.path.join(gdir, f"sent-{idx}.txt")
        rr = run(["send-and-die", "--db", e.db, "--base", e.base, "--token-file", tokfile,
                  "--channel", "alpha", "--thread-id", th, "--request-id", rid, "--response", "approve",
                  "--answer-id", f"ka-{idx}", "--sent-file", sentfile], timeout=30)
        before = db_req(e.db, rid)
        killed_ok = rr.returncode != 0 and os.path.exists(sentfile)
        cmd_before = before["command_id"] if before else None
        rec_r, rec = e.recover(timeout=40)
        after = db_req(e.db, rid)
        if killed_ok and before and before["estado"] == "reivindicado" and rec.get("confirmed") == "1" and after["estado"] == "confirmado" and after["decisao_final"] == "accept" and after["origem_final"] == "alpha":
            k_after += 1
        if cmd_before and after and after["command_id"] == cmd_before and cmd_before == cmd_id_for(rid):
            same_cmd += 1
        tid = tool_id_of(rid)
        ps = perm_by_tool.get(tid, [])
        # incluir linhas novas do log (o dicionario foi montado antes)
        al2 = [x for x in agent_lines() if x.get("tool_call_id") == tid and x.get("event") == "permission_response"]
        ex2 = [x for x in agent_lines() if x.get("tool_call_id") == tid and x.get("event") == "tool_executed"]
        if len(al2) == 1 and al2[0].get("decision") == "accept" and len(ex2) == 1:
            agent_once += 1
    check("G2: 10/10 recuperados Confirmed apos kill depois do envio", k_after == 10, f"{k_after}/10")
    check("G2: mesmo commandId do claim preservado na recuperacao", same_cmd == 10, f"{same_cmd}/10")
    check("G2: agente recebeu 1 decisao e 1 execucao por pedido", agent_once == 10, f"{agent_once}/10")

    # ---- G2b: 5 kill depois do claim antes do envio -> recover reenvia mesmo commandId ----
    p("G2b: 5 mortes depois do claim antes do envio")
    th5 = [start_thread(f"KILLBEFORE {i}") for i in range(5)]
    pm5 = wait_pending_for(th5)
    pairs5 = [(pm5[t]["request"], t) for t in th5 if t in pm5]
    seed_reqs(pairs5)
    k_before = 0
    kb_agent = 0
    for idx, (rid, th) in enumerate(pairs5):
        rr = run(["claim-and-die", "--db", e.db, "--channel", "alpha", "--request-id", rid,
                  "--response", "approve", "--answer-id", f"kb-{idx}"], timeout=20)
        before = db_req(e.db, rid)
        cmd_before = before["command_id"] if before else None
        killed = rr.returncode != 0 and before and before["estado"] == "reivindicado"
        rec_r, rec = e.recover(timeout=40)
        after = db_req(e.db, rid)
        if killed and rec.get("confirmed") == "1" and rec.get("resent") == "1" and after["estado"] == "confirmado" and after["command_id"] == cmd_before and after["decisao_final"] == "accept":
            k_before += 1
        tid = tool_id_of(rid)
        al2 = [x for x in agent_lines() if x.get("tool_call_id") == tid and x.get("event") == "permission_response"]
        ex2 = [x for x in agent_lines() if x.get("tool_call_id") == tid and x.get("event") == "tool_executed"]
        if len(al2) == 1 and al2[0].get("decision") == "accept" and len(ex2) == 1:
            kb_agent += 1
    check("G2b: 5/5 recuperados reenviando o mesmo commandId", k_before == 5, f"{k_before}/5")
    check("G2b: agente 1 decisao/1 execucao", kb_agent == 5, f"{kb_agent}/5")

    # ---- G3: decisoes iguais repetidas -> 1 aplicacao ----
    p("G3: decisoes iguais repetidas")
    th_rep = [start_thread(f"REPEAT {i}") for i in range(5)]
    pmr = wait_pending_for(th_rep)
    pairsr = [(pmr[t]["request"], t) for t in th_rep if t in pmr]
    seed_reqs(pairsr)
    rep_ok = 0
    for idx, (rid, th) in enumerate(pairsr):
        r1, res1 = e.answer("answer-approval", rid, "alpha", "approve", f"rp-{idx}", True, timeout=40)
        r2, res2 = e.answer("answer-approval", rid, "alpha", "approve", f"rp-{idx}", True, timeout=40)
        tid = tool_id_of(rid)
        al2 = [x for x in agent_lines() if x.get("tool_call_id") == tid and x.get("event") == "permission_response"]
        ex2 = [x for x in agent_lines() if x.get("tool_call_id") == tid and x.get("event") == "tool_executed"]
        if res1.get("outcome") == "confirmed" and res2.get("outcome") == "confirmed" and len(al2) == 1 and len(ex2) == 1:
            rep_ok += 1
    check("G3: repeticao do mesmo answer_id/decision applica 1x no agente", rep_ok == 5, f"{rep_ok}/5")
    th_same = [start_thread(f"SAME {i}") for i in range(5)]
    pms = wait_pending_for(th_same)
    pairss = [(pms[t]["request"], t) for t in th_same if t in pms]
    seed_reqs(pairss)
    same_ok = 0
    for idx, (rid, th) in enumerate(pairss):
        spec = f"alpha:approve:sa-{idx}:yes;;beta:approve:sb-{idx}:yes"
        rr = run(["dispute", "--db", e.db, "--token-file", tokfile, "--base", e.base,
                  "--rules", e.rules, "--request-id", rid, "--mode", "approval", "--spec", spec], timeout=40)
        tl = [parse_kv(ln) for ln in rr.stdout.splitlines() if ln.startswith("TASK ")]
        conf = [t for t in tl if t.get("outcome") == "confirmed"]
        alr = [t for t in tl if t.get("outcome") == "already_decided"]
        tid = tool_id_of(rid)
        al2 = [x for x in agent_lines() if x.get("tool_call_id") == tid and x.get("event") == "permission_response"]
        ex2 = [x for x in agent_lines() if x.get("tool_call_id") == tid and x.get("event") == "tool_executed"]
        if len(tl) == 2 and len(conf) == 1 and len(alr) == 1 and len(al2) == 1 and len(ex2) == 1:
            same_ok += 1
    check("G3: dois canais com mesma decisao -> 1 aplicacao no agente", same_ok == 5, f"{same_ok}/5")

    # ---- G4: decidido no app do T3 via outro cliente WS ----
    p("G4: decidido fora (outro cliente WS) -> external")
    th_ext = [start_thread(f"EXTERNAL {i}") for i in range(3)]
    pme = wait_pending_for(th_ext)
    pairse = [(pme[t]["request"], t) for t in th_ext if t in pme]
    seed_reqs(pairse)
    ext_ok = 0
    cli = t3raw.T3Client(port, tok)
    for idx, (rid, th) in enumerate(pairse):
        oke, val = cli.dispatch({"type": "runtime-request.respond", "commandId": f"ext-cmd-{idx}",
                                 "threadId": th, "requestId": rid, "decision": "decline"})
        time.sleep(0.2)
        r1, res1 = e.answer("answer-approval", rid, "alpha", "approve", f"ea-{idx}", True, timeout=40)
        r2, res2 = e.answer("answer-approval", rid, "beta", "deny", f"eb-{idx}", True, timeout=40)
        dbr = db_req(e.db, rid)
        rows = outbox_rows(e.db, rid)
        tid = tool_id_of(rid)
        al2 = [x for x in agent_lines() if x.get("tool_call_id") == tid and x.get("event") == "permission_response"]
        ex2 = [x for x in agent_lines() if x.get("tool_call_id") == tid and x.get("event") == "tool_executed"]
        if (oke and res1.get("outcome") == "already_decided" and res1.get("winner_channel") == "external" and res1.get("winner_decision") == "decline"
                and res2.get("outcome") == "already_decided" and dbr["estado"] == "ja_decidido" and dbr["origem_final"] == "external"
                and dbr["decisao_final"] == "decline" and len(rows) == 2 and fact_count(e.db, rid)[0] == 1
                and len(al2) == 1 and al2[0].get("decision") == "decline" and len(ex2) == 0):
            ext_ok += 1
    cli.close()
    check("G4: 3/3 decididos fora terminam already_decided/external com aviso unico nos 2 canais", ext_ok == 3, f"{ext_ok}/3")

    # ---- G5: cancelado pelo T3 (archive) e queda abrupta do T3 ----
    p("G5: cancelado pelo T3 (thread arquivada) e queda abrupta")
    th_arch = [start_thread(f"ARCHIVE {i}") for i in range(2)]
    pma = wait_pending_for(th_arch)
    pairsa = [(pma[t]["request"], t) for t in th_arch if t in pma]
    seed_reqs(pairsa)
    # ARCHIVE 1: arquiva antes de responder; ARCHIVE 2: claim+die, arquiva, recover
    cli = t3raw.T3Client(port, tok)
    if len(pairsa) == 2:
        rid0, th0 = pairsa[0]
        rid1, th1 = pairsa[1]
        ok_a0, _ = cli.dispatch({"type": "thread.archive", "commandId": "arch-cmd-0", "threadId": th0})
        # claim-and-die no segundo antes do archive
        rr = run(["claim-and-die", "--db", e.db, "--channel", "alpha", "--request-id", rid1,
                  "--response", "approve", "--answer-id", "arch-claim-1"], timeout=20)
        time.sleep(0.2)
        ok_a1, _ = cli.dispatch({"type": "thread.archive", "commandId": "arch-cmd-1", "threadId": th1})
        time.sleep(0.4)
        r0, res0 = e.answer("answer-approval", rid0, "alpha", "approve", "arch-a0", True, timeout=40)
        dbr0 = db_req(e.db, rid0)
        rec_r, rec = e.recover(timeout=40)
        dbr1 = db_req(e.db, rid1)
        tid0 = tool_id_of(rid0)
        tid1 = tool_id_of(rid1)
        al0 = [x for x in agent_lines() if x.get("tool_call_id") == tid0 and x.get("event") in ("permission_response", "tool_executed")]
        al1 = [x for x in agent_lines() if x.get("tool_call_id") == tid1 and x.get("event") in ("permission_response", "tool_executed")]
        ok_cancel = (ok_a0 and ok_a1 and res0.get("outcome") == "cancelled" and dbr0["estado"] == "cancelado"
                     and rec.get("cancelled") == "1" and dbr1["estado"] == "cancelado"
                     and len(outbox_rows(e.db, rid0)) == 2 and len(outbox_rows(e.db, rid1)) == 2
                     and len([x for x in al0 if x.get("event") == "tool_executed"]) == 0
                     and len([x for x in al1 if x.get("event") == "tool_executed"]) == 0)
        check("G5: pedido cancelado pelo T3 (arquivado) -> cancelled nos dois caminhos, nunca aprovado", ok_cancel, (res0, dbr0, rec, dbr1, al0, al1))

    # queda abrupta do T3 com pedido pendente -> depois de religar, expired/not_resumable; arbiter nunca aprova
    th_sd = start_thread("SHUTDOWN 1")
    pmsd = wait_pending_for([th_sd])
    if pmsd:
        ridsd = pmsd[th_sd]["request"]
        seed_reqs([(ridsd, th_sd)])
        # encerra T3 a forca (fecha o Job Object)
        stop_t3(t3proc[0])
        wait_port(port, False, 10)
        t3proc[0] = start_t3(base, port)
        wait_port(port, True, 30)
        time.sleep(1.5)
        r_sd, res_sd = e.answer("answer-approval", ridsd, "alpha", "approve", "sd-a1", True, timeout=40)
        dbrsd = db_req(e.db, ridsd)
        check("G5b: queda abrupta do T3 com pendente -> expired/not_resumable, nunca aprovacao",
              res_sd.get("outcome") in ("expired", "cancelled") and dbrsd["estado"] in ("expirado", "cancelado") and res_sd.get("outcome") != "confirmed",
              (res_sd, dbrsd))
    cli.close()
    stop_t3(t3proc[0])
    time.sleep(0.4)
    wait_port(port, False, 8)


def main():
    global BIN, WORK
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--sem-t3", action="store_true")
    a = ap.parse_args()
    BIN = os.path.abspath(a.bin)
    WORK = os.path.abspath(a.work)
    os.makedirs(WORK, exist_ok=True)
    t0 = time.time()
    try:
        secao_a()
        secao_b()
        secao_c()
        secao_d()
        secao_e()
        secao_f()
        if not a.sem_t3:
            secao_g()
        else:
            p("G: PULADO: SEM_T3=1")
    finally:
        for pr in T3_PROCS:
            stop_t3(pr)
    total = time.time() - t0
    p(f"RESUMO checks_ok={PASS} checks_falhou={FAIL} tempo_s={round(total,1)}")
    if FAIL == 0:
        p("RESULTADO GERAL: TODOS OS CHECKS PASSARAM")
        return 0
    p("RESULTADO GERAL: HA FALHAS")
    for n in NOTOK[:20]:
        p("FALHA " + n)
    return 1


if __name__ == "__main__":
    sys.exit(main())
