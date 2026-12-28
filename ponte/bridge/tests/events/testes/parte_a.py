#!/usr/bin/env python3
"""Parte A: unidade — titulos (spec + Unicode hostil), textos, niveis, payload canonico; acréscimos do store."""
import argparse
import datetime
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c


TITLES = {
    "ascii": "Relatório de vendas",
    "double_quotes": "A 'x' B",
    "curly_quotes2": "'oi'",
    "guillemets": "(oi)",
    "controls": "abcd",
    "bidi": "abc",
    "zero_width": "abcde",
    "variation_tags": "abc",
    "spaces": "a b c",
    "nbsp_ideographic": "a b",
    "only_ws_ctrl": None,
    "empty": None,
    "trim_after_80": "a" * 79,
    "trunc80": "a" * 80,
    "trunc_utf8": "é" * 80,
    "emoji_zwj": "a\U0001F468\U0001F469b",
    "newline_mid": "x y",
    "quote_at_80": "a" * 78 + "'b",
    "cjk": "日本語のタイトル",
    "private_use": "ab",
    "exact80": "b" * 40 + " " + "c" * 39,
}

# Catalogos independentes (mesmos textos da spec 5.2 em pt-BR; en equivalente).
TEXTS = {
    ("pt-BR", "run.completed", "title"): '"Implantação" concluído.',
    ("pt-BR", "run.completed", "generic"): "Uma thread foi concluída.",
    ("en", "run.completed", "title"): '"Implantação" completed.',
    ("en", "run.completed", "generic"): "A thread completed.",
    ("pt-BR", "run.failed", "title"): '"Implantação" falhou.',
    ("pt-BR", "run.failed", "generic"): "Uma thread falhou.",
    ("en", "run.failed", "title"): '"Implantação" failed.',
    ("en", "run.failed", "generic"): "A thread failed.",
    ("pt-BR", "run.cancelled", "title"): '"Implantação" foi cancelada.',
    ("pt-BR", "run.cancelled", "generic"): "Uma thread foi cancelada.",
    ("en", "run.cancelled", "title"): '"Implantação" was cancelled.',
    ("en", "run.cancelled", "generic"): "A thread was cancelled.",
    ("pt-BR", "request.opened", "question_title"): '"Implantação" tem uma pergunta para você.',
    ("pt-BR", "request.opened", "question_generic"): "Uma thread tem uma pergunta para você.",
    ("en", "request.opened", "question_title"): '"Implantação" has a question for you.',
    ("en", "request.opened", "question_generic"): "A thread has a question for you.",
    ("pt-BR", "request.opened", "approval_title"): '"Implantação" espera sua aprovação.',
    ("pt-BR", "request.opened", "approval_generic"): "Uma thread espera sua aprovação.",
    ("en", "request.opened", "approval_title"): '"Implantação" is waiting for your approval.',
    ("en", "request.opened", "approval_generic"): "A thread is waiting for your approval.",
    ("pt-BR", "request.opened", "unknown_title"): '"Implantação" está aguardando uma resposta sua.',
    ("en", "request.opened", "unknown_generic"): "A thread is waiting for an answer from you.",
    ("pt-BR", "request.resolved", "title"): '"Implantação" não espera mais uma resposta.',
    ("pt-BR", "request.resolved", "generic"): "Uma thread não espera mais uma resposta.",
    ("en", "request.resolved", "title"): '"Implantação" no longer waits for an answer.',
    ("en", "request.resolved", "generic"): "A thread no longer waits for an answer.",
    ("pt-BR", "bridge.alert", "unreachable"): "A ponte não consegue falar com o T3.",
    ("pt-BR", "bridge.alert", "token_refused"): "O T3 recusou o token da ponte. Renove o login.",
    ("pt-BR", "bridge.alert", "insufficient_scope"): "O token da ponte não tem permissão suficiente no T3.",
    ("pt-BR", "bridge.alert", "protocol_incompatible"): "A ponte e o T3 falam protocolos incompatíveis.",
    ("pt-BR", "bridge.alert", "recovered"): "A ponte voltou a falar com o T3.",
    ("pt-BR", "bridge.alert", "other"): "A ponte precisa de atenção.",
    ("en", "bridge.alert", "unreachable"): "The bridge cannot reach T3.",
    ("en", "bridge.alert", "token_refused"): "T3 refused the bridge token. Renew the login.",
    ("en", "bridge.alert", "insufficient_scope"): "The bridge token lacks permission in T3.",
    ("en", "bridge.alert", "protocol_incompatible"): "The bridge and T3 speak incompatible protocols.",
    ("en", "bridge.alert", "recovered"): "The bridge can talk to T3 again.",
    ("en", "bridge.alert", "other"): "The bridge needs attention.",
}

