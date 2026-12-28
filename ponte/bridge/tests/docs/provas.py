#!/usr/bin/env python3
"""Provas da documentacao: blocos JSON no parser real, links, ancoras, paridade EN/PT,
regra do nome antigo e exemplos curl/PowerShell contra uma ponte temporaria com T3 falso."""
import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
BRIDGE = os.path.abspath(os.path.join(AQUI, "..", ".."))
REPO = os.path.abspath(os.path.join(BRIDGE, "..", ".."))
WIN = os.name == "nt"
PY = sys.executable

CFG_BIN = ""
PROTO_BIN = ""
API_BIN = ""
APP_BIN = ""
WORK = ""
SECRETS = []

COMMAND_TYPES = {"t3.status", "t3.pending", "t3.answer", "t3.start", "t3.send"}

ERROR_CODES = """unauthorized forbidden_host forbidden_origin not_found method_not_allowed
unsupported_media_type payload_too_large too_many_commands shutting_down invalid_json
invalid_request unsupported_command id_conflict in_progress interrupted journal_error
no_token token_rejected token_scope transport_error t3_protocol_error invalid_t3_address
server_rejected command_failed t3_unreachable t3_timeout t3_cancelled t3_server_starting
t3_protocol_incompatible t3_response_too_large t3_malformed_response t3_not_found
t3_tool_error t3_invalid_base t3_invalid_argument ref_not_found ref_ambiguous ref_used
ref_expired request_not_found request_not_pending already_decided request_failed
not_answerable details_unavailable multi_question answer_not_a_choice
decision_not_offered invalid_answer invalid_approval_response invalid_request_id usage
user_approval_required channel_inactive unknown_channel totp_required totp_invalid
totp_reused totp_locked totp_not_enrolled home_missing t3cli_refused t3cli_not_found
t3cli_timeout t3cli_cancelled t3cli_failed t3cli_bad_output store_error store_missing
store_corrupt store_schema store_exists store_invalid store_busy store_full store_io""".split()

DOC_PAIRS = [
    ("README.md", "README.pt-BR.md"),
    ("docs/en/installation.md", "docs/pt-BR/installation.md"),
    ("docs/en/configuration.md", "docs/pt-BR/configuration.md"),
    ("docs/en/commands.md", "docs/pt-BR/commands.md"),
    ("docs/en/webhooks.md", "docs/pt-BR/webhooks.md"),
    ("docs/en/operations.md", "docs/pt-BR/operations.md"),
    ("docs/en/development.md", "docs/pt-BR/development.md"),
]

DOC_FILES = []
for a, b in DOC_PAIRS:
    DOC_FILES += [a, b]
DOC_FILES += [
    "AGENT_SETUP_PROMPT.md",
    "GLOSSARY.md",
    "docs/adr/0001-one-json-command-protocol-over-http-api-or-command-folder.md",
    "ponte/instalacao/README.md",
    "ponte/bridge/README.md",
]

ALLOWED_LEGACY_FILES = {
    "GLOSSARY.md",
    "docs/adr/0001-one-json-command-protocol-over-http-api-or-command-folder.md",
}
MIGRATION_HEADINGS = {
    "docs/en/operations.md": "## Migration note",
    "docs/pt-BR/operations.md": "## Nota de migração",
}


class C:
    def __init__(self):
        self.ok = 0
        self.fal = 0
        self.skip = 0

    def check(self, label, cond, detalhe=""):
        if cond:
            print(f"CHECK OK docs: {label}", flush=True)
            self.ok += 1
        else:
            print(f"CHECK FALHOU docs: {label}" + (f" | {detalhe}" if detalhe else ""), flush=True)
            self.fal += 1
        return bool(cond)

    def skipped(self, label, detalhe=""):
        print(f"CHECK SKIP docs: {label}" + (f" | {detalhe}" if detalhe else ""), flush=True)
        self.skip += 1

    def fim(self):
        print(f"RESUMO docs check_ok={self.ok} check_falhou={self.fal} check_pulado={self.skip}", flush=True)
        if self.fal == 0:
            print("RESULTADO GERAL: TODOS OS CHECKS PASSARAM", flush=True)
            return 0
        print("RESULTADO GERAL: HA FALHAS", flush=True)
        return 1


def plain(p):
    return p.replace("\\", "/")


