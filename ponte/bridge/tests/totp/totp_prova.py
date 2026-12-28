#!/usr/bin/env python3
"""Provas do modulo totp + amarracao com o arbitro (Blood 0.0.23)."""
import argparse
import base64
import hashlib
import hmac
import os
import re
import shutil
import struct
import subprocess
import sys
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(AQUI, "testes"))
import fake_t3  # noqa: E402

BIN = ""
WORK = ""
TOKEN = ""
PASS = 0
FAIL = 0
NOTOK = []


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


def run(args, timeout=60):
    return subprocess.run([BIN] + args, capture_output=True, text=True, timeout=timeout)


def parse_kv(line):
    out = {}
    for part in line.strip().split(" "):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k] = v
    return out


def last_line(r, prefix):
    for ln in reversed(r.stdout.splitlines()):
        if ln.startswith(prefix):
            return ln
    return ""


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
            if k < chars:
                out.append(alpha[(val >> (35 - 5 * k)) & 31])
            else:
                out.append("=")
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
        v = alpha.index(ch)
        val = (val << 5) | v
        bits += 5
        if bits >= 8:
            bits -= 8
            out.append((val >> bits) & 0xFF)
    return bytes(out)


def totp_code(secret_bytes, ts, digits=6):
    step = int(ts) // 30
    msg = struct.pack(">Q", step)
    mac = hmac.new(secret_bytes, msg, hashlib.sha1).digest()
    off = mac[19] & 0x0F
    val = struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF
    return str(val % (10 ** digits)).zfill(digits)


def ref_for(channel, rid):
    return "r_" + hashlib.sha256(("ref:" + channel + ":" + rid).encode()).hexdigest()[:8]


def q(db, sql, params=()):
    import sqlite3
    con = sqlite3.connect(db, timeout=10)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


class Env:
    def __init__(self, name, channels="alpha:all,beta:important,gamma:important", secret=None, channel="alpha"):
        self.dir = os.path.join(WORK, name)
        os.makedirs(self.dir)
        r = run(["prep-dir", self.dir])
        if r.returncode != 0:
            raise RuntimeError("prep-dir " + r.stdout + r.stderr)
        sec = os.path.join(self.dir, "secrets")
        r = run(["prep-dir", sec])
        if r.returncode != 0:
            raise RuntimeError("prep-dir secrets " + r.stdout)
        self.root = self.dir
        self.db = os.path.join(self.dir, "ponte.sqlite")
        r = run(["create-db", "--db", self.db, "--channels", "alpha,beta,gamma"])
        if "CREATE ok=1" not in r.stdout:
            raise RuntimeError("create-db " + r.stdout + r.stderr)
        if secret is not None:
            r = run(["enroll-with", "--root", self.root, "--channel", channel, "--secret", secret])
            if "ENROLL ok=1" not in r.stdout:
                raise RuntimeError("enroll " + r.stdout + r.stderr)
        self.srv = fake_t3.FakeT3(0)
        self.base = f"http://127.0.0.1:{self.srv.port}"
        self.rules = channels

    def add_req(self, rid, thread=None):
        thread = thread or ("th-" + rid)
        item = {"type": "approval_request", "requestId": rid, "prompt": "Aprovar comando"}
        self.srv.add_request(rid, thread, title="Projeto " + rid, provider_kind="command", item=item)
        expires = int(time.time() * 1000) + 600000
        r = run(["seed-request", "--db", self.db, "--rid", rid, "--thread", thread,
                 "--expires-ms", str(expires), "--ref", f"alpha:{rid}-code-{thread}"])
        if "SEED ok=1" not in r.stdout:
            raise RuntimeError("seed " + r.stdout + r.stderr)

    def seed_ref(self, rid, channel_code):
        expires = int(time.time() * 1000) + 600000
        r = run(["seed-request", "--db", self.db, "--rid", rid, "--thread", "th-" + rid,
                 "--expires-ms", str(expires), "--ref", f"alpha:{channel_code}"])
        if "SEED ok=1" not in r.stdout:
            raise RuntimeError("seed " + r.stdout + r.stderr)

    def answer(self, rid, channel, response, aid, code, totp=None, ref=None, auth=True):
        args = ["answer", "--db", self.db, "--base", self.base, "--rules", self.rules,
                "--root", self.root, "--channel", channel, "--request-id", rid,
                "--response", response, "--answer-id", aid, "--token-file", TOKEN]
        if code is not None:
            args += ["--code", code]
        if ref is not None:
            args += ["--ref", ref]
        if totp is not None:
            args += ["--totp", totp]
        if not auth:
            args.append("--no-auth")
        r = run(args, timeout=60)
        line = last_line(r, "RESULT ")
        return r, parse_kv(line)

    def state(self, channel="alpha"):
        r = run(["state", "--db", self.db, "--channel", channel])
        return parse_kv(last_line(r, "STATE "))

    def stop(self):
        self.srv.stop()


