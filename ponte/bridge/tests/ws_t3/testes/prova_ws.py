#!/usr/bin/env python3
"""Provas do modulo ws_t3: unitarias, T3 falso (protocolo/handshake/queda) e T3 isolado real."""
import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import fake_t3 as ft
import t3raw

BIN = ""
WORK = ""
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
        p("CHECK FALHOU " + name + " :: " + str(detail)[:500])


def run(args, timeout=60):
    return subprocess.run([BIN] + args, capture_output=True, text=True, timeout=timeout)


def write_token(path, value):
    with open(path, "w", encoding="utf-8") as f:
        f.write(value + "\n")
    return path


def parse_pending(out):
    items = []
    for ln in out.splitlines():
        if ln.startswith("PEND "):
            try:
                items.append(json.loads(ln[5:]))
            except Exception:
                pass
    return items


def parse_proj(out):
    for ln in out.splitlines():
        if ln.startswith("PROJECTION "):
            try:
                return json.loads(ln[11:])
            except Exception:
                return None
    return None


def parse_resp(out):
    for ln in reversed(out.splitlines()):
        if ln.startswith("RESP "):
            d = {}
            for part in ln[5:].split(" "):
                if "=" in part:
                    k, v = part.split("=", 1)
                    d[k] = v
            # detail pode ter espacos: captura o resto
            m = re.match(r"RESP class=(\S+)(?: (.*))?", ln)
            if m:
                d["class"] = m.group(1)
                d["rest"] = m.group(2) or ""
                for mm in re.finditer(r"(\w+)=(.*?)(?= \w+=|$)", m.group(2) or ""):
                    d[mm.group(1)] = mm.group(2)
            return d
    return {}


def parse_err(out):
    for ln in out.splitlines():
        if ln.startswith("ERR "):
            m = re.match(r"ERR code=(\S+) detail=(.*)", ln)
            if m:
                return {"code": m.group(1), "detail": m.group(2)}
    return {}


def free_port(lo=49240, hi=49390):
    for port in range(lo, hi):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", port))
            s.close()
            return port
        except OSError:
            s.close()
    raise RuntimeError("sem porta livre")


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


def secao_unit():
    p("=== A. unitarias (construtores puros) ===")
    r = run(["unit"], timeout=30)
    out = r.stdout
    lines = set(out.splitlines())
    check("A: unit rc=0 e fim", r.returncode == 0 and "UNIT_FIM" in lines, r.stderr[:200])
    expected = [
        "UNIT parse approve_ok ok=1 decision=1 dec=accept",
        "UNIT parse approve_no_flag ok=0 code=USER_APPROVAL_REQUIRED",
        "UNIT parse deny_ok ok=1 decision=1 dec=decline",
        "UNIT parse bad_id_empty ok=0 code=INVALID_REQUEST_ID",
        "UNIT parse bad_id_dash ok=0 code=INVALID_REQUEST_ID",
        "UNIT parse bad_id_space ok=0 code=INVALID_REQUEST_ID",
        "UNIT parse id_long_800 ok=1 decision=0 dec=",
        "UNIT parse id_long_801 ok=0 code=INVALID_REQUEST_ID",
        "UNIT parse text_ok ok=1 decision=0 dec=",
        "UNIT parse text_empty ok=0 code=INVALID_ANSWER",
        "UNIT parse text_nul ok=0 code=INVALID_ANSWER",
        "UNIT parse text_dash ok=0 code=INVALID_ANSWER",
        "UNIT parse text_long ok=0 code=INVALID_ANSWER",
        "UNIT parse text_4000 ok=1 decision=0 dec=",
        "UNIT parse flag_with_text ok=0 code=USAGE",
        "UNIT parse approve_with_space ok=1 decision=0 dec=",
        "UNIT dec approve=accept",
        "UNIT dec deny=decline",
        "UNIT dec always=ERR:INVALID_APPROVAL_RESPONSE",
        "UNIT build option_value ok=1 kind=scalar qid=q1 values={\"q1\":\"red\"}",
        "UNIT build option_label ok=1 kind=scalar qid=q1 values={\"q1\":\"blue\"}",
        "UNIT build option_none_value ok=1 kind=scalar qid=q1 values={\"q1\":\"Com valor nulo\"}",
        "UNIT build custom_refused ok=0 code=ANSWER_NOT_A_CHOICE",
        "UNIT build custom_allowed ok=1 kind=scalar qid=q1 values={\"q1\":\"verde\"}",
        "UNIT build multi_option ok=1 kind=list qid=q1 values={\"q1\":[\"red\"]}",
        "UNIT build multi_custom_refused ok=0 code=ANSWER_NOT_A_CHOICE",
        "UNIT build literal_approve_text ok=1 kind=scalar qid=q1 values={\"q1\":\"approve\"}",
        "UNIT build multi_question ok=0 code=MULTI_QUESTION",
        "UNIT build empty_text ok=0 code=INVALID_ANSWER",
        "UNIT build dash_text ok=0 code=INVALID_ANSWER",
        "UNIT build long_text ok=0 code=INVALID_ANSWER",
        "UNIT choices count=2 first=approve second=deny",
        "UNIT choices_default count=2",
        "UNIT offered accept=1 session=1",
        "UNIT kind question=1 approval=0",
    ]
    missing = [e for e in expected if e not in lines]
    check("A: todos os casos unitarios esperados", len(missing) == 0, missing[:5])


