#!/usr/bin/env python3
"""Provas do modulo http_inbox (Blood 0.0.23): simulador do receiver, falhas,
ancora/recriacao, idempotencia, TOTP, laco e corridas com dois canais + T3 falso."""
import argparse
import hashlib
import hmac
import http.server
import json
import os
import re
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import urllib.parse

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(AQUI, "testes"))
import fake_t3  # noqa: E402

BIN = ""
WORK = ""
TOKEN = ""
RULES = "alpha:all,beta:important,gamma:important"
PASS = 0
FAIL = 0
NOTOK = []
KILL_PY = ""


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


def run_bin(args, timeout=90):
    return subprocess.run([BIN] + args, capture_output=True, text=True, timeout=timeout)


def kv_line(r, prefix):
    for ln in reversed(r.stdout.splitlines()):
        if ln.startswith(prefix):
            return parse_kv(ln)
    return {}


def parse_kv(line):
    out = {}
    for part in line.strip().split(" "):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k] = v
    return out


def ref_for(channel, rid):
    return "r_" + hashlib.sha256(("ref:" + channel + ":" + rid).encode()).hexdigest()[:8]


def msg_line(payload, received_at="2026-12-28T00:00:00.000Z"):
    return {"received_at": received_at, "payload": payload}


def answer_payload(rid, channel, code, decision="approve", totp=None):
    pl = {"type": "t3.answer", "ref": ref_for(channel, rid), "code": code, "decision": decision}
    if totp is not None:
        pl["totp"] = totp
    return pl


def q(db, sql, params=()):
    con = sqlite3.connect(db, timeout=10)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def q_exec(db, sql, params=()):
    con = sqlite3.connect(db, timeout=10)
    try:
        con.execute(sql, params)
        con.commit()
    finally:
        con.close()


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