def current_step_and_code(secret_b32):
    # evita virada de passo no meio do caso
    now = time.time()
    rem = 30 - (now % 30)
    if rem < 3.0:
        time.sleep(rem + 0.2)
        now = time.time()
    return int(now) // 30, totp_code(b32_decode(secret_b32), now)


def secao_unit():
    p("=== A. vetores RFC 2202/4226/6238, base32 e janela ===")
    r = run(["unit"])
    lines = r.stdout.splitlines()
    check("A: unit rc=0 e terminou", r.returncode == 0 and "UNIT_FIM" in lines, r.stdout[-200:])
    kv = {}
    for ln in lines:
        parts = ln.split(" ")
        if parts[0] in ("SHA1",):
            kv["SHA1 " + parts[1]] = parts[2]
        elif parts[0] == "HMAC":
            kv["HMAC " + parts[1]] = parts[2]
        elif parts[0] in ("B32", "B32_RT"):
            kv[parts[0] + " " + parts[1]] = parts[2] if len(parts) > 2 else ""
        elif parts[0] in ("B32_RT_ERR", "B32_NOPAD", "B32_NOPAD_ERR"):
            kv[parts[0]] = parts[-1]
        elif parts[0] == "B32_BAD":
            kv["B32_BAD " + parts[1]] = " ".join(parts[2:])
        elif parts[0] == "HOTP":
            kv["HOTP " + parts[1]] = parts[2]
        elif parts[0] == "TOTP":
            kv["TOTP " + parts[1]] = parts[2]
        elif parts[0] == "WIN":
            kv["WIN " + parts[1]] = " ".join(parts[2:])
        elif parts[0] in ("CTEQ", "SEC_SHORT", "SEC_BAD", "SEC_GOOD", "SEC_GEN"):
            kv[parts[0]] = " ".join(parts[1:])
    # SHA1 (FIPS 180-4)
    check("A: SHA1 vazio", kv.get("SHA1 empty") == "da39a3ee5e6b4b0d3255bfef95601890afd80709", kv.get("SHA1 empty"))
    check("A: SHA1 abc", kv.get("SHA1 abc") == "a9993e364706816aba3e25717850c26c9cd0d89d", kv.get("SHA1 abc"))
    h1000 = hashlib.sha1(b"a" * 1000).hexdigest()
    check("A: SHA1 1000a", kv.get("SHA1 1000a") == h1000, kv.get("SHA1 1000a"))
    # RFC 2202 HMAC-SHA1
    rfc2202 = {
        "1": "b617318655057264e28bc0b6fb378c8ef146be00",
        "2": "effcdf6ae5eb2fa2d27416d5f184df9c259a7c79",
        "3": "125d7342b9ac11cd91a39af48aa17b4f63f175d3",
        "4": "4c9007f4026250c6bc8414f9bf50c86c2d7235da",
        "5": "4c1a03424b55e07fe7f27be1d58bb9324a9a5a04",
        "6": "aa4ae5e15272d00e95705637ce8a3b55ed402112",
        "7": "e8e99d0f45237d786d6bbaa7965c7808bbff1a91",
    }
    okh = all(kv.get("HMAC " + k) == v for k, v in rfc2202.items())
    check("A: HMAC-SHA1 vetores RFC 2202 (casos 1..7)", okh, {k: kv.get("HMAC " + k) for k in rfc2202})
    # base32 RFC 4648
    b32exp = {"0": "", "1": "MY======", "2": "MZXQ====", "3": "MZXW6===", "4": "MZXW6YQ=", "5": "MZXW6YTB", "6": "MZXW6YTBOI======"}
    b32txt = {"0": "<empty>", "1": "f", "2": "fo", "3": "foo", "4": "foob", "5": "fooba", "6": "foobar"}
    okb = all(kv.get("B32 " + k) == v and kv.get("B32_RT " + k) == b32txt[k] for k, v in b32exp.items())
    check("A: base32 RFC 4648 ida e volta (7 vetores)", okb, {k: (kv.get("B32 " + k), kv.get("B32_RT " + k)) for k in b32exp})
    check("A: base32 sem padding aceito", kv.get("B32_NOPAD") == "foo", kv.get("B32_NOPAD"))
    bad_ok = (kv.get("B32_BAD 0") == "err invalid_base32" and kv.get("B32_BAD 1") == "err invalid_base32"
              and kv.get("B32_BAD 2") == "err invalid_base32" and kv.get("B32_BAD 3") == "err invalid_base32"
              and kv.get("B32_BAD 4") == "err invalid_base32")
    check("A: base32 recusa minuscula/invalido/padding errado", bad_ok, {i: kv.get("B32_BAD " + str(i)) for i in range(5)})
    # HOTP RFC 4226
    hotp_exp = ["755224", "287082", "359152", "969429", "338314", "254676", "287922", "162583", "399871", "520489"]
    okhotp = all(kv.get("HOTP " + str(i)) == hotp_exp[i] for i in range(10))
    check("A: HOTP RFC 4226 contadores 0..9", okhotp, [kv.get("HOTP " + str(i)) for i in range(10)])
    # TOTP RFC 6238 (6 digitos = ultimos 6 do vetor 8 digitos)
    totp_exp = ["287082", "081804", "050471", "005924", "279037", "353130"]
    okt = all(kv.get("TOTP " + str(i)) == totp_exp[i] for i in range(6))
    check("A: TOTP RFC 6238 (SHA1, 6 digitos, 6 instantes)", okt, [kv.get("TOTP " + str(i)) for i in range(6)])
    check("A: janela +-1 aceita vizinhos e recusa passo distante",
          kv.get("WIN prev") == "true" and kv.get("WIN next") == "true" and kv.get("WIN far") == "false"
          and kv.get("WIN cur0") == "true" and kv.get("WIN prev0") == "false", kv)
    check("A: codigo errado/formato invalido recusado",
          kv.get("WIN wrong") == "false" and kv.get("WIN badshape") == "false" and kv.get("WIN alpha") == "false", kv)
    check("A: comparacao em tempo constante", kv.get("CTEQ") == "true false false", kv.get("CTEQ"))
    check("A: segredo curto recusado", kv.get("SEC_SHORT") == "err short_secret", kv.get("SEC_SHORT"))
    check("A: segredo base32 invalido recusado", kv.get("SEC_BAD") == "err invalid_base32", kv.get("SEC_BAD"))
    check("A: segredo valido normalizado e geracao 20 bytes", kv.get("SEC_GOOD") == "true" and kv.get("SEC_GEN") == "true", (kv.get("SEC_GOOD"), kv.get("SEC_GEN")))