def ler(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def rodar(args, timeout=60, env=None):
    kw = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
              encoding="utf-8", errors="replace", timeout=timeout)
    if env is not None:
        kw["env"] = env
    return subprocess.run(args, **kw)


def _carregar(nome, caminho):
    spec = importlib.util.spec_from_file_location(nome, caminho)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[nome] = mod
    spec.loader.exec_module(mod)
    return mod


def linhas_fora_de_codigo(text):
    """Percorre linhas marcando se estao dentro de bloco cercado (3+ crases ou tis)."""
    out = []
    fence = None
    for line in text.splitlines():
        m = re.match(r"^\s*(`{3,}|~{3,})", line)
        if m:
            tok = m.group(1)
            if fence is None:
                fence = tok[0]
                out.append((False, line))
                continue
            if tok[0] == fence and len(tok) >= 3 and line.strip() == tok:
                fence = None
                out.append((False, line))
                continue
        out.append((fence is None, line))
    return out


def headings(text):
    out = []
    for fora, line in linhas_fora_de_codigo(text):
        if not fora:
            continue
        m = re.match(r"^(#{1,6})\s+(.*?)\s*$", line)
        if m:
            out.append((len(m.group(1)), m.group(2)))
    return out


def slug(text):
    s = text.strip().lower()
    s = re.sub(r"`([^`]*)`", r"\1", s)
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"[^\w\s-]", "", s, flags=re.UNICODE)
    s = re.sub(r"\s+", "-", s)
    return s


def anchors_doc(path):
    out = set()
    conta = {}
    for _, title in headings(ler(path)):
        base = slug(title)
        n = conta.get(base, 0)
        conta[base] = n + 1
        out.add(base if n == 0 else f"{base}-{n}")
    return out


def json_blocks(text):
    """Extrai blocos ```json mesmo dentro de cerca externa de 4 crases."""
    return re.findall(r"(?ms)^```json[ \t]*\r?\n(.*?)^```[ \t]*\r?$", text)


def static_json_checks(c):
    total_configs = 0
    total_commands = 0
    for rel in DOC_FILES:
        path = os.path.join(REPO, rel)
        if not os.path.isfile(path):
            continue
        text = ler(path)
        for idx, raw in enumerate(json_blocks(text)):
            label = f"{rel}#{idx}"
            try:
                obj = json.loads(raw)
            except Exception as e:
                c.check("json.valido_" + label, False, str(e))
                continue
            c.check("json.valido_" + label, True)
            if isinstance(obj, dict) and "version" in obj and "channels" in obj:
                total_configs += 1
                ok, detail = validar_config(raw, f"cfg-{total_configs}")
                c.check("config.carrega_" + label, ok, detail)
            elif (isinstance(obj, dict) and isinstance(obj.get("id"), str)
                  and obj.get("type") in COMMAND_TYPES):
                total_commands += 1
                ok, detail = validar_comando(raw, label)
                c.check("comando.parse_" + label, ok, detail)
    # config.example.json tambem carrega no parser real
    ex = os.path.join(REPO, "ponte", "instalacao", "config.example.json")
    ok, detail = validar_config(ler(ex), "config-example")
    c.check("config.example.carrega", ok, detail)
    c.check("json.tem_configs", total_configs >= 5, f"configs={total_configs}")
    c.check("json.tem_comandos", total_commands >= 7, f"comandos={total_commands}")


def validar_config(raw, tag):
    base = os.path.join(WORK, "configs", tag)
    shutil.rmtree(base, ignore_errors=True)
    os.makedirs(base, exist_ok=True)
    root = os.path.join(base, "root")
    src = os.path.join(base, "src.json")
    with open(src, "w", encoding="utf-8", newline="\n") as f:
        f.write(raw)
    r = rodar([PROTO_BIN, "prepare-dir", plain(root)], timeout=30)
    if r.returncode != 0 or not (r.stdout or "").startswith("OK:"):
        return False, "prepare-dir: " + (r.stdout or "") + (r.stderr or "")
    r = rodar([PROTO_BIN, "write-secret", plain(root), "config.json", plain(src)], timeout=30)
    if r.returncode != 0 or "OK" not in (r.stdout or ""):
        return False, "write-secret: " + (r.stdout or "") + (r.stderr or "")
    r = rodar([CFG_BIN, "config-load", plain(root)], timeout=30)
    if r.returncode != 0 or (r.stdout or "").strip() != "OK":
        return False, "config-load: " + (r.stdout or "") + (r.stderr or "")
    d = rodar([CFG_BIN, "config-display", plain(root)], timeout=30)
    if d.returncode != 0:
        return False, "config-display: " + (d.stdout or "") + (d.stderr or "")
    try:
        disp = json.loads(d.stdout)
    except Exception as e:
        return False, "config-display JSON: " + str(e)
    if disp.get("version") != 2 or not isinstance(disp.get("channels"), list):
        return False, "display inesperado: " + str(disp)[:160]
    return True, ""