LEVELS = {
    "run.completed": {"all": 1, "important": 0, "requests": 0},
    "run.failed": {"all": 1, "important": 1, "requests": 0},
    "run.cancelled": {"all": 1, "important": 0, "requests": 0},
    "request.opened": {"all": 1, "important": 1, "requests": 1},
    "request.resolved": {"all": 1, "important": 1, "requests": 1},
    "bridge.alert": {"all": 1, "important": 1, "requests": 1},
}


def iso(ms):
    dt = datetime.datetime.fromtimestamp(ms / 1000.0, tz=datetime.timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}Z"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    a = ap.parse_args()
    cont = c.Contador("A")
    work = os.path.abspath(os.path.join(a.work, "a"))
    os.makedirs(work, exist_ok=True)
    r = c.rodar([c.BIN, "unit"], timeout=30)
    out = r.stdout or ""
    lines = out.splitlines()
    cont.check("A: unit rc=0 e terminou", r.returncode == 0 and "UNIT_FIM" in lines, c.texto(r)[:200])

    # ---- titulos ----
    got = {}
    for ln in lines:
        if ln.startswith("TITLE "):
            resto = ln[6:]
            label = resto.split(" ", 1)[0]
            if resto.endswith(" NONE"):
                got[label] = None
            elif " [" in resto and resto.endswith("]"):
                got[label] = resto[resto.index(" [") + 2:-1]
    for k, v in TITLES.items():
        cont.check(f"A: titulo {k}", got.get(k, "<ausente>") == v, f"got={got.get(k)!r} esperado={v!r}")
    cont.check("A: todos os titulos presentes", len(got) == len(TITLES), f"{len(got)}/{len(TITLES)}")

    # ---- textos ----
    txt_got = {}
    for ln in lines:
        if ln.startswith("TEXT "):
            m = ln[5:].split(" ", 3)
            if len(m) == 4 and m[3].startswith("[") and m[3].endswith("]"):
                txt_got[(m[0], m[1], m[2])] = m[3][1:-1]
    for k, v in TEXTS.items():
        cont.check(f"A: texto {'/'.join(k)}", txt_got.get(k, "<ausente>") == v, f"got={txt_got.get(k)!r} esperado={v!r}")
    cont.check("A: todos os textos presentes", len(txt_got) == len(TEXTS), f"{len(txt_got)}/{len(TEXTS)}")

    # ---- niveis ----
    lv_got = {}
    for ln in lines:
        if ln.startswith("LEVEL "):
            _, tag, lv, ok = ln.split(" ")
            lv_got[(tag, lv)] = int(ok)
    esperado_lv = {(t, l): v for t, d in LEVELS.items() for l, v in d.items()}
    cont.check("A: matriz de niveis evento por evento com 3 canais", lv_got == esperado_lv,
               f"dif={[(k, lv_got.get(k), v) for k, v in esperado_lv.items() if lv_got.get(k) != v][:8]}")

    # ---- payloads ----
    pls = []
    for ln in lines:
        if ln.startswith("PAYLOAD "):
            _, tag, kind, js = ln.split(" ", 3)
            pls.append((tag, kind, js))
    cont.check("A: 9 payloads emitidos", len(pls) == 9, str(len(pls)))
    ok_all = True
    detalhe = ""
    for tag, kind, js in pls:
        fak = {"run.completed": "thread.run_settled:run-SECRET-42",
               "run.failed": "thread.run_settled:run-SECRET-43",
               "run.cancelled": "thread.run_settled:run-SECRET-44"}.get(tag)
        if tag == "request.opened":
            fak = {"question": "thread.needs_input:req-SECRET-77", "approval": "thread.needs_input:req-SECRET-78",
                   "unknown": "thread.waiting:thread-SECRET-9:run-SECRET-50"}[kind]
        if tag == "request.resolved":
            fak = "thread.input_resolved:req-SECRET-77" if kind == "approval" else "thread.input_resolved:req-SECRET-79"
        if tag == "bridge.alert":
            fak = "bridge.alert:unreachable:1"
        ok, why, obj = c.verificar_payload(js, fak, tag)
        if not ok:
            ok_all = False
            detalhe += f"[{tag}/{kind}: {why}] "
            continue
        for proibido in ("SECRET", "thread-", "run-", "req-", "thread.run_", "thread.needs_", "thread.input_"):
            if proibido in js:
                ok_all = False
                detalhe += f"[{tag}: vazou {proibido}] "
        # texto coerente com o idioma e o tipo
        if tag == "run.completed" and obj["text"] != "\"Título 'limpo'\" concluído.":
            ok_all = False
            detalhe += f"[{tag}: texto={obj['text']!r}] "
        if tag == "run.cancelled" and obj["text"] != "Uma thread foi cancelada.":
            ok_all = False
            detalhe += f"[{tag}: texto={obj['text']!r}] "
        if tag == "request.resolved" and kind == "unknown" and obj["thread"]["title"] is not None:
            ok_all = False
            detalhe += "[resolved sem titulo deveria ser null] "
        if tag == "bridge.alert" and obj["thread"]["title"] is not None:
            ok_all = False
            detalhe += "[alerta com titulo] "
    cont.check("A: payload canonico valido, id=sha256(fact_id), sem ids internos", ok_all, detalhe[:400])

    # id determinista: mesmo fact_id -> mesmo id
    ids = {}
    for ln in lines:
        if ln.startswith("PAYLOAD "):
            _, tag, kind, js = ln.split(" ", 3)
            o = json.loads(js)
            ids.setdefault(o["id"], 0)
            ids[o["id"]] += 1
    cont.check("A: ids de payload distintos e estaveis", len(ids) == 9, f"{len(ids)}")

    # ---- helpers ----
    help_got = {}
    for ln in lines:
        if ln.startswith("HELP "):
            k, v = ln[5:].split("=", 1)
            help_got[k] = v
    esperados = {
        "outcome_completed": "run.completed", "outcome_failed": "run.failed", "outcome_cancelled": "run.cancelled",
        "outcome_interrupted": "run.cancelled", "outcome_other": "none",
        "kind_user_input": "question", "kind_approval": "approval", "kind_command": "approval",
        "kind_mcp": "approval", "kind_question": "question", "kind_other": "unknown",
        "id_hash": hashlib.sha256(b"abc").hexdigest(),
        "iso_0": "1970-01-01T00:00:00.000Z",
        "iso_1": iso(1766841600123),
        "iso_leap": "2000-02-29T00:00:00.000Z",
    }
    difs = {k: (help_got.get(k), v) for k, v in esperados.items() if help_got.get(k) != v}
    cont.check("A: helpers de identidade/tempo/kind", not difs, str(difs)[:300])

    # ---- acrescimos do store (get_cursor, has_fact, fato silencioso) ----
    root = os.path.join(work, "store_add")
    c.preparar_raiz(root)
    dbp = c.init_db(root, "alpha:important,beta:all,gamma:requests")
    rs = c.rodar([c.BIN, "store-additions", "--root", c.winpath(root), "--db", "ponte.sqlite"], timeout=20)
    snap = c.snapshot(dbp)
    cont.check("A: store get_cursor/has_fact/fato silencioso",
               rs.returncode == 0 and "before=none has_before=0 rec=new has_after=1 cursor_after=some:c1" in (rs.stdout or ""),
               c.texto(rs)[:200])
    cont.check("A: fato silencioso grava fato e cursor sem fila nos canais",
               snap["facts"] == [("fact.empty", "run.completed")] and snap["outbox"] == [] and snap["cursors"].get("stream.x") == "c1",
               f"facts={snap['facts']} outbox={len(snap['outbox'])} cursors={snap['cursors']}")

    print(f"a_titulos={len(TITLES)} a_textos={len(TEXTS)} a_niveis={len(esperado_lv)} a_payloads={len(pls)}", flush=True)
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