def secao_enroll():
    p("=== B. cadastro local (secrets/<id>.totp) ===")
    d = os.path.join(WORK, "enroll")
    os.makedirs(d)
    r = run(["prep-dir", d])
    sec = os.path.join(d, "secrets")
    r = run(["prep-dir", sec])
    raw = bytes(((i * 7 + 3) % 256) for i in range(20))
    secret_b32 = b32_encode(raw)
    r = run(["enroll-with", "--root", d, "--channel", "alpha", "--secret", secret_b32])
    check("B: enroll-with aceita segredo base32 de 20 bytes", r.returncode == 0 and "ENROLL ok=1" in r.stdout, r.stdout + r.stderr)
    path = os.path.join(sec, "alpha.totp")
    check("B: arquivo secrets/alpha.totp existe com base32 + newline", os.path.isfile(path) and open(path, "rb").read() == (secret_b32 + "\n").encode(), open(path, "rb").read()[:60] if os.path.isfile(path) else "ausente")
    if os.name != "nt":
        check("B: arquivo 0600 no POSIX", (os.stat(path).st_mode & 0o777) == 0o600, oct(os.stat(path).st_mode & 0o777))
    r = run(["load", "--root", d, "--channel", "alpha"])
    check("B: load le o segredo cadastrado", "LOAD present=1" in r.stdout, r.stdout)
    r = run(["status", "--root", d, "--channel", "alpha", "--authenticator", "1"])
    check("B: status enrolled sem aviso", "STATUS state=enrolled warning=none" in r.stdout, r.stdout)
    r = run(["status", "--root", d, "--channel", "beta", "--authenticator", "1"])
    check("B: status missing com aviso TOTP_NOT_ENROLLED para autenticador ligado", "STATUS state=missing warning=TOTP_NOT_ENROLLED" in r.stdout, r.stdout)
    r = run(["status", "--root", d, "--channel", "beta", "--authenticator", "0"])
    check("B: status missing sem aviso para autenticador desligado", "STATUS state=missing warning=none" in r.stdout, r.stdout)
    r = run(["load", "--root", d, "--channel", "beta"])
    check("B: load de canal sem cadastro devolve present=0", "LOAD present=0" in r.stdout, r.stdout)
    r = run(["enroll-with", "--root", d, "--channel", "gamma", "--secret", "MY======"])
    check("B: enroll recusa segredo curto e nao cria arquivo", r.returncode != 0 and "short_secret" in r.stdout and not os.path.exists(os.path.join(sec, "gamma.totp")), r.stdout)
    r = run(["enroll-with", "--root", d, "--channel", "gamma", "--secret", "!!!!"])
    check("B: enroll recusa base32 invalido", r.returncode != 0 and "invalid_base32" in r.stdout, r.stdout)
    r = run(["enroll-random", "--root", d, "--channel", "beta"])
    okr = r.returncode == 0 and "ENROLL ok=1" in r.stdout and os.path.isfile(os.path.join(sec, "beta.totp"))
    gen = open(os.path.join(sec, "beta.totp"), "r").read() if okr else ""
    check("B: enroll-random gera segredo base32 valido de 20 bytes", okr and gen.endswith("\n") and len(b32_decode(gen)) == 20 and not any(c.islower() for c in gen), gen[:20])
    # segredo invalido gravado no arquivo -> status invalid
    badpath = os.path.join(sec, "delta.totp")
    with open(badpath, "w", encoding="utf-8") as f:
        f.write("nao-e-base32!\n")
    r = run(["status", "--root", d, "--channel", "delta", "--authenticator", "1"])
    check("B: arquivo de segredo invalido detectado como invalid", "STATUS state=invalid warning=TOTP_NOT_ENROLLED" in r.stdout, r.stdout)


