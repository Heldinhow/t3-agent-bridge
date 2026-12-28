#!/usr/bin/env python3
"""Provas do modulo protocol: envelope, respostas, registro duravel e pasta."""
import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
COMUM_APP = os.path.join(AQUI, "..", "..", "app", "comum.py")
spec = importlib.util.spec_from_file_location("protocol_app_comum", COMUM_APP)
ac = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ac)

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
                           extra=["--pending-result", '[{"request_id":"rq1","ref":"r_12345678","code":"ABCD2345"}]'])
    c.check("parse.pending_lista",
            isinstance(resp, dict) and resp.get("ok") is True and isinstance(resp.get("result"), list)
            and resp["result"][0].get("ref") == "r_12345678" and resp["result"][0].get("code") == "ABCD2345",
            str(resp))

    # tipos conhecidos ainda sem implementacao
    for kind, body in (
        ("answer", '{"id":"a1","type":"t3.answer","ref":"r_12345678","code":"ABCD2345","decision":"approve","user_approved":true}'),
        ("start", '{"id":"st1","type":"t3.start","project":"p1","message":"oi"}'),
        ("send", '{"id":"sd1","type":"t3.send","thread":"t1","message":"oi"}'),
    ):
        resp, meta, r = handle(body, base)
        c.check(f"parse.{kind}_unsupported",
                isinstance(resp, dict) and resp.get("ok") is False and resp.get("error", {}).get("code") == "unsupported_command"
                and resp.get("id") == ("a1" if kind == "answer" else ("st1" if kind == "start" else "sd1")),
                str(resp))

    # respostas de erro: envelope exato, sem campos do pedido
    raw = '{"id":"ax","type":"t3.answer","ref":"r_12345678","code":"ABCD2345","decision":"approve","user_approved":true}'
    resp, meta, r = handle(raw, base)
    c.check("response.error_shape",
            isinstance(resp, dict) and set(resp.keys()) == {"id", "ok", "error"}
            and set(resp["error"].keys()) == {"code", "message"} and "ABCD2345" not in json.dumps(resp)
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
        ("answer_no_ref", '{"id":"x1","type":"t3.answer","code":"ABCD2345","decision":"approve","user_approved":true}'),
        ("answer_no_code", '{"id":"x1","type":"t3.answer","ref":"r_12345678","decision":"approve","user_approved":true}'),
        ("answer_both", '{"id":"x1","type":"t3.answer","ref":"r_1","code":"C1","decision":"approve","user_approved":true,"text":"oi"}'),
        ("answer_text_totp", '{"id":"x1","type":"t3.answer","ref":"r_1","code":"C1","text":"oi","totp":"123456"}'),
        ("answer_no_mode", '{"id":"x1","type":"t3.answer","ref":"r_1","code":"C1"}'),
        ("answer_dec_bad", '{"id":"x1","type":"t3.answer","ref":"r_1","code":"C1","decision":"talvez","user_approved":true}'),
        ("answer_no_ua", '{"id":"x1","type":"t3.answer","ref":"r_1","code":"C1","decision":"approve"}'),
        ("answer_ua_false", '{"id":"x1","type":"t3.answer","ref":"r_1","code":"C1","decision":"approve","user_approved":false}'),
        ("answer_ua_type", '{"id":"x1","type":"t3.answer","ref":"r_1","code":"C1","decision":"approve","user_approved":"true"}'),
        ("answer_totp_num", '{"id":"x1","type":"t3.answer","ref":"r_1","code":"C1","decision":"approve","user_approved":true,"totp":123456}'),
        ("answer_text_blank", '{"id":"x1","type":"t3.answer","ref":"r_1","code":"C1","text":"   "}'),
        ("answer_text_dash", '{"id":"x1","type":"t3.answer","ref":"r_1","code":"C1","text":" -x"}'),
        ("answer_text_long", json.dumps({"id": "x1", "type": "t3.answer", "ref": "r_1", "code": "C1", "text": "x" * 4001})),
        ("answer_ref_empty", '{"id":"x1","type":"t3.answer","ref":"","code":"C1","text":"oi"}'),
        ("answer_code_ctrl", '{"id":"x1","type":"t3.answer","ref":"r_1","code":"C1\\u0000","text":"oi"}'),
    ]
    for nome, raw in ans_bad:
        resp, meta, r = handle(raw, base, extra=["--answer"])
        c.check(f"parse.{nome}",
                isinstance(resp, dict) and resp.get("ok") is False and resp.get("error", {}).get("code") == "invalid_request",
                str(resp))
    # answers validas passam a validacao (executam como fake)
    ans_ok = [
        '{"id":"ok1","type":"t3.answer","ref":"r_1","code":"C1","decision":"approve","user_approved":true}',
        '{"id":"ok2","type":"t3.answer","ref":"r_1","code":"C1","decision":"deny","user_approved":true,"totp":"123456"}',
        '{"id":"ok3","type":"t3.answer","ref":"r_1","code":"C1","text":"resposta livre"}',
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

    raw1 = '{"id":"j1","type":"t3.answer","ref":"r_secret","code":"SUPERSECRETCODE","decision":"approve","user_approved":true,"totp":"654321"}'
    extras = ["--answer", "--marker", marker, "--reply-result", '{"answered":true,"n":1}']
    resp1, meta1, r = handle(raw1, base, channel="alpha", extra=extras)
    c.check("journal.primeira_execucao",
            isinstance(resp1, dict) and resp1.get("ok") is True and resp1.get("result") == {"answered": True, "n": 1}
            and mlines() == 1, f"resp={resp1} m={mlines()} out={r.stdout or ''}")

    resp2, meta2, r = handle(raw1, base, channel="alpha", extra=extras)
    c.check("journal.mesmo_id_mesmo_conteudo_replay",
            isinstance(resp2, dict) and resp2 == resp1 and mlines() == 1,
            f"resp2={resp2} m={mlines()}")

    raw_diff = '{"id":"j1","type":"t3.answer","ref":"r_secret","code":"SUPERSECRETCODE","decision":"deny","user_approved":true}'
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
    proibidos = [b"SUPERSECRETCODE", b"654321", b"r_secret", raw1.encode()]
    c.check("journal.sem_segredo_no_registro",
            all(x not in blob for x in proibidos) and b'"id":"j1"' in blob and b'"type":"t3.answer"' in blob,
            blob[:300].decode("utf-8", "replace"))

    # registro de texto livre tambem nao guarda o texto
    raw_txt = '{"id":"jt","type":"t3.answer","ref":"r_t","code":"C","text":"TEXTOSECRETO123"}'
    resp_t, _, _ = handle(raw_txt, base, channel="alpha", extra=["--answer", "--marker", marker, "--reply-result", '{"answered":true}'])
    rec_t = open(os.path.join(base, "alpha", "jt.json"), "rb").read()
    c.check("journal.texto_livre_nao_gravado",
            isinstance(resp_t, dict) and resp_t.get("ok") is True and b"TEXTOSECRETO123" not in rec_t, rec_t[:200])

    # concorrencia: primeiro segura o lock, demais recebem in_progress
    race_raw = '{"id":"race1","type":"t3.answer","ref":"r_race","code":"RACECODE","text":"disputa"}'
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
    kill_raw = '{"id":"kill1","type":"t3.answer","ref":"r_k","code":"KILLCODE","text":"queda"}'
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
    hold2_raw = '{"id":"hold2","type":"t3.answer","ref":"r_h","code":"C","text":"primeiro"}'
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
    return c.fim()


if __name__ == "__main__":
    sys.exit(main())