class InboxServer:
    def __init__(self, token, lines=None):
        self.expected_token = token
        self.lines = list(lines or [])
        self.lock = threading.Lock()
        self.requests = []
        self.status_override = None
        self.count_delta = 0
        self.slow_s = 0.0
        self.large_bytes = 0
        self.raw_body = None
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def do_GET(self):
                try:
                    self._get()
                except Exception:
                    try:
                        self.send_response(500)
                        self.end_headers()
                    except Exception:
                        pass

            def _get(self):
                path = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(path.query, keep_blank_values=True)
                raw_since = qs.get("since", [None])[0]
                with outer.lock:
                    outer.requests.append(raw_since)
                    status = outer.status_override
                    slow = outer.slow_s
                    large = outer.large_bytes
                    raw_body = outer.raw_body
                    expected = outer.expected_token
                    lines = list(outer.lines)
                    delta = outer.count_delta
                if slow > 0:
                    time.sleep(slow)
                if status is not None:
                    body = b'{"count":0,"messages":[]}'
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                auth = self.headers.get("Authorization", "")
                if auth != "Bearer " + expected:
                    body = b'{"count":0,"messages":[]}'
                    self.send_response(401)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if raw_body is not None:
                    body = raw_body
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    try:
                        self.wfile.write(body)
                    except OSError:
                        pass
                    return
                if large > 0:
                    body = b'{"count":1,"messages":["' + (b"x" * large) + b'"]}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    try:
                        self.wfile.write(body)
                    except OSError:
                        pass
                    return
                if raw_since is None:
                    self._send(400, b'{"count":0,"messages":[]}')
                    return
                try:
                    since = int(raw_since)
                except ValueError:
                    self._send(400, b'{"count":0,"messages":[]}')
                    return
                if since < 0:
                    since = 0
                count = len(lines) + delta
                msgs = lines[since:] if since < len(lines) else []
                body = json.dumps({"count": count, "messages": msgs}, ensure_ascii=False).encode("utf-8")
                self._send(200, body)

            def _send(self, code, body):
                self.send_response(code)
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

    def stop(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass


class Env:
    def __init__(self, name, token="tok_inbox_prova-1.2_3/4+5=~", rules=RULES):
        self.dir = os.path.join(WORK, name)
        os.makedirs(self.dir)
        self.root = self.dir
        for sub in (self.dir, os.path.join(self.dir, "secrets"), os.path.join(self.dir, "tmp")):
            r = run_bin(["prep-dir", sub])
            if r.returncode != 0:
                raise RuntimeError("prep-dir " + r.stdout)
        self.tmp = os.path.join(self.dir, "tmp")
        self.db = os.path.join(self.dir, "ponte.sqlite")
        r = run_bin(["create-db", "--db", self.db, "--channels", "alpha,beta,gamma"])
        if "CREATE ok=1" not in r.stdout:
            raise RuntimeError("create-db " + r.stdout + r.stderr)
        self.rules = rules
        self.token = token
        self.set_token(token)
        self.srv = fake_t3.FakeT3(0)
        self.base = f"http://127.0.0.1:{self.srv.port}"
        self.sim = None

    def set_token(self, token):
        self.token = token
        src = os.path.join(self.dir, "tok-src-" + hashlib.sha256(token.encode()).hexdigest()[:8])
        with open(src, "w", encoding="utf-8") as f:
            f.write(token + "\n")
        r = run_bin(["write-secret", self.root, "secrets/alpha.input", src])
        try:
            os.remove(src)
        except OSError:
            pass
        if "OK" not in r.stdout:
            raise RuntimeError("write-secret " + r.stdout + r.stderr)

    def ensure_sim(self, lines=None):
        if self.sim is None:
            self.sim = InboxServer(self.token, lines)
        return self.sim

    def add_request(self, rid, refs, deliver_channels=(), expires_ms=None, fake=True, title=None):
        if expires_ms is None:
            expires_ms = int(time.time() * 1000) + 600000
        args = ["seed-request", "--db", self.db, "--rid", rid, "--thread", "th-" + rid, "--expires-ms", str(expires_ms)]
        for ch, code in refs.items():
            args += ["--ref", f"{ch}:{code}"]
        r = run_bin(args)
        if "SEED ok=1" not in r.stdout:
            raise RuntimeError("seed %s: %s %s" % (rid, r.stdout, r.stderr))
        if deliver_channels:
            dargs = ["deliver", "--db", self.db, "--rid", rid]
            for ch in deliver_channels:
                dargs += ["--channel", ch]
            r = run_bin(dargs)
            if "DELIVER ok=1" not in r.stdout:
                raise RuntimeError("deliver %s: %s" % (rid, r.stdout))
        if fake:
            item = {"type": "approval_request", "requestId": rid, "prompt": "Aprovar comando"}
            self.srv.add_request(rid, "th-" + rid, title=title or ("Projeto " + rid), provider_kind="command", item=item)

    def poll_args(self, sim, channel="alpha", max_poll_s=2, max_body=1048576, auth=False,
                  connect_timeout=0, max_time=0, extra=None):
        args = ["poll", "--db", self.db, "--root", self.root, "--channel", channel,
                "--url", sim.url if sim is not None else "http://127.0.0.1:1/inbox",
                "--base", self.base, "--rules", self.rules, "--token-file", TOKEN,
                "--tmp-base", self.tmp, "--max-poll-s", str(max_poll_s), "--max-body", str(max_body),
                "--authenticator", "1" if auth else "0"]
        if connect_timeout:
            args += ["--connect-timeout", str(connect_timeout)]
        if max_time:
            args += ["--max-time", str(max_time)]
        if extra:
            args += extra
        return args

    def poll(self, sim, timeout=60, **kw):
        r = run_bin(self.poll_args(sim, **kw), timeout=timeout)
        return r, kv_line(r, "POLL ")

    def deliver(self, rid, channels):
        dargs = ["deliver", "--db", self.db, "--rid", rid]
        for ch in channels:
            dargs += ["--channel", ch]
        r = run_bin(dargs)
        return "DELIVER ok=1" in r.stdout

    def state_row(self, channel="alpha"):
        rows = q(self.db, "SELECT curso, ultimo_indice, ancora FROM inbox_state WHERE canal=?", (channel,))
        return rows[0] if rows else None

    def stop(self):
        if self.sim is not None:
            self.sim.stop()
        self.srv.stop()


def check_request_closed(env, rid, expected_estado="confirmado"):
    rows = q(env.db, "SELECT estado, canal_vencedor, decisao_final, origem_final FROM requests WHERE id=?", (rid,))
    return rows[0] if rows else None


def scenario_unit():
    p("=== A. unidade: URL, token, classificacao ===")
    r = run_bin(["unit"])
    lines = r.stdout.splitlines()
    check("A: unit rc=0 e terminou", r.returncode == 0 and "UNIT_FIM" in lines, r.stdout[-200:])
    oks = [ln for ln in lines if " ok=1" in ln or " ok=" in ln]
    url_ok = all("ok=1" in ln for ln in lines if ln.startswith("URL "))
    check("A: build_since_url com/sem query, since negativo -> 0, base terminando em ?", url_ok and len([x for x in lines if x.startswith("URL ")]) == 4, lines[:4])
    tok = [ln for ln in lines if ln.startswith("TOK ")]
    check("A: token trim newline/CR, alfabeto Bearer, vazio/caractere invalido recusados",
          any(ln == "TOK good 1" for ln in tok) and any(ln == "TOK eol 1" for ln in tok)
          and any(ln == "TOK empty 2" for ln in tok) and any(ln == "TOK bad 2" for ln in tok), tok)
    cl = [ln for ln in lines if ln.startswith("CLASS ")]
    check("A: 401/403/400 pausam; 5xx/timeout/count_mismatch/secret faltando retry/pause",
          bool(cl) and "http_401=pause" in cl[0] and "http_403=pause" in cl[0] and "http_400=pause" in cl[0]
          and "http_5xx=retry" in cl[0] and "timeout=retry" in cl[0] and "mismatch=retry" in cl[0]
          and "secret=pause" in cl[0], cl)


def scenario_idle():
    p("=== B. so consulta com pedido aberto entregue ao canal ===")
    e = Env("b_idle")
    sim = e.ensure_sim()
    try:
        r, rep = e.poll(sim)
        check("B: sem pedido nenhum -> idle e 0 requisicoes HTTP", rep.get("fetched") == "0" and rep.get("class") == "idle" and len(sim.requests) == 0, (rep, sim.requests))
        e.add_request("rb1", {"alpha": "cod-b1"}, deliver_channels=(), fake=True)
        r, rep = e.poll(sim)
        check("B: pedido aberto mas aviso ainda nao entregue -> 0 requisicoes HTTP", rep.get("fetched") == "0" and len(sim.requests) == 0, (rep, sim.requests))
        check("B: deliver marca aviso entregue", e.deliver("rb1", ["alpha"]))
        r, rep = e.poll(sim)
        check("B: pedido aberto entregue -> consulta (primeira leitura do fim)", rep.get("fetched") == "1" and rep.get("ok") == "1" and rep.get("initialized") == "1" and len(sim.requests) == 1 and sim.requests[0] == "9007199254740991", (rep, sim.requests))
        # fecha o pedido (expirado) e confirma que para de consultar
        q_exec(e.db, "UPDATE requests SET estado='expirado', encerrado_em=? WHERE id='rb1'", (int(time.time() * 1000),))
        before = len(sim.requests)
        r, rep = e.poll(sim)
        check("B: sem pedido aberto -> volta a nao consultar (0 novas requisicoes)", rep.get("fetched") == "0" and len(sim.requests) == before, (rep, len(sim.requests), before))
    finally:
        e.stop()


def scenario_basic():
    p("=== C. primeira leitura do fim, resposta unica, ancora, repeticao idempotente ===")
    e = Env("c_basic")
    sim = e.ensure_sim(lines=[
        {"received_at": "2026-12-27T00:00:00.000Z", "payload": {"type": "t3.answer", "ref": "r_aaaaaaaa", "code": "HISTORIC", "decision": "approve"}},
        "linha historica invalida",
    ])
    try:
        e.add_request("rc1", {"alpha": "code-c1"}, deliver_channels=["alpha"])
        # primeira leitura: history skipped
        r, rep = e.poll(sim)
        st = e.state_row()
        check("C: primeira leitura ignora historico e grava cursor=count, ultimo=-1",
              rep.get("initialized") == "1" and rep.get("count") == "2" and rep.get("new_lines") == "0"
              and st is not None and st[0] == 2 and st[1] == -1 and st[2] == "", (rep, st))
        q_db = q(e.db, "SELECT estado FROM requests WHERE id='rc1'")[0][0]
        check("C: resposta no historico nao foi processada", q_db == "aberto" and len(e.srv.applied) == 0, q_db)
        # append nova resposta valida
        with sim.lock:
            sim.lines.append(msg_line(answer_payload("rc1", "alpha", "code-c1", "approve")))
        r, rep = e.poll(sim)
        db_req = check_request_closed(e, "rc1")
        check("C: resposta nova processa e confirma uma vez",
              rep.get("answers") == "1" and rep.get("confirmed") == "1" and db_req is not None and db_req[0] == "confirmado"
              and len(e.srv.applied) == 1 and e.srv.applied[0][0] == "rc1" and e.srv.applied[0][1] == "accept", (rep, db_req, e.srv.applied))
        st2 = e.state_row()
        check("C: cursor avanca para count e ancora e a ultima linha",
              st2 is not None and st2[0] == 3 and st2[1] == 2 and st2[2].startswith("2|2026-12-28T00:00:00.000Z|"), st2)
        # segunda resposta: consulta com since=ultimo para conferir ancora
        e.add_request("rc2", {"alpha": "code-c2"}, deliver_channels=["alpha"])
        with sim.lock:
            sim.lines.append(msg_line(answer_payload("rc2", "alpha", "code-c2", "deny")))
        reqs_before = len(sim.requests)
        r, rep = e.poll(sim)
        db2 = check_request_closed(e, "rc2")
        check("C: ancora confere a linha anterior e processa so a nova (since=ultimo_indice)",
              rep.get("new_lines") == "1" and db2 is not None and db2[0] == "confirmado" and db2[2] == "decline"
              and len(e.srv.applied) == 2 and len(sim.requests) == reqs_before + 1 and sim.requests[-1] == "2", (rep, db2, sim.requests[-3:]))
        # pedido aberto extra mantem o polling ativo durante os testes de reprocessamento
        e.add_request("rc3", {"alpha": "code-c3"}, deliver_channels=["alpha"])
        # repeticao da mesma linha apos queda antes de gravar cursor: volta estado para antes do lote
        # (estado valido anterior: count=2, ultimo=-1, ancora vazia)
        q_exec(e.db, "UPDATE inbox_state SET curso=2, ultimo_indice=-1, ancora='' WHERE canal='alpha'")
        # agora o arquivo tem 4 linhas; since=2 processa linhas 2 e 3 de novo (mesmas identidades)
        applied_before = len(e.srv.applied)
        r, rep = e.poll(sim)
        check("C: reprocessar as mesmas linhas (queda antes do cursor) nao gera segunda decisao",
              len(e.srv.applied) == applied_before and rep.get("last_code") in ("-", "") and e.state_row()[0] == 4,
              (rep, e.srv.applied))
        # respostas repetidas no mesmo batch por recriacao? repetir linha identica em novo indice com ref usada e ignorado
        with sim.lock:
            sim.lines.append(msg_line(answer_payload("rc1", "alpha", "code-c1", "deny")))
        r, rep = e.poll(sim)
        check("C: ref usada em linha nova (indice diferente) e ignorada (sem segunda decisao)",
              len(e.srv.applied) == applied_before and rep.get("ignored") == "1", (rep, len(e.srv.applied)))
    finally:
        e.stop()


def scenario_failures():
    p("=== D. linha crua, count divergente, 400/401/403/500, servidor fora, lento, resposta grande ===")
    e = Env("d_fail")
    sim = e.ensure_sim()
    try:
        e.add_request("rd1", {"alpha": "code-d1"}, deliver_channels=["alpha"])
        r, rep = e.poll(sim)
        check("D: base primeira leitura", rep.get("initialized") == "1" and rep.get("count") == "0", rep)
        st0 = e.state_row()
        # linha em texto cru
        with sim.lock:
            sim.lines.append("{ isso nao e json valido")
        r, rep = e.poll(sim)
        st1 = e.state_row()
        check("D: linha em texto cru conta como linha, e ignorada e avanca cursor",
              rep.get("ok") == "1" and rep.get("ignored") == "1" and rep.get("new_lines") == "1"
              and st1[0] == 1 and st1[1] == 0 and len(e.srv.applied) == 0, (rep, st1))
        # objeto sem payload tambem invalido
        with sim.lock:
            sim.lines.append({"received_at": "2026-12-28T00:00:00.000Z"})
        r, rep = e.poll(sim)
        check("D: objeto sem payload e ignorado e avanca", rep.get("ignored") == "1" and e.state_row()[0] == 2, rep)
        # count divergente
        sim.count_delta = 1
        before = e.state_row()
        r, rep = e.poll(sim)
        check("D: count divergente -> count_mismatch retry, cursor nao avanca",
              rep.get("ok") == "0" and rep.get("error") == "count_mismatch" and rep.get("class") == "retry" and e.state_row() == before, rep)
        sim.count_delta = 0
        # 400
        sim.status_override = 400
        r, rep = e.poll(sim)
        check("D: HTTP 400 -> falha sem avancar cursor (classe pause)",
              rep.get("ok") == "0" and rep.get("error") == "http_400" and rep.get("class") == "pause" and e.state_row() == before, rep)
        # 403
        sim.status_override = 403
        r, rep = e.poll(sim)
        check("D: HTTP 403 -> http_403 pause, cursor parado",
              rep.get("error") == "http_403" and rep.get("class") == "pause" and e.state_row() == before, rep)
        # 500
        sim.status_override = 500
        with sim.lock:
            sim.requests.clear()
        r, rep = e.poll(sim)
        check("D: HTTP 500 -> http_5xx retry, cursor parado",
              rep.get("error") == "http_5xx" and rep.get("class") == "retry" and e.state_row() == before, rep)
        sim.status_override = None
        # token recusado (401)
        good_tok = e.token
        bad_tok = "tok_inbox_prova-outro_123"
        e.set_token(bad_tok)
        with sim.lock:
            sim.requests.clear()
        r, rep = e.poll(sim)
        check("D: token recusado -> http_401 pause, cursor parado, token nao aparece na saida",
              rep.get("error") == "http_401" and rep.get("class") == "pause" and e.state_row() == before
              and bad_tok not in r.stdout and good_tok not in r.stdout, (rep, r.stdout[:200]))
        e.set_token(good_tok)
        # servidor fora do ar
        dead = InboxServer(good_tok)
        dead_port = dead.port
        dead.stop()
        dead_url = f"http://127.0.0.1:{dead_port}/inbox"
        r = run_bin(e.poll_args(sim, extra=["--url", dead_url])[:0] + ["poll", "--db", e.db, "--root", e.root, "--channel", "alpha",
                     "--url", dead_url, "--base", e.base, "--rules", e.rules, "--token-file", TOKEN,
                     "--tmp-base", e.tmp, "--max-poll-s", "1", "--max-body", "1048576", "--authenticator", "0"])
        rep = kv_line(r, "POLL ")
        check("D: servidor fora do ar -> falha retry sem avancar cursor",
              rep.get("ok") == "0" and rep.get("class") == "retry" and rep.get("error") in ("network", "temp_error", "timeout") and e.state_row() == before, rep)
        with sim.lock:
            sim.requests.clear()
        # lento -> timeout dentro do prazo
        sim.slow_s = 3.0
        t0 = time.monotonic()
        r, rep = e.poll(sim, max_poll_s=1)
        elapsed = time.monotonic() - t0
        check("D: servidor lento -> timeout no prazo curto (max_poll_s=1) sem avancar cursor",
              rep.get("error") == "timeout" and rep.get("class") == "retry" and e.state_row() == before and elapsed < 5.0, (rep, round(elapsed, 2)))
        sim.slow_s = 0.0
        # resposta grande
        sim.large_bytes = 100000
        r, rep = e.poll(sim, max_body=1024)
        check("D: resposta acima do limite -> too_large retry sem avancar cursor",
              rep.get("error") == "too_large" and rep.get("class") == "retry" and e.state_row() == before and len(r.stdout) < 4000, (rep, len(r.stdout)))
        sim.large_bytes = 0
        # corpo 200 que nao e JSON valido
        sim.raw_body = b"{nao-e-json"
        r, rep = e.poll(sim)
        check("D: JSON invalido no corpo 200 -> bad_response retry sem avancar cursor",
              rep.get("ok") == "0" and rep.get("error") == "bad_response" and rep.get("class") == "retry" and e.state_row() == before, rep)
        sim.raw_body = None
        # volta ao normal: processa resposta valida pendente
        with sim.lock:
            sim.lines.append(msg_line(answer_payload("rd1", "alpha", "code-d1", "approve")))
        r, rep = e.poll(sim)
        check("D: apos falhas o proximo poll normal processa e fecha o pedido",
              rep.get("ok") == "1" and rep.get("confirmed") == "1" and len(e.srv.applied) == 1 and e.state_row()[0] == 3, rep)
    finally:
        e.stop()


def scenario_recreate():
    p("=== E. arquivo recriado/limpo/truncado e ancora trocada ===")
    e = Env("e_recreate")
    sim = e.ensure_sim()
    try:
        e.add_request("re1", {"alpha": "code-e1"}, deliver_channels=["alpha"])
        r, rep = e.poll(sim)
        # 3 linhas iniciais
        with sim.lock:
            sim.lines = [
                msg_line({"type": "outro"}),
                msg_line(answer_payload("re1", "alpha", "code-e1", "approve")),
                msg_line({"type": "outro"}),
            ]
        r, rep = e.poll(sim)
        check("E: processa 3 linhas e confirma re1", rep.get("confirmed") == "1" and e.state_row()[0] == 3 and e.srv.applied_counts.get("re1") == 1, (rep, e.state_row()))
        # count diminuiu (arquivo limpo): 1 linha nova com pedido re2
        e.add_request("re2", {"alpha": "code-e2"}, deliver_channels=["alpha"])
        with sim.lock:
            sim.lines = [msg_line(answer_payload("re2", "alpha", "code-e2", "deny"))]
            sim.requests.clear()
        r, rep = e.poll(sim)
        check("E: count diminuiu -> rele desde o inicio (since=0), processa nova linha",
              rep.get("reread") == "1" and rep.get("confirmed") == "1" and e.srv.applied_counts.get("re2") == 1
              and "0" in sim.requests and e.state_row()[0] == 1, (rep, sim.requests, e.state_row()))
        # mesmo count, ultima linha mudou: ancora divergente -> rele desde 0
        e.add_request("re3", {"alpha": "code-e3"}, deliver_channels=["alpha"])
        with sim.lock:
            sim.lines = [
                msg_line({"type": "outro"}),
                msg_line(answer_payload("re3", "alpha", "code-e3", "approve")),
            ]
            sim.requests.clear()
        r, rep = e.poll(sim)
        check("E: mesma contagem com ultima linha trocada -> ancora divergente, rele since=0",
              rep.get("reread") == "1" and rep.get("confirmed") == "1" and e.srv.applied_counts.get("re3") == 1
              and sim.requests[-1] == "0" and e.state_row()[0] == 2, (rep, sim.requests, e.state_row()))
        # reexecucao do arquivo recriado com as mesmas linhas nao gera segunda decisao
        with sim.lock:
            sim.lines = list(sim.lines)
        q_exec(e.db, "UPDATE inbox_state SET curso=0, ultimo_indice=-1, ancora='' WHERE canal='alpha'")
        r, rep = e.poll(sim)
        check("E: reler arquivo recriado com resposta ja decidida nao duplica decisao",
              e.srv.applied_counts.get("re3") == 1 and e.srv.applied_counts.get("re2") == 1, (rep, e.srv.applied_counts))
        # arquivo vazio: count 0 -> estado zerado valido
        e.add_request("re4", {"alpha": "code-e4"}, deliver_channels=["alpha"])
        with sim.lock:
            sim.lines = []
        r, rep = e.poll(sim)
        st = e.state_row()
        check("E: arquivo esvaziado (count 0) zera cursor/ancora validos", rep.get("ok") == "1" and st[0] == 0 and st[1] == -1 and st[2] == "", (rep, st))
    finally:
        e.stop()


def scenario_refs_ttl():
    p("=== F. ref/code desconhecido, expirado, usado, ref trocada e TOTP no inbox ===")
    e = Env("f_refs")
    sim = e.ensure_sim()
    try:
        e.add_request("rf1", {"alpha": "code-f1"}, deliver_channels=["alpha"])
        past = int(time.time() * 1000) - 10000
        e.add_request("rf_exp", {"alpha": "code-exp"}, deliver_channels=["alpha"], expires_ms=past)
        e.add_request("rf_open", {"alpha": "code-open"}, deliver_channels=["alpha"])
        r, rep = e.poll(sim)  # first read
        lines = []
        # desconhecido
        lines.append(msg_line({"type": "t3.answer", "ref": "r_00000000", "code": "UNKNOWN", "decision": "approve"}))
        # outro type
        lines.append(msg_line({"type": "t3.outro", "ref": ref_for("alpha", "rf1"), "code": "code-f1", "decision": "approve"}))
        # decision invalida
        lines.append(msg_line({"type": "t3.answer", "ref": ref_for("alpha", "rf1"), "code": "code-f1", "decision": "talvez"}))
        # ref trocada (codigo valido, ref errada)
        lines.append(msg_line({"type": "t3.answer", "ref": "r_deadbeef", "code": "code-open", "decision": "approve"}))
        # ref expirada
        lines.append(msg_line({"type": "t3.answer", "ref": ref_for("alpha", "rf_exp"), "code": "code-exp", "decision": "approve"}))
        with sim.lock:
            sim.lines.extend(lines)
        r, rep = e.poll(sim)
        check("F: ref/code desconhecido, type/decision invalidos, ref trocada e ref expirada sao ignorados",
              len(e.srv.applied) == 0 and rep.get("ignored") == "5" and rep.get("answers") == "0"
              and q(e.db, "SELECT estado FROM requests WHERE id='rf1'")[0][0] == "aberto"
              and q(e.db, "SELECT estado FROM requests WHERE id='rf_open'")[0][0] == "aberto", (rep, e.srv.applied))
        # responde rf1 valido, depois tenta usar mesmo code de novo em linha nova -> usado ignorado
        with sim.lock:
            sim.lines.append(msg_line(answer_payload("rf1", "alpha", "code-f1", "approve")))
        r, rep = e.poll(sim)
        check("F: resposta valida confirma rf1", rep.get("confirmed") == "1" and e.srv.applied_counts.get("rf1") == 1, rep)
        with sim.lock:
            sim.lines.append(msg_line(answer_payload("rf1", "alpha", "code-f1", "deny")))
        r, rep = e.poll(sim)
        check("F: code usado em linha nova e ignorado sem segunda decisao",
              rep.get("ignored") == "1" and e.srv.applied_counts.get("rf1") == 1 and e.srv.applied_counts.get("rf_open", 0) == 0, (rep, e.srv.applied_counts))
        # TOTP pelo inbox: canal alpha com autenticador ligado e segredo cadastrado
        e2 = Env("f_totp")
        secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
        rr = run_bin(["enroll-totp", "--root", e2.root, "--channel", "alpha", "--secret", secret])
        if "ENROLL ok=1" not in rr.stdout:
            raise RuntimeError("enroll-totp " + rr.stdout)
        sim2 = e2.ensure_sim()
        try:
            e2.add_request("rt1", {"alpha": "code-t1"}, deliver_channels=["alpha"])
            r, rep = e2.poll(sim2, auth=True)
            check("F: TOTP inbox base inicializa", rep.get("initialized") == "1", rep)
            with sim2.lock:
                sim2.lines.append(msg_line(answer_payload("rt1", "alpha", "code-t1", "approve")))
            r, rep = e2.poll(sim2, auth=True)
            check("F: approve sem TOTP pelo inbox e recusado (TOTP_REQUIRED) e pedido fica aberto",
                  rep.get("confirmed") == "0" and rep.get("last_code") == "TOTP_REQUIRED" and len(e2.srv.applied) == 0
                  and q(e2.db, "SELECT estado FROM requests WHERE id='rt1'")[0][0] == "aberto", (rep, e2.srv.applied))
            now = time.time()
            if 30 - (now % 30) < 2.0:
                time.sleep(30 - (now % 30) + 0.2)
            code = totp_code(secret, time.time())
            with sim2.lock:
                sim2.lines.append(msg_line(answer_payload("rt1", "alpha", "code-t1", "approve", totp=code)))
            r, rep = e2.poll(sim2, auth=True)
            check("F: approve com TOTP valido pelo inbox confirma",
                  rep.get("confirmed") == "1" and e2.srv.applied_counts.get("rt1") == 1
                  and q(e2.db, "SELECT estado FROM requests WHERE id='rt1'")[0][0] == "confirmado", (rep, e2.srv.applied))
        finally:
            e2.stop()
    finally:
        e.stop()


def scenario_loop():
    p("=== G. laco de polling respeita max_poll_s e nao consulta sem pedido ===")
    e = Env("g_loop")
    sim = e.ensure_sim()
    try:
        # sem pedido: 0 requisicoes
        args = e.poll_args(sim, max_poll_s=1) + ["--duration-ms", "450"]
        # troca comando poll por poll-loop
        args[0] = "poll-loop"
        r = run_bin(args, timeout=30)
        st = kv_line(r, "LOOP ")
        check("G: loop sem pedido nao faz nenhum trafego (fetches=0, 0 requisicoes)",
              st.get("fetches") == "0" and len(sim.requests) == 0, (st, sim.requests))
        # com pedido aberto entregue: consulta a cada ~max_poll_s
        e.add_request("rg1", {"alpha": "code-g1"}, deliver_channels=["alpha"])
        with sim.lock:
            sim.requests.clear()
        t0 = time.monotonic()
        r = run_bin(["poll-loop", "--db", e.db, "--root", e.root, "--channel", "alpha",
                     "--url", sim.url, "--base", e.base, "--rules", e.rules, "--token-file", TOKEN,
                     "--tmp-base", e.tmp, "--max-poll-s", "1", "--max-body", "1048576", "--authenticator", "0", "--duration-ms", "1400"], timeout=30)
        elapsed = time.monotonic() - t0
        st = kv_line(r, "LOOP ")
        check("G: loop com pedido consulta ~1x por max_poll_s=1 (2 fetches em 1,4 s)",
              st.get("fetches") in ("2", "3") and len(sim.requests) == int(st.get("fetches", "0")) and elapsed < 5.0,
              (st, len(sim.requests), round(elapsed, 2)))
        # apos primeira leitura (cursor=count) sem novas linhas, continua consultando enquanto pedido aberto
        check("G: primeira leitura no loop gravou estado", e.state_row() is not None)
    finally:
        e.stop()


def scenario_races():
    p("=== H. corridas: inbox x command_folder, decisao externa no T3 e queda no meio ===")
    e = Env("h_races")
    sim = e.ensure_sim()
    try:
        # primeiro leitura para estabelecer estado
        e.add_request("rh0", {"alpha": "code-h0"}, deliver_channels=["alpha"])
        r, rep = e.poll(sim)
        # fecha rh0 por fora para nao interferir
        run_bin(["external", "--db", e.db, "--request-id", "rh0", "--decision", "decline", "--rules", e.rules])

        def race_once(rid, beta_resp="deny", mode="poll-answer"):
            code_a = "code-" + rid
            code_b = "codeb-" + rid
            e.add_request(rid, {"alpha": code_a, "beta": code_b, "gamma": "codeg-" + rid}, deliver_channels=["alpha"])
            with sim.lock:
                sim.lines.append(msg_line(answer_payload(rid, "alpha", code_a, "approve")))
            args = ["race", "--db", e.db, "--root", e.root, "--channel", "alpha", "--url", sim.url,
                    "--base", e.base, "--rules", e.rules, "--token-file", TOKEN, "--tmp-base", e.tmp,
                    "--max-poll-s", "2", "--max-body", "1048576", "--authenticator", "0",
                    "--mode", mode, "--request-id", rid, "--beta-channel", "beta",
                    "--beta-response", beta_resp, "--beta-aid", "aid-b-" + rid,
                    "--beta-code", code_b, "--beta-ref", ref_for("beta", rid), "--external-decision", "decline"]
            r = run_bin(args, timeout=60)
            lines = [ln for ln in r.stdout.splitlines() if ln.startswith("RACE_A ") or ln.startswith("RACE_B ")]
            d = {}
            for ln in lines:
                d[ln.split(" ", 1)[0]] = parse_kv(ln)
            return d

        ok_races = True
        det = ""
        for i in range(15):
            rid = f"race{i}"
            d = race_once(rid)
            a = d.get("RACE_A", {})
            b = d.get("RACE_B", {})
            applied = e.srv.applied_counts.get(rid, 0)
            # exatamente um vencedor confirmado (alpha confirma via poll; beta deny via direct)
            a_conf = a.get("confirmed") == "1"
            b_conf = b.get("outcome") == "confirmed"
            loser_ok = (a.get("already_decided") == "1" or b.get("outcome") == "already_decided")
            if not (applied == 1 and (a_conf != b_conf) and loser_ok):
                ok_races = False
                det += f"[{rid} applied={applied} A={a} B={b}]"
                break
            # request.resolved unico por canal: 1 fato e 1 linha por canal elegivel
            fid = "thread.input_resolved:" + rid
            nf = q(e.db, "SELECT count(*) FROM facts WHERE id=?", (fid,))[0][0]
            rows = q(e.db, "SELECT canal, count(*) FROM outbox WHERE fato_id=? GROUP BY canal ORDER BY canal", (fid,))
            if nf != 1 or sorted(c for c, _ in rows) != ["alpha", "beta", "gamma"] or any(n != 1 for _, n in rows):
                ok_races = False
                det += f"[{rid} fato={nf} outbox={rows}]"
                break
            req = q(e.db, "SELECT estado FROM requests WHERE id=?", (rid,))[0][0]
            if req != "confirmado":
                ok_races = False
                det += f"[{rid} estado={req}]"
                break
        check("H: 15 corridas inbox(alpha) x command_folder(beta) -> 1 decisao aplicada, 1 vencedor, perdedor already_decided, request.resolved unico por canal", ok_races, det)

        # decisao externa (evento thread.input_resolved simulado) x poll do inbox
        ok_ext = True
        det = ""
        for i in range(10):
            rid = f"ext{i}"
            d = race_once(rid, mode="poll-external")
            a = d.get("RACE_A", {})
            b = d.get("RACE_B", {})
            applied = e.srv.applied_counts.get(rid, 0)
            fid = "thread.input_resolved:" + rid
            nf = q(e.db, "SELECT count(*) FROM facts WHERE id=?", (fid,))[0][0]
            rows = q(e.db, "SELECT canal, count(*) FROM outbox WHERE fato_id=? GROUP BY canal ORDER BY canal", (fid,))
            req = q(e.db, "SELECT estado, origem_final, decisao_final FROM requests WHERE id=?", (rid,))[0]
            if not (applied <= 1 and nf == 1 and sorted(c for c, _ in rows) == ["alpha", "beta", "gamma"]
                    and all(n == 1 for _, n in rows) and req[0] in ("confirmado", "ja_decidido")):
                ok_ext = False
                det += f"[{rid} applied={applied} A={a} B={b} req={req} fato={nf} outbox={rows}]"
                break
            if applied == 0 and not (req[0] == "ja_decidido" and req[1] == "external" and a.get("already_decided") == "1"):
                ok_ext = False
                det += f"[{rid} externo sem aplicacao mas poll nao viu already_decided: {a} {req}]"
                break
        check("H: 10 corridas poll x thread.input_resolved externo -> no maximo 1 decisao aplicada e aviso unico por canal", ok_ext, det)

        # decisao externa ja resolvida no T3 (app decidiu antes): answer nao aplica nada
        rid = "appdec"
        e.add_request(rid, {"alpha": "code-app", "beta": "codeb-app", "gamma": "codeg-app"}, deliver_channels=["alpha"])
        e.srv.requests[rid]["status"] = "resolved"
        e.srv.requests[rid]["decision"] = "decline"
        with sim.lock:
            sim.lines.append(msg_line(answer_payload(rid, "alpha", "code-app", "approve")))
        r, rep = e.poll(sim)
        req = q(e.db, "SELECT estado, origem_final, decisao_final FROM requests WHERE id=?", (rid,))[0]
        check("H: pedido ja decidido no T3 (app) -> poll registra already_decided/external sem aplicar nada",
              e.srv.applied_counts.get(rid, 0) == 0 and req[0] == "ja_decidido" and req[1] == "external"
              and req[2] == "decline" and rep.get("already_decided") == "1", (rep, req))

        # queda no meio do lote: mata o processo poll depois de aplicar a 1a resposta no T3
        rid1, rid2 = "crash1", "crash2"
        e.add_request(rid1, {"alpha": "code-cr1"}, deliver_channels=["alpha"])
        e.add_request(rid2, {"alpha": "code-cr2"}, deliver_channels=["alpha"])
        with sim.lock:
            sim.lines.append(msg_line(answer_payload(rid1, "alpha", "code-cr1", "approve")))
            sim.lines.append(msg_line(answer_payload(rid2, "alpha", "code-cr2", "approve")))
        proc = subprocess.Popen([BIN] + e.poll_args(sim), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def kill_now():
            try:
                subprocess.run([sys.executable, KILL_PY, str(proc.pid)], capture_output=True, timeout=10)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

        def hook_dispatch(req, cmd):
            if req["id"] == rid1:
                return "kill_after_apply"
            return None

        e.srv.hooks["dispatch"] = hook_dispatch
        e.srv.hooks["kill_now"] = kill_now
        try:
            out, err = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            kill_now()
            out, err = proc.communicate()
        e.srv.hooks.pop("dispatch", None)
        e.srv.hooks.pop("kill_now", None)
        applied1 = e.srv.applied_counts.get(rid1, 0)
        st_crash = e.state_row()
        # reexecuta o poll: reprocessa o mesmo lote (cursor nao foi gravado)
        r, rep = e.poll(sim)
        check("H: queda apos aplicar a 1a resposta nao gera segunda decisao no reprocessamento",
              applied1 == 1 and e.srv.applied_counts.get(rid1, 0) == 1 and e.srv.applied_counts.get(rid2, 0) == 1
              and st_crash is not None and e.state_row()[0] == st_crash[0] + 2, (applied1, e.srv.applied_counts, st_crash, e.state_row(), rep))
        # resposta repetida do proprio poll (mesma linha) tambem nao duplica decisao
        q_exec(e.db, "UPDATE inbox_state SET curso=0, ultimo_indice=-1, ancora='' WHERE canal='alpha'")
        r, rep = e.poll(sim)
        check("H: reprocessar arquivo inteiro apos queda mantem exatamente uma aplicacao por pedido",
              e.srv.applied_counts.get(rid1, 0) == 1 and e.srv.applied_counts.get(rid2, 0) == 1, (e.srv.applied_counts, rep))
    finally:
        e.srv.hooks.pop("dispatch", None)
        e.srv.hooks.pop("kill_now", None)
        e.stop()


def main():
    global BIN, WORK, TOKEN, KILL_PY
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--kill-py", default="")
    a = ap.parse_args()
    BIN = a.bin
    WORK = a.work
    KILL_PY = a.kill_py
    os.makedirs(os.path.join(WORK, "secrets"), exist_ok=True)
    TOKEN = os.path.join(WORK, "secrets", "token-arb.txt")
    with open(TOKEN, "w", encoding="utf-8") as f:
        f.write("tok-inbox-arb-0001\n")
    scenario_unit()
    scenario_idle()
    scenario_basic()
    scenario_failures()
    scenario_recreate()
    scenario_refs_ttl()
    scenario_loop()
    scenario_races()
    p(f"INBOX_FIM pass={PASS} fail={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