def secao_flow():
    p("=== C. fluxo com arbitro: TOTP obrigatorio, uso unico, reinicio e negar ===")
    secret = b32_encode(bytes(((i * 5 + 1) % 256) for i in range(20)))
    e = Env("c_flow", secret=secret)
    e.add_req("r1")
    try:
        ref1 = ref_for("alpha", "r1")
        # sem totp
        r, res = e.answer("r1", "alpha", "approve", "a1-notp", "r1-code-th-r1", totp=None, ref=ref1)
        check("C: approve sem TOTP -> TOTP_REQUIRED sem envio e pedido aberto",
              res.get("outcome") == "failed" and res.get("code") == "TOTP_REQUIRED" and len(e.srv.dispatch_attempts) == 0
              and q(e.db, "SELECT estado FROM requests WHERE id='r1'")[0][0] == "aberto", res)
        step, code = current_step_and_code(secret)
        # codigo valido mas sem ref/code do pedido: nao pode aprovar nem consumir/gastar falha
        r, res = e.answer("r1", "alpha", "approve", "a1-nocode", None, totp=code, ref=ref1)
        check("C: approve com TOTP valido sem ref/code -> USAGE sem envio",
              res.get("outcome") == "failed" and res.get("code") == "USAGE" and len(e.srv.dispatch_attempts) == 0, res)
        st0 = e.state()
        check("C: tentativa sem ref/code nao altera estado TOTP", st0.get("last") in ("-1", None) and st0.get("falhas") in ("0", None), st0)
        wrong = "000000" if code != "000000" else "111111"
        r, res = e.answer("r1", "alpha", "approve", "a1-wrong", "r1-code-th-r1", totp=wrong, ref=ref1)
        check("C: TOTP errado -> TOTP_INVALID sem envio", res.get("outcome") == "failed" and res.get("code") == "TOTP_INVALID" and len(e.srv.dispatch_attempts) == 0, res)
        st = e.state()
        check("C: tentativa errada persiste falhas=1 sem passo usado", st.get("falhas") == "1" and st.get("last") == "-1", st)
        step, code = current_step_and_code(secret)
        r, res = e.answer("r1", "alpha", "approve", "a1-ok", "r1-code-th-r1", totp=code, ref=ref1)
        check("C: TOTP valido aprova e confirma", res.get("outcome") == "confirmed" and res.get("answered") == "1" and len(e.srv.applied) == 1 and e.srv.applied[0][0] == "r1" and e.srv.applied[0][1] == "accept", (res, e.srv.applied))
        st = e.state()
        check("C: sucesso grava passo usado e zera falhas", st.get("last") == str(step) and st.get("falhas") == "0", st)
        # mesmo codigo em outro pedido -> TOTP_REUSED
        e.add_req("r2")
        ref2 = ref_for("alpha", "r2")
        step2, code2 = current_step_and_code(secret)
        # usa o codigo do passo atual se ainda for o mesmo; se virou o passo, recria o cenario
        if step2 != step:
            code2 = code
        r, res = e.answer("r2", "alpha", "approve", "a2-reuse", "r2-code-th-r2", totp=code, ref=ref2)
        check("C: mesmo codigo TOTP em outro pedido -> TOTP_REUSED sem envio",
              res.get("outcome") == "failed" and res.get("code") == "TOTP_REUSED" and len(e.srv.applied) == 1
              and q(e.db, "SELECT estado FROM requests WHERE id='r2'")[0][0] == "aberto", res)
        st = e.state()
        check("C: codigo repetido conta falha", st.get("falhas") == "1" and st.get("last") == str(step), st)
        # reinicio: processo novo ve o estado persistido e recusa o mesmo codigo
        r, res = e.answer("r2", "alpha", "approve", "a2-reuse2", "r2-code-th-r2", totp=code, ref=ref2)
        check("C: apos reinicio (novo processo) o codigo repetido continua recusado",
              res.get("code") in ("TOTP_REUSED", "TOTP_INVALID") and len(e.srv.applied) == 1, res)
        # negar sem codigo passa
        e.add_req("r3")
        ref3 = ref_for("alpha", "r3")
        r, res = e.answer("r3", "alpha", "deny", "a3-deny", "r3-code-th-r3", totp=None, ref=ref3)
        check("C: negar nao exige TOTP e aplica decline", res.get("outcome") == "confirmed" and res.get("decision") == "decline"
              and len(e.srv.applied) == 2 and e.srv.applied[1][0] == "r3" and e.srv.applied[1][1] == "decline", (res, e.srv.applied))
    finally:
        e.stop()
    # concorrencia no mesmo canal com o MESMO codigo TOTP e dois pedidos: so um aprova
    e3 = Env("c_same_code", secret=secret)
    try:
        e3.add_req("rq1")
        e3.add_req("rq2")
        step3, code3 = current_step_and_code(secret)
        r = run(["race", "--db", e3.db, "--base", e3.base, "--rules", e3.rules, "--root", e3.root,
                 "--channel", "alpha", "--rid1", "rq1", "--rid2", "rq2",
                 "--code1", "rq1-code-th-rq1", "--code2", "rq2-code-th-rq2",
                 "--ref1", ref_for("alpha", "rq1"), "--ref2", ref_for("alpha", "rq2"),
                 "--totp", code3, "--token-file", TOKEN])
        rl = [parse_kv(ln) for ln in r.stdout.splitlines() if ln.startswith("RACE ")]
        outcomes = sorted(x.get("outcome", "") for x in rl)
        codes = sorted(x.get("code", "") for x in rl)
        check("C: mesmo codigo TOTP em disputa simultanea no mesmo canal -> 1 confirmed e 1 TOTP_REUSED",
              len(rl) == 2 and outcomes == ["confirmed", "failed"] and codes == ["-", "TOTP_REUSED"]
              and len(e3.srv.applied) == 1 and len(e3.srv.dispatch_attempts) == 1, (rl, e3.srv.applied))
        open_cnt = q(e3.db, "SELECT count(*) FROM requests WHERE estado='aberto'")[0][0]
        check("C: perdedor da disputa TOTP continua aberto e sem segunda aplicacao", open_cnt == 1 and len(e3.srv.applied) == 1, open_cnt)
    finally:
        e3.stop()