def secao_fake():
    p("=== B. T3 falso (protocolo, erros, queda, enquadramento) ===")
    tok = write_token(os.path.join(WORK, "tok-fake-ws.txt"), "tok-ws-fake-0001")
    srv = ft.FakeT3(0)
    srv.add_request("a1", "t-a1", "Projeto A", "command",
                    item={"type": "approval_request", "requestId": "a1", "prompt": "Rodar comando A",
                          "options": [{"decision": "accept", "label": "Aprovar"}, {"decision": "decline", "label": "Negar"}]})
    srv.add_request("a2", "t-a2", "Projeto A2", "command",
                    item={"type": "approval_request", "requestId": "a2", "prompt": "Negar comando",
                          "options": [{"decision": "accept", "label": "Aprovar"}, {"decision": "decline", "label": "Negar"}]})
    srv.add_request("q1", "t-q1", "Quiz", "user_input",
                    item={"type": "user_input_request", "requestId": "q1", "questions": [
                        {"id": "q1", "header": "Cor", "question": "Qual cor?", "options": [
                            {"label": "Vermelho", "description": "quente", "value": "red"},
                            {"label": "Azul", "description": "fria", "value": "blue"}],
                         "allowCustomAnswer": False}]})
    srv.add_request("q2", "t-q2", "Quiz2", "user_input",
                    item={"type": "user_input_request", "requestId": "q2", "questions": [
                        {"id": "q1", "header": "Cor", "question": "Qual cor?", "options": [
                            {"label": "Vermelho", "description": "quente", "value": "red"},
                            {"label": "Azul", "description": "fria", "value": "blue"}],
                         "allowCustomAnswer": True}]})
    srv.add_request("q3", "t-q3", "Quiz3", "user_input",
                    item={"type": "user_input_request", "requestId": "q3", "questions": [
                        {"id": "q1", "header": "Cores", "question": "Quais cores?", "options": [
                            {"label": "Vermelho", "description": "quente", "value": "red"},
                            {"label": "Azul", "description": "fria", "value": "blue"}],
                         "multiSelect": True, "allowCustomAnswer": False}]})
    srv.add_request("q4", "t-q4", "Quiz4", "user_input",
                    item={"type": "user_input_request", "requestId": "q4", "questions": [
                        {"id": "q1", "header": "Cores", "question": "Quais cores?", "options": [
                            {"label": "Vermelho", "description": "quente", "value": "red"}],
                         "multiSelect": True, "allowCustomAnswer": False}]})
    srv.add_request("q5", "t-q5", "Quiz5", "user_input",
                    item={"type": "user_input_request", "requestId": "q5", "questions": [
                        {"id": "q1", "header": "Um", "question": "Um?", "options": [{"label": "A", "description": "a", "value": "a"}], "allowCustomAnswer": True}]})
    srv.add_request("u1", "t-u1", "U", "command",
                    capability={"type": "not_resumable", "reason": "Provider session was closed before this runtime request was resolved."},
                    item={"type": "approval_request", "requestId": "u1", "prompt": "Sem sessao"})
    srv.add_request("m1", "t-m1", "M", "user_input",
                    item={"type": "user_input_request", "requestId": "m1", "questions": [
                        {"id": "q1", "header": "Um", "question": "Um?", "options": [{"label": "A", "description": "a", "value": "a"}], "allowCustomAnswer": True},
                        {"id": "q2", "header": "Dois", "question": "Dois?", "options": [{"label": "B", "description": "b", "value": "b"}], "allowCustomAnswer": True}]})
    srv.add_request("n1", "t-n1", "N", "command", item=None)
    srv.add_request("c1", "t-c1", "C", "command", status="cancelled",
                    item={"type": "approval_request", "requestId": "c1", "prompt": "Cancelado"})
    srv.add_request("e1", "t-e1", "E", "command", status="expired",
                    item={"type": "approval_request", "requestId": "e1", "prompt": "Expirado"})
    srv.add_request("r1", "t-r1", "R", "command", status="resolved", decision="accept",
                    item={"type": "approval_request", "requestId": "r1", "prompt": "Resolvido"})
    srv.add_request("d1", "t-d1", "D", "command",
                    item={"type": "approval_request", "requestId": "d1", "prompt": "Denegrir",
                          "options": [{"decision": "accept", "label": "A"}, {"decision": "decline", "label": "D"}]})
    srv.add_request("x1", "t-x1", "X", "command",
                    item={"type": "approval_request", "requestId": "x1", "prompt": "Queda"})
    srv.threads["t-idle"] = "Idle"
    base = f"http://127.0.0.1:{srv.port}"

    # pending lista pedidos pendentes e ignora thread sem pendencia
    r = run(["pending", "--base", base, "--token-file", tok], timeout=30)
    pend = parse_pending(r.stdout)
    byid = {x["request_id"]: x for x in pend}
    check("B: pending lista pedidos pendentes", r.returncode == 0 and "PENDING count=" in r.stdout and "a1" in byid and "q1" in byid, r.stdout[:400])
    pa = byid.get("a1", {})
    check("B: pending approval com kind/provider/summary/choices", pa.get("kind") == "approval" and pa.get("provider_kind") == "command" and pa.get("summary") == "Rodar comando A" and pa.get("answerable") is True and [c["answer"] for c in pa.get("choices", [])] == ["approve", "deny"], pa)
    pq = byid.get("q1", {})
    check("B: pending pergunta com choices/value", pq.get("kind") == "question" and pq.get("provider_kind") == "user_input" and pq.get("summary") == "Qual cor?" and [c["answer"] for c in pq.get("choices", [])] == ["red", "blue"], pq)
    pu = byid.get("u1", {})
    check("B: pending not_resumable marca nao respondivel com motivo", pu.get("answerable") is False and pu.get("unanswerable_reason") == "Provider session was closed before this runtime request was resolved.", pu)
    pm = byid.get("m1", {})
    check("B: pending várias perguntas nao respondivel", pm.get("answerable") is False and len(pm.get("questions", [])) == 2 and "Um?" in pm.get("summary", "") and "Dois?" in pm.get("summary", ""), pm)
    pn = byid.get("n1", {})
    check("B: pending sem detalhes nao respondivel", pn.get("answerable") is False and pn.get("summary") == "" and "details" in pn.get("unanswerable_reason", "").lower(), pn)
    check("B: pending nao projetou thread sem pendencia", srv.projection_calls == len(pend) and len(pend) == 12, (srv.projection_calls, len(pend)))
    ack = [m for m in srv.method_calls if m[0] == "Ack"]
    intr = [m for m in srv.method_calls if m[0] == "Interrupt"]
    check("B: pending envia Ack e Interrupt apos snapshot", len(ack) >= 1 and len(intr) >= 1, srv.method_calls[:6])

    # projection estruturada
    r = run(["projection", "--base", base, "--token-file", tok, "--thread-id", "t-a1"], timeout=30)
    pj = parse_proj(r.stdout)
    okp = bool(pj) and pj["runtime_requests"][0]["id"] == "a1" and pj["runtime_requests"][0]["status"] == "pending" and pj["runtime_requests"][0]["capability_type"] == "live"
    okp = okp and any(it["type"] == "approval_request" and it["request_id"] == "a1" and it["prompt"] == "Rodar comando A" for it in pj["turn_items"])
    check("B: projection traz runtimeRequests e turnItems", r.returncode == 0 and okp, pj)

    # respond approval accept / deny via protocolo
    r = run(["respond-approval", "--base", base, "--token-file", tok, "--thread-id", "t-a1",
             "--request-id", "a1", "--decision", "accept", "--command-id", "ws-cmd-1"], timeout=30)
    resp = parse_resp(r.stdout)
    check("B: respond_approval accept -> Success", r.returncode == 0 and resp.get("class") == "success" and resp.get("sequence") == "1", r.stdout + r.stderr)
    r = run(["projection", "--base", base, "--token-file", tok, "--thread-id", "t-a1"], timeout=30)
    pj = parse_proj(r.stdout)
    check("B: projecao confirma resolved/accept", pj and pj["runtime_requests"][0]["status"] == "resolved" and pj["runtime_requests"][0]["decision"] == "accept", pj)
    r = run(["respond-approval", "--base", base, "--token-file", tok, "--thread-id", "t-a2",
             "--request-id", "a2", "--decision", "decline", "--command-id", "ws-cmd-2"], timeout=30)
    resp = parse_resp(r.stdout)
    check("B: respond_approval decline -> Success e aplicado", resp.get("class") == "success" and [a for a in srv.applied if a[0] == "a2"][0][1] == "decline", (r.stdout, srv.applied))

    # Success nao prova decisao: replay do mesmo commandId com decisao oposta devolve Success
    r = run(["respond-approval", "--base", base, "--token-file", tok, "--thread-id", "t-a1",
             "--request-id", "a1", "--decision", "decline", "--command-id", "ws-cmd-1"], timeout=30)
    resp = parse_resp(r.stdout)
    check("B: replay de commandId com decisao oposta devolve Success (nao prova decisao)", resp.get("class") == "success", resp)
    r = run(["projection", "--base", base, "--token-file", tok, "--thread-id", "t-a1"], timeout=30)
    pj = parse_proj(r.stdout)
    check("B: projecao continua accept 1x aplicado", pj and pj["runtime_requests"][0]["decision"] == "accept" and srv.applied_counts.get("a1") == 1, (pj, srv.applied_counts))

    # failure classifications
    r = run(["respond-approval", "--base", base, "--token-file", tok, "--thread-id", "t-r1",
             "--request-id", "r1", "--decision", "decline", "--command-id", "ws-cmd-res"], timeout=30)
    check("B: Failure resolved classificado", parse_resp(r.stdout).get("class") == "failure_resolved", r.stdout)
    r = run(["respond-approval", "--base", base, "--token-file", tok, "--thread-id", "t-c1",
             "--request-id", "c1", "--decision", "accept", "--command-id", "ws-cmd-c"], timeout=30)
    check("B: Failure cancelled classificado", parse_resp(r.stdout).get("class") == "failure_cancelled", r.stdout)
    r = run(["respond-approval", "--base", base, "--token-file", tok, "--thread-id", "t-e1",
             "--request-id", "e1", "--decision", "accept", "--command-id", "ws-cmd-e"], timeout=30)
    check("B: Failure expired classificado", parse_resp(r.stdout).get("class") == "failure_expired", r.stdout)
    r = run(["respond-approval", "--base", base, "--token-file", tok, "--thread-id", "t-u1",
             "--request-id", "u1", "--decision", "accept", "--command-id", "ws-cmd-u"], timeout=30)
    check("B: Failure not_resumable classificado", parse_resp(r.stdout).get("class") == "failure_not_resumable", r.stdout)
    r = run(["respond-approval", "--base", base, "--token-file", tok, "--thread-id", "t-r1",
             "--request-id", "nao-existe", "--decision", "accept", "--command-id", "ws-cmd-none"], timeout=30)
    check("B: Failure not found classificado", parse_resp(r.stdout).get("class") == "failure_not_found", r.stdout)
    r = run(["respond-approval", "--base", base, "--token-file", tok, "--thread-id", "t-r1",
             "--request-id", "nao-existe", "--decision", "accept", "--command-id", "ws-cmd-none"], timeout=30)
    check("B: previouslyRejected classificado", parse_resp(r.stdout).get("class") == "failure_previously_rejected", r.stdout)
    srv.hooks["pre_dispatch"] = lambda req, cmd: "other_failure"
    r = run(["respond-approval", "--base", base, "--token-file", tok, "--thread-id", "t-x1",
             "--request-id", "x1", "--decision", "accept", "--command-id", "ws-cmd-x"], timeout=30)
    srv.hooks.pop("pre_dispatch", None)
    check("B: Failure outro classificado", parse_resp(r.stdout).get("class") == "failure_other", r.stdout)

    # question respond direto (option/multiselect) e via texto da projecao
    r = run(["respond-question", "--base", base, "--token-file", tok, "--thread-id", "t-q1",
             "--request-id", "q1", "--question-id", "q1", "--value", "red", "--command-id", "ws-q-1"], timeout=30)
    check("B: respond_question option -> Success e answers", parse_resp(r.stdout).get("class") == "success" and [a for a in srv.applied if a[0] == "q1"][0][1] == {"q1": "red"}, (r.stdout, srv.applied))
    r = run(["respond-question", "--base", base, "--token-file", tok, "--thread-id", "t-q3",
             "--request-id", "q3", "--question-id", "q1", "--value", "red", "--value", "blue", "--command-id", "ws-q-3"], timeout=30)
    check("B: respond_question lista multiSelect", parse_resp(r.stdout).get("class") == "success" and [a for a in srv.applied if a[0] == "q3"][0][1] == {"q1": ["red", "blue"]}, r.stdout)
    r = run(["respond-question-text", "--base", base, "--token-file", tok, "--thread-id", "t-q2",
             "--request-id", "q2", "--text", "Azul", "--command-id", "ws-q-2"], timeout=30)
    check("B: pergunta por texto casa label e envia value", parse_resp(r.stdout).get("class") == "success" and [a for a in srv.applied if a[0] == "q2"][0][1] == {"q1": "blue"}, r.stdout)
    r = run(["respond-question-text", "--base", base, "--token-file", tok, "--thread-id", "t-q4",
             "--request-id", "q4", "--text", "roxo", "--command-id", "ws-q-4"], timeout=30)
    check("B: texto custom recusado onde allowCustomAnswer=false", parse_err(r.stdout).get("code") == "ANSWER_NOT_A_CHOICE" and not any(a[0] == "q4" for a in srv.applied), r.stdout)
    r = run(["respond-question-text", "--base", base, "--token-file", tok, "--thread-id", "t-m1",
             "--request-id", "m1", "--text", "a", "--command-id", "ws-m-1"], timeout=30)
    check("B: multiplas perguntas recusado", parse_err(r.stdout).get("code") == "MULTI_QUESTION" and not any(a[0] == "m1" for a in srv.applied), r.stdout)
    # literal approve em pergunta e texto (allowCustomAnswer true)
    r = run(["respond-question-text", "--base", base, "--token-file", tok, "--thread-id", "t-q5",
             "--request-id", "q5", "--text", "approve", "--command-id", "ws-q-5"], timeout=30)
    check("B: literal approve e texto em pergunta", parse_resp(r.stdout).get("class") == "success" and [a for a in srv.applied if a[0] == "q5"][0][1] == {"q1": "approve"}, r.stdout)

    # queda no meio (projecao e dispatch)
    orig_proj = srv._handle_projection

    def drop_proj(conn, rid, pl):
        return

    srv._handle_projection = drop_proj
    r = run(["projection", "--base", base, "--token-file", tok, "--thread-id", "t-a1"], timeout=30)
    check("B: conexao fechada no meio da projecao -> ERR TRANSPORT", r.returncode != 0 and parse_err(r.stdout).get("code") == "TRANSPORT", r.stdout + r.stderr[:100])
    srv._handle_projection = orig_proj

    def defect_proj(conn, rid, pl):
        ft.ws_send_json(conn, {"_tag": "Defect", "message": "x"})

    srv._handle_projection = defect_proj
    r = run(["projection", "--base", base, "--token-file", tok, "--thread-id", "t-a1"], timeout=30)
    check("B: Defect -> ERR T3_PROTOCOL", parse_err(r.stdout).get("code") == "T3_PROTOCOL", r.stdout)
    srv._handle_projection = orig_proj

    def auth_proj(conn, rid, pl):
        srv._send_failure(conn, rid, "sem permissao", auth=True)

    srv._handle_projection = auth_proj
    r = run(["projection", "--base", base, "--token-file", tok, "--thread-id", "t-a1"], timeout=30)
    check("B: Failure EnvironmentAuthorizationError -> ERR TOKEN_SCOPE", parse_err(r.stdout).get("code") == "TOKEN_SCOPE", r.stdout)
    srv._handle_projection = orig_proj

    def array_proj(conn, rid, pl):
        tid = pl.get("threadId", "")
        with srv.lock:
            req = None
            for rr_ in srv.requests.values():
                if rr_["thread_id"] == tid:
                    req = rr_
                    break
            snap = srv._projection_obj(req) if req else None
        if snap is None:
            srv._send_failure(conn, rid, "Thread not found")
            return
        ft.ws_send_json(conn, [{"_tag": "Chunk", "requestId": rid, "values": [
            {"_tag": "Exit", "requestId": rid, "exit": {"_tag": "Success", "value": snap}}]}])

    srv._handle_projection = array_proj
    r = run(["projection", "--base", base, "--token-file", tok, "--thread-id", "t-a1"], timeout=30)
    pj = parse_proj(r.stdout)
    check("B: resposta em lista e em Chunk e aceita", bool(pj) and pj["runtime_requests"][0]["id"] == "a1", r.stdout[:300])
    srv._handle_projection = orig_proj

    # dispatch: conexao cai depois do envio -> Transport (incerto)
    srv.hooks["dispatch"] = lambda req, cmd: "drop_before_apply"
    r = run(["respond-approval", "--base", base, "--token-file", tok, "--thread-id", "t-d1",
             "--request-id", "d1", "--decision", "accept", "--command-id", "ws-d-1"], timeout=30)
    check("B: queda apos envio -> RESP class=transport", parse_resp(r.stdout).get("class") == "transport", r.stdout)
    srv.hooks.pop("dispatch", None)

    # validacao de base e token
    r = run(["pending", "--base", "http://10.0.0.1:1", "--token-file", tok], timeout=10)
    check("B: base fora de loopback recusada", parse_err(r.stdout).get("code") == "INVALID_BASE", r.stdout)
    tok_bad_shape = write_token(os.path.join(WORK, "tok-bad.txt"), "espaco invalido")
    r = run(["pending", "--base", base, "--token-file", tok_bad_shape], timeout=10)
    check("B: token com espaco recusado localmente", parse_err(r.stdout).get("code") == "TOKEN_REJECTED", r.stdout)
    tok_empty = write_token(os.path.join(WORK, "tok-empty.txt"), "")
    r = run(["pending", "--base", base, "--token-file", tok_empty], timeout=10)
    check("B: token ausente -> NO_TOKEN", parse_err(r.stdout).get("code") == "NO_TOKEN", r.stdout)

    # handshake 401/403/426/500/accept invalido
    def hs(status, extra=b""):
        def fn(method, path, headers):
            body = b""
            if status == 101:
                return b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: AAAAAAAAAAAAAAAAAAAAAAAAAAA=\r\n\r\n"
            return f"HTTP/1.1 {status} Erro\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode() + extra
        return fn

    for st, code in [(401, "TOKEN_REJECTED"), (403, "TOKEN_REJECTED"), (426, "T3_PROTOCOL"), (500, "T3_PROTOCOL")]:
        s2 = ft.FakeT3(0, handshake=hs(st))
        tok2 = tok
        r = run(["pending", "--base", f"http://127.0.0.1:{s2.port}", "--token-file", tok2], timeout=10)
        check(f"B: handshake {st} -> ERR {code}", parse_err(r.stdout).get("code") == code, r.stdout)
        s2.stop()
    s3 = ft.FakeT3(0, handshake=hs(101))
    r = run(["pending", "--base", f"http://127.0.0.1:{s3.port}", "--token-file", tok], timeout=10)
    check("B: 101 com Sec-WebSocket-Accept errado -> T3_PROTOCOL", parse_err(r.stdout).get("code") == "T3_PROTOCOL", r.stdout)
    s3.stop()

    # mensagem gigante acima do limite -> T3_PROTOCOL sem panico
    def huge_proj(conn, rid, pl):
        ft.ws_send_frame(conn, 1, "x" * (9 * 1024 * 1024))

    srv._handle_projection = huge_proj
    r = run(["projection", "--base", base, "--token-file", tok, "--thread-id", "t-a1"], timeout=30)
    check("B: mensagem acima do limite -> T3_PROTOCOL sem panico", r.returncode != 0 and parse_err(r.stdout).get("code") in ("T3_PROTOCOL", "TRANSPORT"), (r.returncode, r.stdout[:120], r.stderr[:120]))
    srv._handle_projection = orig_proj
    srv.stop()