def validar_comando(raw, label):
    base = os.path.join(WORK, "commands")
    os.makedirs(base, exist_ok=True)
    path = os.path.join(base, re.sub(r"[^A-Za-z0-9_.-]", "_", label) + ".json")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(raw)
    r = rodar([PROTO_BIN, "parse-meta", plain(path)], timeout=30)
    out = (r.stdout or "").strip()
    if r.returncode != 0 or not out.startswith("META "):
        return False, f"rc={r.returncode} out={out[:200]!r} err={(r.stderr or '')[:200]!r}"
    obj = json.loads(raw)
    parts = out.split()
    if len(parts) < 4 or parts[1] != obj.get("id") or parts[2] != obj.get("type"):
        return False, "META inesperado: " + out[:200]
    return True, ""


def check_links(c):
    broken = []
    total = 0
    md_re = re.compile(r"\[([^\]]+)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
    for rel in DOC_FILES:
        path = os.path.join(REPO, rel)
        if not os.path.isfile(path):
            broken.append((rel, path, "arquivo ausente"))
            continue
        text = ler(path)
        for fora, line in linhas_fora_de_codigo(text):
            if not fora:
                continue
            for m in md_re.finditer(line):
                target = m.group(2).strip().strip("<>")
                if target.startswith(("http://", "https://", "mailto:")):
                    continue
                total += 1
                if "#" in target:
                    tpath, frag = target.split("#", 1)
                else:
                    tpath, frag = target, ""
                if tpath == "":
                    dest = path
                else:
                    dest = os.path.normpath(os.path.join(os.path.dirname(path), tpath))
                if not os.path.exists(dest):
                    broken.append((rel, target, "destino inexistente"))
                    continue
                if frag and os.path.isfile(dest) and dest.endswith(".md"):
                    if frag not in anchors_doc(dest):
                        broken.append((rel, target, "ancora inexistente"))
    c.check("links.relativos_e_ancoras", len(broken) == 0, f"total={total} quebrados={broken[:5]}")


def check_parity(c):
    bad = []
    for a, b in DOC_PAIRS:
        ha = [(lvl, t) for lvl, t in headings(ler(os.path.join(REPO, a)))]
        hb = [(lvl, t) for lvl, t in headings(ler(os.path.join(REPO, b)))]
        la = [x[0] for x in ha]
        lb = [x[0] for x in hb]
        fa = len(re.findall(r"(?m)^\s*```", ler(os.path.join(REPO, a))))
        fb = len(re.findall(r"(?m)^\s*```", ler(os.path.join(REPO, b))))
        if la != lb or fa != fb:
            bad.append((a, b, la, lb, fa, fb))
        c.check(f"paridade.{a}", la == lb and fa == fb, f"niveis={la}/{lb} cercas={fa}/{fb}")
    c.check("paridade.todos_os_pares", len(bad) == 0, str(bad[:2]))
    for rel in ("docs/en/commands.md", "docs/pt-BR/commands.md"):
        txt = ler(os.path.join(REPO, rel))
        faltando = [code for code in ERROR_CODES if f"`{code}`" not in txt]
        c.check("erros.todos_documentados." + rel, len(faltando) == 0, str(faltando[:8]))


def check_answer_semantics(c):
    casos = [
        ("docs/en/commands.md",
         "A valid ref that was already decided returns `already_decided`",
         "dispute"),
        ("docs/pt-BR/commands.md",
         "Um ref válido já decidido devolve `already_decided`",
         "disputa"),
    ]
    for rel, antigo, vocabulario in casos:
        txt = ler(os.path.join(REPO, rel))
        ok = (antigo not in txt and "ref_not_found" in txt
              and "already_decided" in txt and vocabulario in txt)
        c.check("doc.ref_fechado_devolve_ref_not_found." + rel, ok,
                "frase antiga ou explicacao de disputa ausente")


def check_legacy_word(c):
    """Falha se o nome antigo aparecer fora do glossario, ADR e da nota de migracao."""
    word = "mailbox"
    viol = []
    mig_ok = True
    for rel in DOC_FILES:
        path = os.path.join(REPO, rel)
        if not os.path.isfile(path):
            continue
        text = ler(path)
        if rel in ALLOWED_LEGACY_FILES:
            continue
        if rel in MIGRATION_HEADINGS:
            expected = MIGRATION_HEADINGS[rel]
            sec = "(preambulo)"
            sec_lines = []
            sections = []
            for line in text.splitlines():
                if line.startswith("## "):
                    if sec != "(preambulo)":
                        sections.append((sec, sec_lines))
                    sec = line.strip()
                    sec_lines = [line]
                else:
                    sec_lines.append(line)
            if sec != "(preambulo)":
                sections.append((sec, sec_lines))
            hits = []
            for heading, lines in sections:
                joined = "\n".join(lines)
                if word in joined.lower():
                    hits.append(heading)
                    if heading != expected:
                        viol.append((rel, "fora da nota de migracao", heading))
                    if len(lines) > 20:
                        viol.append((rel, "nota de migracao longa", len(lines)))
            if len(hits) != 1 or expected not in hits:
                mig_ok = False
                viol.append((rel, "nota de migracao ausente ou repetida", hits))
            c.check(f"legado.nota_unica.{rel}", len(hits) == 1 and expected in hits, str(hits))
        else:
            if word in text.lower():
                viol.append((rel, "ocorrencia nao permitida", ""))
    # config.example.json tambem nao pode citar o nome antigo
    ex = os.path.join(REPO, "ponte", "instalacao", "config.example.json")
    if word in ler(ex).lower():
        viol.append(("ponte/instalacao/config.example.json", "ocorrencia nao permitida", ""))
    c.check("legado.fora_dos_lugares_permitidos", len(viol) == 0, str(viol[:5]))
    c.check("legado.nota_migracao_ok", mig_ok, "")


def extrair_exemplos_http():
    blocos = []
    for rel in ("docs/en/commands.md", "docs/pt-BR/commands.md", "README.md", "README.pt-BR.md"):
        text = ler(os.path.join(REPO, rel))
        lines = text.splitlines()
        i = 0
        while i < len(lines):
            m = re.match(r"^\s*(`{3,}|~{3,})(.*)$", lines[i])
            if not m:
                i += 1
                continue
            fence = m.group(1)
            info = m.group(2).strip().lower()
            body = []
            j = i + 1
            while j < len(lines):
                mm = re.match(r"^\s*(`{3,}|~{3,})\s*$", lines[j])
                if mm and mm.group(1)[0] == fence[0] and len(mm.group(1)) >= len(fence):
                    break
                body.append(lines[j])
                j += 1
            script = "\n".join(body)
            if "/v1/commands" in script:
                shell = "powershell" if ("powershell" in info or "pwsh" in info) else "bash"
                blocos.append((rel, fence[0], shell, script))
            i = j + 1
    return blocos


def rodar_exemplos(c):
    prov_path = os.path.join(AQUI, "..", "http_api", "provas.py")
    hp = _carregar("docs_http_api_provas", prov_path)
    runtime_work = os.path.join(WORK, "runtime")
    hp.BIN = API_BIN
    hp.APP = APP_BIN
    hp.WORK = runtime_work
    blocos = extrair_exemplos_http()
    c.check("exemplos.http_encontrados", len(blocos) >= 12, f"blocos={len(blocos)}")
    if not blocos:
        return
    shell_ps = shutil.which("powershell") or shutil.which("pwsh")
    if not shell_ps:
        c.skipped("exemplos.powershell", "sem executavel PowerShell")
    bash_bin = shutil.which("bash") or shutil.which("sh")
    if not bash_bin:
        c.skipped("exemplos.curl", "sem bash/sh")
        return

    fake, mode, _marker = hp.criar_fake_t3cli("docs")
    hp.modo_cli(mode, stdout=json.dumps({"threadId": "thread-doc-1"}))
    sec_curl = "c" * 40 + "D1"
    sec_ps = "p" * 36 + "PS1"
    sec_readme = "r" * 36 + "R1"
    totp_curl_raw = bytes(((i * 5 + 1) % 256) for i in range(20))
    totp_ps_raw = bytes(((i * 9 + 7) % 256) for i in range(20))
    totp_readme_raw = bytes(((i * 13 + 3) % 256) for i in range(20))
    totp_curl = hp.b32_encode(totp_curl_raw)
    totp_ps = hp.b32_encode(totp_ps_raw)
    totp_readme = hp.b32_encode(totp_readme_raw)
    SECRETS.extend([sec_curl, sec_ps, sec_readme])
    canais = [
        {"id": "agent", "enabled": True, "level": "important", "authenticator": True,
         "input": {"adapter": "http_api"}},
        {"id": "agent-ps", "enabled": True, "level": "important", "authenticator": True,
         "input": {"adapter": "http_api"}},
        {"id": "agent-readme", "enabled": True, "level": "important", "authenticator": True,
         "input": {"adapter": "http_api"}},
    ]
    segredos = {
        "secrets/agent.input": sec_curl,
        "secrets/agent-ps.input": sec_ps,
        "secrets/agent-readme.input": sec_readme,
        "secrets/agent.totp": totp_curl + "\n",
        "secrets/agent-ps.totp": totp_ps + "\n",
        "secrets/agent-readme.totp": totp_readme + "\n",
    }
    env = hp.Env("docs", canais, segredos, cli_path=fake)
    info = {
        "agent": {"secret": sec_curl, "totp": totp_curl, "blocks": [], "codes": {}},
        "agent-ps": {"secret": sec_ps, "totp": totp_ps, "blocks": [], "codes": {}},
        "agent-readme": {"secret": sec_readme, "totp": totp_readme, "blocks": [], "codes": {}},
    }

    def canal_para(rel, shell):
        if rel in ("README.md", "README.pt-BR.md"):
            return "agent-readme"
        return "agent-ps" if shell == "powershell" else "agent"

    try:
        # semeia pedidos para cada id de t3.answer (aprovacao ou pergunta), por canal
        unicos = {}
        for rel, fence, shell, script in blocos:
            ch = canal_para(rel, shell)
            if shell == "powershell" and not shell_ps:
                continue
            mid = re.search(r'"id"\s*:\s*"([^"]+)"', script)
            mtype = re.search(r'"type"\s*:\s*"([^"]+)"', script)
            if not mid or not mtype:
                c.check("exemplos.formato_" + rel, False, script[:120])
                continue
            rid = mid.group(1)
            typ = mtype.group(1)
            if typ == "t3.answer":
                key = (ch, rid)
                if key not in unicos:
                    if '"decision"' in script:
                        hp.fake_approval(env.t3, rid, thread="th-" + rid)
                        hp.seed_request(env.sc["db"], rid, "th-" + rid, [ch])
                        unicos[key] = "approval"
                    elif '"text"' in script:
                        hp.fake_question(env.t3, rid, thread="th-" + rid)
                        hp.seed_request(env.sc["db"], rid, "th-" + rid, [ch])
                        unicos[key] = "question"
                    else:
                        c.check("exemplos.answer_campos_" + rid, False, script[:120])
                        continue
        # pedido extra para conferir a regra do id com TOTP errado
        hp.fake_approval(env.t3, "doc-wrong-1", thread="th-doc-wrong-1")
        hp.seed_request(env.sc["db"], "doc-wrong-1", "th-doc-wrong-1", ["agent"])
        ok, log = env.start()
        c.check("exemplos.daemon_sobe", ok, (log or "")[-300:])
        if not ok:
            return
        port = env.http_port

        def totp_para(ch, rid):
            info[ch]["codes"].setdefault((ch, rid), hp.fresh_time())
            ts = info[ch]["codes"][(ch, rid)]
            return hp.totp_code(info[ch]["totp"], ts)

        for rel, fence, shell, script in blocos:
            ch = canal_para(rel, shell)
            if shell == "powershell" and not shell_ps:
                continue
            mid = re.search(r'"id"\s*:\s*"([^"]+)"', script)
            rid = mid.group(1) if mid else ""
            s = script.replace("127.0.0.1:8173", f"127.0.0.1:{port}")
            s = s.replace("<API_SECRET>", info[ch]["secret"])
            if "<REF>" in s:
                s = s.replace("<REF>", hp.ref_for(ch, rid))
            if "<TOTP_CODE>" in s:
                s = s.replace("<TOTP_CODE>", totp_para(ch, rid))
            if "<ANSWER_TEXT>" in s:
                s = s.replace("<ANSWER_TEXT>", "blue")
            if re.search(r"<[A-Z_]+>", s):
                c.check("exemplos.placeholders_" + rid, False, str(re.findall(r"<[A-Z_]+>", s)))
                continue
            try:
                if shell == "bash":
                    r = rodar([bash_bin, "-c", s], timeout=40)
                else:
                    tmp = os.path.join(runtime_work, f"ex-{ch}-{rid}.ps1")
                    with open(tmp, "w", encoding="utf-8", newline="\r\n") as f:
                        f.write(s)
                    r = rodar([shell_ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", tmp], timeout=40)
                out = (r.stdout or "").strip()
                j = None
                try:
                    j = json.loads(out)
                except Exception:
                    pass
                ok_resp = (r.returncode == 0 and isinstance(j, dict) and j.get("ok") is True)
                c.check(f"exemplos.{shell}.{rel}.{rid}", ok_resp,
                        f"rc={r.returncode} out={out[:160]!r} err={(r.stderr or '')[:160]!r}")
            except Exception as e:
                c.check(f"exemplos.{shell}.{rel}.{rid}", False, str(e))

        # regra do id documentada: TOTP errado repetido devolve a mesma falha; novo conteudo = conflito
        wrong = "000000"
        now_code = hp.totp_code(totp_curl, hp.fresh_time())
        bad_code = wrong if now_code != wrong else "111111"
        body = {"id": "doc-wrong-1", "type": "t3.answer", "ref": hp.ref_for("agent", "doc-wrong-1"),
                "decision": "approve", "user_approved": True, "totp": bad_code}
        r1 = hp.req_json(port, sec_curl, body)
        r2 = hp.req_json(port, sec_curl, body)
        c.check("exemplos.id_repetido_mesma_falha",
                r1.status == 200 and r2.status == 200 and r1.text() == r2.text()
                and r1.json().get("error", {}).get("code") in ("totp_invalid", "totp_locked"),
                f"r1={r1.text()[:160]} r2={r2.text()[:160]}")
        # id ja usado no exemplo de start com conteudo diferente -> 409 id_conflict
        conflict = {"id": "doc-start-curl-1", "type": "t3.start", "project": "project-1",
                    "message": "Different message"}
        r3 = hp.req_json(port, sec_curl, conflict)
        c.check("exemplos.id_conflito_409",
                r3.status == 409 and r3.json().get("error", {}).get("code") == "id_conflict",
                f"status={r3.status} body={r3.text()[:160]}")
    finally:
        try:
            rc, _ = env.stop()
        except Exception:
            rc = None
        env.close()


def main():
    global CFG_BIN, PROTO_BIN, API_BIN, APP_BIN, WORK
    ap = argparse.ArgumentParser()
    ap.add_argument("--cfg", required=True)
    ap.add_argument("--proto", required=True)
    ap.add_argument("--api", required=True)
    ap.add_argument("--app", required=True)
    ap.add_argument("--work", required=True)
    a = ap.parse_args()
    CFG_BIN = a.cfg
    PROTO_BIN = a.proto
    API_BIN = a.api
    APP_BIN = a.app
    WORK = os.path.realpath(a.work)
    os.makedirs(WORK, exist_ok=True)
    c = C()
    for bin_path, label in ((CFG_BIN, "cfg"), (PROTO_BIN, "proto"), (API_BIN, "api"), (APP_BIN, "app")):
        c.check("binario." + label, os.path.isfile(bin_path), bin_path)
    if c.fal:
        return c.fim()
    static_json_checks(c)
    check_links(c)
    check_parity(c)
    check_answer_semantics(c)
    check_legacy_word(c)
    rodar_exemplos(c)
    return c.fim()


if __name__ == "__main__":
    sys.exit(main())