def secao_lock():
    p("=== D. bloqueio por tentativas, negar ainda passa, desbloqueio ===")
    secret = b32_encode(bytes(((i * 11 + 2) % 256) for i in range(20)))
    e = Env("d_lock", secret=secret)
    e.add_req("rl")
    try:
        ref = ref_for("alpha", "rl")
        step, code = current_step_and_code(secret)
        wrong = "000000" if code != "000000" else "111111"
        codes = []
        for i in range(5):
            r, res = e.answer("rl", "alpha", "approve", f"al-{i}", "rl-code-th-rl", totp=wrong, ref=ref)
            codes.append(res.get("code"))
        check("D: 4 primeiras erradas -> TOTP_INVALID; 5a -> TOTP_LOCKED",
              codes[:4] == ["TOTP_INVALID"] * 4 and codes[4] == "TOTP_LOCKED" and len(e.srv.dispatch_attempts) == 0, codes)
        st = e.state()
        bloq = int(st.get("bloqueado_ate", "0"))
        check("D: bloqueio persiste com horario e falhas", bloq > 0 and st.get("falhas") == "5" and st.get("last") == "-1", st)
        # codigo valido ainda bloqueado
        r, res = e.answer("rl", "alpha", "approve", "al-ok-blocked", "rl-code-th-rl", totp=code, ref=ref)
        check("D: codigo valido durante bloqueio -> TOTP_LOCKED sem envio", res.get("code") == "TOTP_LOCKED" and len(e.srv.dispatch_attempts) == 0, res)
        # negar continua permitido
        r, res = e.answer("rl", "alpha", "deny", "al-deny", "rl-code-th-rl", totp=None, ref=ref)
        check("D: negar segue permitido durante bloqueio", res.get("outcome") == "confirmed" and res.get("decision") == "decline"
              and len(e.srv.applied) == 1 and e.srv.applied[0][1] == "decline", (res, e.srv.applied))
        # desbloqueio apos o prazo (estado do store com relogio injetado)
        r = run(["fail", "--db", e.db, "--channel", "alpha", "--now", str(bloq - 1)])
        d1 = parse_kv(last_line(r, "FAIL "))
        check("D: antes do prazo o store continua locked", d1.get("outcome") == "locked" and d1.get("bloqueado_ate") == st.get("bloqueado_ate"), d1)
        r = run(["fail", "--db", e.db, "--channel", "alpha", "--now", str(bloq + 1)])
        d2 = parse_kv(last_line(r, "FAIL "))
        check("D: apos o prazo desbloqueia e nova falha comeca contagem",
              d2.get("outcome") == "counted" and d2.get("falhas") == "1" and d2.get("bloqueado") == "false" and d2.get("bloqueado_ate") == "0", d2)
        st2 = e.state()
        check("D: estado desbloqueado gravado", int(st2.get("bloqueado_ate", "1")) == 0 and st2.get("falhas") == "1", st2)
    finally:
        e.stop()