def secao_real():
    p("=== C. T3 isolado real ===")
    t3iso = os.environ.get("T3ISO", "")
    app = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "t3code")
    if not t3iso or not os.path.exists(t3iso) or not os.path.isdir(app):
        check("C: T3 isolado disponivel", False, "T3ISO/app ausente")
        return
    gdir = os.path.join(WORK, "g")
    base = os.path.join(gdir, "t3")
    proj = os.path.join(gdir, "proj")
    os.makedirs(os.path.join(base, "base", "userdata"), exist_ok=True)
    os.makedirs(proj, exist_ok=True)
    mock = os.path.join(gdir, "mock")
    os.makedirs(mock, exist_ok=True)
    runner = os.path.join(os.path.dirname(AQUI), "cli_runner.exe")
    if not os.path.exists(runner):
        raise RuntimeError("cli_runner.exe ausente")
    shutil.copyfile(runner, os.path.join(mock, "wrapper.exe"))
    agent_py = os.path.join(os.path.dirname(AQUI), "mock_agent.py")
    with open(os.path.join(mock, "wrapper.cfg"), "w", encoding="utf-8", newline="\n") as f:
        f.write("prog=" + sys.executable.replace("\\", "/") + "\n")
        f.write("arg=" + agent_py.replace("\\", "/") + "\n")
    alog = os.path.join(gdir, "agente.log")
    settings = {"defaultRuntimeMode": "approval-required", "providerInstances": {"fakeacp": {
        "driver": "acpRegistry", "displayName": "Fake ACP", "enabled": True,
        "environment": [{"name": "APROV_LOG", "value": alog}],
        "config": {"source": "local", "commandPath": os.path.join(mock, "wrapper.exe"), "commandArgs": [], "enabled": True}}}}
    with open(os.path.join(base, "base", "userdata", "settings.json"), "w", encoding="utf-8") as f:
        json.dump(settings, f)
    port = free_port()
    log = open(os.path.join(WORK, "serve-ws.log"), "a", encoding="utf-8")
    t3 = subprocess.Popen([sys.executable, t3iso, base, "serve", "--host", "127.0.0.1", "--port", str(port), "--no-browser"],
                          stdout=log, stderr=subprocess.STDOUT)
    t3._log = log
    T3_PROCS.append(t3)
    try:
        open(os.path.join(gdir, "t3.pid"), "w").write(str(t3.pid))
    except OSError:
        pass
    if not wait_port(port, True, 30):
        check("C: T3 isolado subiu", False, "porta")
        stop_t3(t3)
        return
    time.sleep(1.5)

    def t3cli(*args):
        return subprocess.run([sys.executable, t3iso, base] + list(args), capture_output=True, text=True, timeout=40)

    r = t3cli("project", "add", proj)
    ok_proj = r.returncode == 0
    time.sleep(0.3)
    tok = ""
    for _ in range(10):
        r = t3cli("auth", "session", "issue", "--scope", "orchestration:read", "--scope", "orchestration:operate",
                  "--ttl", "1d", "--label", "ws-t3", "--subject", "ws-t3", "--token-only")
        ls = [x for x in r.stdout.strip().splitlines() if x.strip()]
        if r.returncode == 0 and ls:
            tok = ls[-1].strip()
            break
        time.sleep(0.25)
    tokfile = write_token(os.path.join(gdir, "token-operate.txt"), tok)
    tok_ro = ""
    for _ in range(5):
        r = t3cli("auth", "session", "issue", "--scope", "orchestration:read", "--ttl", "1d",
                  "--label", "ws-t3-ro", "--subject", "ws-t3-ro", "--token-only")
        ls = [x for x in r.stdout.strip().splitlines() if x.strip()]
        if r.returncode == 0 and ls:
            tok_ro = ls[-1].strip()
            break
        time.sleep(0.25)
    tok_ro_file = write_token(os.path.join(gdir, "token-ro.txt"), tok_ro)
    tok_bad_file = write_token(os.path.join(gdir, "token-bad.txt"), "token-invalido-0001")
    check("C: T3 isolado pronto (projeto e tokens)", ok_proj and len(tok) > 20 and len(tok_ro) > 20, (r.returncode, r.stderr[:150]))
    base_url = f"http://127.0.0.1:{port}"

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

    def start_thread(prompt):
        last = None
        for _ in range(8):
            rr = t3cli("thread", "start", proj, prompt, "--provider", "fakeacp", "--model", "fake-model", "--json")
            try:
                d = json.loads(rr.stdout)
                if d.get("threadId"):
                    return d["threadId"]
            except Exception:
                pass
            last = (rr.returncode, rr.stdout[:100], rr.stderr[:100])
            time.sleep(0.3)
        raise RuntimeError(f"thread start falhou: {last}")

    def pending_all(tok_path=None):
        rr = run(["pending", "--base", base_url, "--token-file", tok_path or tokfile], timeout=30)
        return rr, parse_pending(rr.stdout)

    def wait_pending_threads(threads, timeout=20, tok_path=None):
        want = set(threads)
        end = time.time() + timeout
        got = {}
        last = None
        while time.time() < end:
            rr, items = pending_all(tok_path)
            last = rr
            got = {x["thread_id"]: x for x in items if x.get("thread_id") in want}
            if len(got) == len(want):
                return got, rr
            time.sleep(0.15)
        return got, last

    def wait_proj(thread, pred, timeout=15):
        end = time.time() + timeout
        last = None
        while time.time() < end:
            rr = run(["projection", "--base", base_url, "--token-file", tokfile, "--thread-id", thread], timeout=30)
            pj = parse_proj(rr.stdout)
            last = pj
            if pj and pred(pj):
                return pj
            time.sleep(0.15)
        return last

    def count_elic():
        return len([x for x in agent_lines() if x.get("event") == "elicitation_response"])

    def tool_id_of(rid):
        m = re.search(r"cmd-[0-9a-f]+", rid or "")
        return m.group(0) if m else ""

    # ---- approve ----
    th_a = start_thread("EXECUTAR APROVAR")
    got, _ = wait_pending_threads([th_a], 25)
    pa = got.get(th_a, {})
    check("C: pending real lista pedido de aprovacao com kind/summary/choices",
          pa.get("kind") == "approval" and pa.get("provider_kind") == "command" and pa.get("answerable") is True
          and "aprov" in pa.get("summary", "").lower() and any(c.get("answer") == "approve" for c in pa.get("choices", [])), pa)
    rid_a = pa.get("request_id", "")
    rr = run(["projection", "--base", base_url, "--token-file", tokfile, "--thread-id", th_a], timeout=30)
    pj = parse_proj(rr.stdout)
    check("C: projection real mostra runtimeRequests e approval_request",
          bool(pj) and any(r.get("id") == rid_a and r.get("status") == "pending" and r.get("kind") == "command" for r in pj.get("runtime_requests", []))
          and any(it.get("type") == "approval_request" and it.get("request_id") == rid_a for it in pj.get("turn_items", [])), pj)
    rr = run(["respond-approval", "--base", base_url, "--token-file", tokfile, "--thread-id", th_a,
              "--request-id", rid_a, "--decision", "accept", "--command-id", "ws-real-ap-1"], timeout=30)
    check("C: respond_approval approve -> Success real", parse_resp(rr.stdout).get("class") == "success", rr.stdout + rr.stderr[:150])
    pj = wait_proj(th_a, lambda x: x["runtime_requests"][0].get("status") == "resolved")
    tid_a = tool_id_of(rid_a)
    al = agent_lines()
    perm = [x for x in al if x.get("event") == "permission_response" and x.get("tool_call_id") == tid_a]
    exe = [x for x in al if x.get("event") == "tool_executed" and x.get("tool_call_id") == tid_a]
    check("C: approve aplica allow-once, 1 execucao e projecao resolved/accept",
          bool(pj) and pj["runtime_requests"][0].get("decision") == "accept"
          and len(perm) == 1 and perm[0].get("option_id") == "allow-once" and perm[0].get("decision") == "accept"
          and len(exe) == 1, (pj, perm, exe))

    # ---- deny ----
    th_d = start_thread("EXECUTAR NEGAR")
    got, _ = wait_pending_threads([th_d], 25)
    pd = got.get(th_d, {})
    rid_d = pd.get("request_id", "")
    rr = run(["respond-approval", "--base", base_url, "--token-file", tokfile, "--thread-id", th_d,
              "--request-id", rid_d, "--decision", "decline", "--command-id", "ws-real-dn-1"], timeout=30)
    pj = wait_proj(th_d, lambda x: x["runtime_requests"][0].get("status") == "resolved")
    tid_d = tool_id_of(rid_d)
    al = agent_lines()
    perm = [x for x in al if x.get("event") == "permission_response" and x.get("tool_call_id") == tid_d]
    exe = [x for x in al if x.get("event") == "tool_executed" and x.get("tool_call_id") == tid_d]
    check("C: respond_approval deny -> reject-once, 0 execucoes, projecao resolved/decline",
          parse_resp(rr.stdout).get("class") == "success" and bool(pj) and pj["runtime_requests"][0].get("decision") == "decline"
          and len(perm) == 1 and perm[0].get("option_id") == "reject-once" and len(exe) == 0, (rr.stdout, pj, perm, exe))

    # ---- pergunta: opcao, custom, multiSelect ----
    el0 = count_elic()
    th_q = start_thread("ELICIT_SINGLE")
    got, _ = wait_pending_threads([th_q], 25)
    pq = got.get(th_q, {})
    check("C: pending real de pergunta com kind question e choices",
          pq.get("kind") == "question" and pq.get("provider_kind") == "user_input"
          and [c.get("answer") for c in pq.get("choices", [])] == ["vermelho", "azul"], pq)
    rid_q = pq.get("request_id", "")
    rr = run(["projection", "--base", base_url, "--token-file", tokfile, "--thread-id", th_q], timeout=30)
    pj = parse_proj(rr.stdout)
    itq = [it for it in (pj or {}).get("turn_items", []) if it.get("type") == "user_input_request"]
    check("C: projecao real traz user_input_request com allowCustomAnswer=false",
          len(itq) == 1 and itq[0]["questions"][0]["allow_custom_answer"] is False, itq)
    rr = run(["respond-question-text", "--base", base_url, "--token-file", tokfile, "--thread-id", th_q,
              "--request-id", rid_q, "--text", "verde", "--command-id", "ws-real-q-bad"], timeout=30)
    check("C: pergunta real recusa texto custom quando allowCustomAnswer=false", parse_err(rr.stdout).get("code") == "ANSWER_NOT_A_CHOICE", rr.stdout)
    rr = run(["respond-question-text", "--base", base_url, "--token-file", tokfile, "--thread-id", th_q,
              "--request-id", rid_q, "--text", "azul", "--command-id", "ws-real-q-1"], timeout=30)
    pj = wait_proj(th_q, lambda x: x["runtime_requests"][0].get("status") == "resolved")
    elic = [x for x in agent_lines() if x.get("event") == "elicitation_response"][el0:]
    ans_q = pj["runtime_requests"][0].get("answers", []) if pj else []
    check("C: pergunta real respondida por opcao chega ao agente (cor=azul)",
          parse_resp(rr.stdout).get("class") == "success" and bool(pj) and pj["runtime_requests"][0].get("status") == "resolved"
          and len(ans_q) == 1 and ans_q[0].get("values") == ["azul"]
          and len(elic) == 1 and elic[0].get("content") == {"cor": "azul"}, (rr.stdout, pj, ans_q, elic))

    el0 = count_elic()
    th_qc = start_thread("ELICIT_SINGLE_CUSTOM")
    got, _ = wait_pending_threads([th_qc], 25)
    pqc = got.get(th_qc, {})
    rid_qc = pqc.get("request_id", "")
    rr = run(["projection", "--base", base_url, "--token-file", tokfile, "--thread-id", th_qc], timeout=30)
    pj = parse_proj(rr.stdout)
    itq = [it for it in (pj or {}).get("turn_items", []) if it.get("type") == "user_input_request"]
    ok_allow = len(itq) == 1 and itq[0]["questions"][0]["allow_custom_answer"] is True
    rr = run(["respond-question-text", "--base", base_url, "--token-file", tokfile, "--thread-id", th_qc,
              "--request-id", rid_qc, "--text", "roxo", "--command-id", "ws-real-q-custom"], timeout=30)
    pj = wait_proj(th_qc, lambda x: x["runtime_requests"][0].get("status") == "resolved")
    elic = [x for x in agent_lines() if x.get("event") == "elicitation_response"][el0:]
    check("C: pergunta real aceita texto custom quando permitido",
          ok_allow and parse_resp(rr.stdout).get("class") == "success" and bool(pj)
          and pj["runtime_requests"][0].get("status") == "resolved" and elic and elic[0].get("content") == {"cor": "roxo"}, (ok_allow, rr.stdout, pj, elic))

    el0 = count_elic()
    th_qm = start_thread("ELICIT_MULTI")
    got, _ = wait_pending_threads([th_qm], 25)
    pqm = got.get(th_qm, {})
    rid_qm = pqm.get("request_id", "")
    rr = run(["projection", "--base", base_url, "--token-file", tokfile, "--thread-id", th_qm], timeout=30)
    pj = parse_proj(rr.stdout)
    itq = [it for it in (pj or {}).get("turn_items", []) if it.get("type") == "user_input_request"]
    ok_multi = len(itq) == 1 and itq[0]["questions"][0]["multi_select"] is True
    rr = run(["respond-question-text", "--base", base_url, "--token-file", tokfile, "--thread-id", th_qm,
              "--request-id", rid_qm, "--text", "vermelho", "--command-id", "ws-real-q-multi"], timeout=30)
    pj = wait_proj(th_qm, lambda x: x["runtime_requests"][0].get("status") == "resolved")
    elic = [x for x in agent_lines() if x.get("event") == "elicitation_response"][el0:]
    check("C: pergunta real multiSelect envia lista ao agente",
          ok_multi and parse_resp(rr.stdout).get("class") == "success" and bool(pj)
          and pj["runtime_requests"][0].get("status") == "resolved" and elic and elic[0].get("content") == {"cores": ["vermelho"]}, (ok_multi, rr.stdout, pj, elic))

    # ---- token invalido e sem escopo ----
    rr = run(["pending", "--base", base_url, "--token-file", tok_bad_file], timeout=30)
    check("C: token invalido no T3 real -> ERR TOKEN_REJECTED", parse_err(rr.stdout).get("code") == "TOKEN_REJECTED", rr.stdout)
    th_ro = start_thread("EXECUTAR TOKEN RO")
    got, _ = wait_pending_threads([th_ro], 25)
    pro = got.get(th_ro, {})
    rid_ro = pro.get("request_id", "")
    rr = run(["pending", "--base", base_url, "--token-file", tok_ro_file], timeout=30)
    pro_ro = [x for x in parse_pending(rr.stdout) if x.get("request_id") == rid_ro]
    rr = run(["respond-approval", "--base", base_url, "--token-file", tok_ro_file, "--thread-id", th_ro,
              "--request-id", rid_ro, "--decision", "accept", "--command-id", "ws-real-ro-1"], timeout=30)
    check("C: token so leitura lista pending mas nao responde (TOKEN_SCOPE)",
          len(pro_ro) == 1 and parse_err(rr.stdout).get("code") == "TOKEN_SCOPE", (rr.stdout, pro_ro))
    rr = run(["projection", "--base", base_url, "--token-file", tok_ro_file, "--thread-id", th_ro], timeout=30)
    check("C: token so leitura le projecao", bool(parse_proj(rr.stdout)), rr.stdout[:150])

    # ---- previouslyRejected, FailureResolved ----
    rr = run(["respond-approval", "--base", base_url, "--token-file", tokfile, "--thread-id", th_a,
              "--request-id", "req-inexistente-1", "--decision", "accept", "--command-id", "ws-real-nf-1"], timeout=30)
    c1 = parse_resp(rr.stdout).get("class")
    rr = run(["respond-approval", "--base", base_url, "--token-file", tokfile, "--thread-id", th_a,
              "--request-id", "req-inexistente-1", "--decision", "accept", "--command-id", "ws-real-nf-1"], timeout=30)
    c2 = parse_resp(rr.stdout).get("class")
    rr = run(["respond-approval", "--base", base_url, "--token-file", tokfile, "--thread-id", th_a,
              "--request-id", "req-inexistente-1", "--decision", "accept", "--command-id", "ws-real-nf-2"], timeout=30)
    c3 = parse_resp(rr.stdout).get("class")
    check("C: T3 real: not found -> previouslyRejected com mesmo commandId -> not found com novo",
          c1 == "failure_not_found" and c2 == "failure_previously_rejected" and c3 == "failure_not_found", (c1, c2, c3))
    rr = run(["respond-approval", "--base", base_url, "--token-file", tokfile, "--thread-id", th_a,
              "--request-id", rid_a, "--decision", "decline", "--command-id", "ws-real-res-1"], timeout=30)
    check("C: T3 real: pedido ja resolved -> Failure resolved", parse_resp(rr.stdout).get("class") == "failure_resolved", rr.stdout)

    # ---- cancelado por archive do T3 -> cancelled ----
    th_c = start_thread("ARCHIVE WS")
    got, _ = wait_pending_threads([th_c], 25)
    rid_c = got.get(th_c, {}).get("request_id", "")
    cli = t3raw.T3Client(port, tok)
    okarc, _ = cli.dispatch({"type": "thread.archive", "commandId": "ws-arch-1", "threadId": th_c})
    time.sleep(0.4)
    pj = wait_proj(th_c, lambda x: x["runtime_requests"][0].get("status") == "cancelled")
    rr = run(["respond-approval", "--base", base_url, "--token-file", tokfile, "--thread-id", th_c,
              "--request-id", rid_c, "--decision", "accept", "--command-id", "ws-real-canc-1"], timeout=30)
    check("C: T3 real: pedido cancelado -> Failure cancelled (nunca aprovacao)",
          okarc and bool(pj) and pj["runtime_requests"][0].get("status") == "cancelled"
          and parse_resp(rr.stdout).get("class") in ("failure_cancelled", "failure_not_resumable"), (okarc, pj, rr.stdout))
    cli.close()

    # ---- queda do T3 no meio: transporte sem panico; apos religar, expired/not_resumable ----
    th_s = start_thread("SHUTDOWN WS")
    got, _ = wait_pending_threads([th_s], 25)
    rid_s = got.get(th_s, {}).get("request_id", "")
    # encerra o T3 isolado e testa chamadas com ele fora
    stop_t3(t3)
    wait_port(port, False, 10)
    time.sleep(0.2)
    rr = run(["pending", "--base", base_url, "--token-file", tokfile], timeout=15)
    check("C: T3 fora do ar -> pending retorna erro de transporte sem panico", rr.returncode != 0 and parse_err(rr.stdout).get("code") in ("TRANSPORT", "NO_TOKEN", "T3_PROTOCOL"), rr.stdout + rr.stderr[:100])
    rr = run(["respond-approval", "--base", base_url, "--token-file", tokfile, "--thread-id", th_s,
              "--request-id", rid_s, "--decision", "accept", "--command-id", "ws-real-down-1"], timeout=15)
    check("C: T3 fora do ar -> respond_approval vira Transport", parse_resp(rr.stdout).get("class") == "transport", rr.stdout + rr.stderr[:100])
    # religa mesmo T3: pedido vira expired/not_resumable; responder nao aprova
    log2 = open(os.path.join(WORK, "serve-ws.log"), "a", encoding="utf-8")
    t3b = subprocess.Popen([sys.executable, t3iso, base, "serve", "--host", "127.0.0.1", "--port", str(port), "--no-browser"],
                           stdout=log2, stderr=subprocess.STDOUT)
    t3b._log = log2
    T3_PROCS.append(t3b)
    try:
        open(os.path.join(gdir, "t3.pid"), "w").write(str(t3b.pid))
    except OSError:
        pass
    if wait_port(port, True, 30):
        time.sleep(1.5)
        rr = run(["projection", "--base", base_url, "--token-file", tokfile, "--thread-id", th_s], timeout=30)
        pj = parse_proj(rr.stdout)
        st_s = pj["runtime_requests"][0].get("status") if pj else None
        cap_s = pj["runtime_requests"][0].get("capability_type") if pj else None
        rr2 = run(["respond-approval", "--base", base_url, "--token-file", tokfile, "--thread-id", th_s,
                   "--request-id", rid_s, "--decision", "accept", "--command-id", "ws-real-exp-1"], timeout=30)
        cls = parse_resp(rr2.stdout).get("class")
        check("C: T3 religado -> pedido expired/cancelled nao_resumable e resposta recusada",
              st_s in ("expired", "cancelled") and cap_s == "not_resumable" and cls in ("failure_expired", "failure_cancelled", "failure_not_resumable"), (st_s, cap_s, rr2.stdout))
    else:
        check("C: T3 religado para conferir expirado", False, "porta")
    stop_t3(t3b)
    time.sleep(0.3)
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
        secao_unit()
        secao_fake()
        if not a.sem_t3:
            secao_real()
        else:
            p("C: PULADO: SEM_T3=1")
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