def secao_policy():
    p("=== E. authenticator=false e canal true sem cadastro ===")
    # authenticator desligado: aprova sem TOTP e sem cadastro
    e = Env("e_off", secret=None)
    e.add_req("ro")
    try:
        ref = ref_for("alpha", "ro")
        r, res = e.answer("ro", "alpha", "approve", "ao-1", "ro-code-th-ro", totp=None, ref=ref, auth=False)
        check("E: authenticator=false aprova sem codigo", res.get("outcome") == "confirmed" and res.get("answered") == "1"
              and len(e.srv.applied) == 1 and e.srv.applied[0][1] == "accept", (res, e.srv.applied))
        st = e.state()
        check("E: authenticator=false nao grava passo TOTP", st.get("last") in ("-1", None), st)
    finally:
        e.stop()
    # authenticator ligado sem cadastro: nao aprova, so nega
    e2 = Env("e_noenroll", secret=None)
    e2.add_req("rn")
    try:
        ref = ref_for("alpha", "rn")
        r, res = e2.answer("rn", "alpha", "approve", "an-1", "rn-code-th-rn", totp="123456", ref=ref, auth=True)
        check("E: true sem cadastro -> TOTP_NOT_ENROLLED e nenhum envio", res.get("outcome") == "failed" and res.get("code") == "TOTP_NOT_ENROLLED"
              and len(e2.srv.dispatch_attempts) == 0, res)
        r, res = e2.answer("rn", "alpha", "deny", "an-2", "rn-code-th-rn", totp=None, ref=ref, auth=True)
        check("E: true sem cadastro ainda nega", res.get("outcome") == "confirmed" and res.get("decision") == "decline"
              and len(e2.srv.applied) == 1 and e2.srv.applied[0][1] == "decline", (res, e2.srv.applied))
    finally:
        e2.stop()


def main():
    global BIN, WORK, TOKEN
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--work", required=True)
    a = ap.parse_args()
    BIN = a.bin
    WORK = a.work
    os.makedirs(os.path.join(WORK, "secrets"), exist_ok=True)
    TOKEN = os.path.join(WORK, "secrets", "token-arb.txt")
    with open(TOKEN, "w", encoding="utf-8") as f:
        f.write("tok-totp-prova-0001\n")
    secao_unit()
    secao_enroll()
    secao_flow()
    secao_lock()
    secao_policy()
    p(f"TOTP_FIM pass={PASS} fail={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
