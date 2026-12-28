#!/usr/bin/env python3
"""Provas do modulo status: servidor MCP falso local e T3 isolado real.

Sem token real, sem ~/.t3, sem banco do T3. O token falso/isolado so passa pelo
arquivo de token; nenhuma saida gravada deve conter o valor do token.
"""
import argparse
import base64
import json
import os
import re
import socket
import subprocess
import sys
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
from fake_mcp import FakeMcp

WIN = os.name == "nt"
TOKEN = "tok-alpha-status-segredo-98765"


class C:
    def __init__(self):
        self.ok = 0
        self.fal = 0
        self.saidas = []

    def check(self, label, cond, detalhe=""):
        if cond:
            print(f"CHECK OK: {label}", flush=True)
            self.ok += 1
        else:
            print(f"CHECK FALHOU: {label}" + (f" | {detalhe}" if detalhe else ""), flush=True)
            self.fal += 1
        return bool(cond)

    def info(self, texto):
        print(f"INFO: {texto}", flush=True)

    def fim(self):
        print(f"RESUMO status check_ok={self.ok} check_falhou={self.fal}", flush=True)
        if self.fal == 0:
            print("RESULTADO GERAL: TODOS OS CHECKS PASSARAM", flush=True)
            return 0
        print("RESULTADO GERAL: HA FALHAS", flush=True)
        return 1


def rodar(args, timeout=20):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def guardar_token(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(TOKEN + "\n")
    return path


def parse_ok(r):
    """Devolve (json|None, erro_texto). Linha OK <json> ou ERR kind=... detail=..."""
    out = (r.stdout or "").strip().splitlines()
    if not out:
        return None, "sem_saida"
    line = out[-1]
    if line.startswith("OK "):
        try:
            return json.loads(line[3:]), ""
        except Exception as e:
            return None, f"json_invalido:{e}"
    return None, line[:200]


def parse_result_line(line):
    line = line.strip()
    if line.startswith("RAN "):
        kv = {}
        parte = line[4:]
        for token in ["ok=", "exit_code=", "truncated=", "error_b64=", "stdout_b64=", "stderr_b64="]:
            pass
        # campos sem espacos em valores; base64 e textos 'true/false/-'
        m = re.match(r"ok=(true|false) exit_code=(-?\d+|-) truncated=(true|false) error_b64=(\S*) stdout_b64=(\S*) stderr_b64=(\S*)$", parte)
        if not m:
            return {"kind": "ran", "raw": line}
        err = None if m.group(4) == "-" else base64.b64decode(m.group(4)).decode("utf-8", "replace")
        out = base64.b64decode(m.group(5)).decode("utf-8", "replace")
        serr = base64.b64decode(m.group(6)).decode("utf-8", "replace")
        code = None if m.group(2) == "-" else int(m.group(2))
        return {
            "kind": "ran", "ok": m.group(1) == "true", "exit_code": code,
            "truncated": m.group(3) == "true", "error": err,
            "stdout": out, "stderr": serr,
        }
    if line.startswith("FAILED error="):
        return {"kind": "failed", "error": line[len("FAILED error="):]}
    return {"kind": "?", "raw": line}


def chamar_resultado(binario, prefixo, args, timeout=20):
    r = rodar([binario] + prefixo + args, timeout=timeout)
    linhas = [l for l in (r.stdout or "").splitlines() if l.strip()]
    return parse_result_line(linhas[-1] if linhas else ""), r


def base_thread(i, title=None, waiting=False, subagent=False, archived=False,
                latest=None, updated="2026-12-27T12:00:00Z"):
    tid = f"t{i:02d}"
    item = {
        "threadId": tid,
        "title": title if title is not None else f"Alpha thread {i}",
        "status": "idle" if not waiting else "waiting",
        "latestRunId": latest,
        "waitingForInput": waiting,
        "updatedAt": updated,
    }
    if subagent:
        item["relationshipToParent"] = "subagent"
    if archived:
        item["archivedAt"] = "2026-12-20T00:00:00Z"
    return item


def montar_threads():
    threads = []
    for i in range(1, 33):
        threads.append(base_thread(i, latest=(f"run-{i}" if i % 2 == 1 else None)))
    threads.append({
        "threadId": "a01", "title": "Arquivada alpha", "status": "idle",
        "latestRunId": None, "waitingForInput": False, "updatedAt": "2026-12-01T00:00:00Z",
        "archivedAt": "2026-12-02T00:00:00Z",
    })
    threads.append({
        "threadId": "a02", "title": "Subagente arquivada", "status": "waiting",
        "latestRunId": None, "waitingForInput": True, "updatedAt": "2026-12-01T00:00:00Z",
        "relationshipToParent": "subagent", "archivedAt": "2026-12-02T00:00:00Z",
    })
    threads.append({
        "threadId": "s01", "title": "Subagente idle", "status": "idle",
        "latestRunId": None, "waitingForInput": False, "updatedAt": "2026-12-27T11:00:00Z",
        "relationshipToParent": "subagent",
    })
    threads.append({
        "threadId": "s02", "title": "Subagente idle 2", "status": "idle",
        "latestRunId": None, "waitingForInput": False, "updatedAt": "2026-12-27T11:00:00Z",
        "relationshipToParent": "subagent",
    })
    threads.append({
        "threadId": "s03", "title": "Subagente esperando", "status": "waiting",
        "latestRunId": None, "waitingForInput": True, "updatedAt": "2026-12-27T11:10:00Z",
        "relationshipToParent": "subagent",
    })
    threads.append({
        "threadId": "s04", "title": "Subagente esperando 2", "status": "waiting",
        "latestRunId": None, "waitingForInput": True, "updatedAt": "2026-12-27T11:11:00Z",
        "relationshipToParent": "subagent",
    })
    threads.append({
        "threadId": "w01", "title": "Alpha esperando", "status": "waiting",
        "latestRunId": None, "waitingForInput": True, "updatedAt": "2026-12-27T11:12:00Z",
    })
    return threads


def parte_falsa(binario, work, c):
    tok_path = guardar_token(os.path.join(work, "ts", "token.txt"))
    vazio_path = os.path.join(work, "ts", "vazio.txt")
    with open(vazio_path, "w") as f:
        f.write("\n")

    threads = montar_threads()
    serv = FakeMcp(TOKEN, threads, read_errors={"t02": "provider_error", "s03": "runtime_error"},
                   read_fail={"t05"})
    saidas_para_scan = []

    def status_cli(srv, extra=None, token=tok_path, timeout=15):
        args = ["status", "--base", srv.base, "--token-file", token,
                "--page-limit", "7", "--connect-timeout-ms", "2000",
                "--headers-timeout-ms", "2000", "--query-timeout-ms", "2000"]
        if extra:
            args += extra
        r = rodar([binario] + args, timeout=timeout)
        saidas_para_scan.append((r.stdout or "") + (r.stderr or ""))
        return r

    def health_cli(srv, token=tok_path, timeout=15):
        args = ["health", "--base", srv.base, "--token-file", token,
                "--page-limit", "7", "--connect-timeout-ms", "2000",
                "--headers-timeout-ms", "2000", "--query-timeout-ms", "2000"]
        r = rodar([binario] + args, timeout=timeout)
        saidas_para_scan.append((r.stdout or "") + (r.stderr or ""))
        return r

    try:
        # ---------- status: paginacao, limite 30, filtros, campos e last_error
        r = status_cli(serv)
        data, err = parse_ok(r)
        c.check("status.sucesso_json", r.returncode == 0 and data is not None, f"rc={r.returncode} err={err}")
        data = data or {}
        c.check("status.source_mcp", data.get("source") == "mcp", str(data.get("source")))
        c.check("status.paginacao_completa", data.get("complete") is True and data.get("total") == 39 and data.get("pages") == 6,
                f"complete={data.get('complete')} total={data.get('total')} pages={data.get('pages')}")
        list_reqs = [q for q in serv.requests if q.get("name") == "t3_thread_list" and not q.get("rejected")]
        cur_esperados = [0, 7, 14, 21, 28, 35]
        c.check("status.paginacao_cursores", [q.get("cursor") for q in list_reqs] == cur_esperados,
                str([q.get("cursor") for q in list_reqs]))
        counts = data.get("counts", {})
        c.check("status.contagens", counts.get("visible_threads") == 33 and counts.get("threads_waiting_input") == 3
                and counts.get("threads_waiting_approval") is None and "threads_waiting_approval" in counts,
                str(counts))
        esperados = [f"t{i:02d}" for i in range(1, 31)] + ["s03", "s04", "w01"]
        lista = data.get("threads", [])
        ids = [t.get("thread_id") for t in lista]
        c.check("status.limite30_mais_pendentes", ids == esperados and len(lista) == 33, f"n={len(lista)} ids={ids[:4]}..{ids[-4:]}")
        c.check("status.arquivadas_subagente_idle_ocultos",
                all(x not in ids for x in ["a01", "a02", "s01", "s02", "t31", "t32"]), str(ids[-6:]))
        campos_base = {"thread_id", "title", "status", "session_status", "latest_run_id",
                       "waiting_for_input", "is_subagent", "updated_at", "project_title",
                       "branch", "pending_approval_count", "pending_user_input_count",
                       "latest_user_message_at", "provider"}
        campos_ok = True
        nulos_ok = True
        for t in lista:
            falta = campos_base - set(t.keys())
            if falta:
                campos_ok = False
                break
            if t.get("session_status") != t.get("status"):
                campos_ok = False
                break
            for k in ("project_title", "branch", "pending_approval_count",
                      "pending_user_input_count", "latest_user_message_at", "provider"):
                if k not in t or t[k] is not None:
                    nulos_ok = False
            if t.get("thread_id") != "t05" and "last_error" not in t:
                campos_ok = False
        c.check("status.campos_por_thread", campos_ok, str(lista[0].keys()) if lista else "vazio")
        c.check("status.campos_ausentes_sao_null", nulos_ok, "algum campo ausente/inventado")
        por_id = {t["thread_id"]: t for t in lista}
        c.check("status.campos_valores",
                por_id.get("t01", {}).get("title") == "Alpha thread 1"
                and por_id.get("t01", {}).get("latest_run_id") == "run-1"
                and por_id.get("t01", {}).get("updated_at") == "2026-12-27T12:00:00Z"
                and por_id.get("t02", {}).get("latest_run_id") is None
                and por_id.get("s03", {}).get("is_subagent") is True
                and por_id.get("s03", {}).get("waiting_for_input") is True
                and por_id.get("w01", {}).get("is_subagent") is False
                and por_id.get("t02", {}).get("last_error") == "provider_error"
                and por_id.get("s03", {}).get("last_error") == "runtime_error"
                and por_id.get("w01", {}).get("last_error") is None
                and "last_error" not in por_id.get("t05", {}),
                json.dumps({k: por_id.get(k) for k in ("t01", "t02", "t05", "s03", "w01")}, ensure_ascii=False)[:500])
        reqs_read = [q["thread_id"] for q in serv.requests if q.get("name") == "t3_thread_read" and not q.get("rejected")]
        c.check("status.read_thread_so_nas_listadas", sorted(reqs_read) == sorted(esperados) and len(reqs_read) == 33,
                f"n={len(reqs_read)}")
        c.check("status.sem_token_na_saida", TOKEN not in (r.stdout or "") + (r.stderr or ""), "token vazou")

        # ---------- lista incompleta por max_total
        r2 = status_cli(serv, ["--max-total", "5"])
        d2, e2 = parse_ok(r2)
        c.check("status.lista_incompleta", d2 is not None and d2.get("complete") is False and len(d2.get("threads", [])) == 5,
                f"d={str(d2)[:200]} err={e2}")

        # ---------- health sucesso
        serv.requests.clear()
        rh = health_cli(serv)
        h, eh = parse_ok(rh)
        c.check("health.ok_json", rh.returncode == 0 and h is not None and h.get("ok") is True and h.get("source") == "mcp",
                f"rc={rh.returncode} err={eh} h={str(h)[:200]}")
        h = h or {}
        c.check("health.contagem_tempo", h.get("threads") == 39 and h.get("total") == 39 and h.get("pages") == 6
                and h.get("complete") is True and isinstance(h.get("elapsed_ms"), int) and h.get("elapsed_ms") >= 0
                and isinstance(h.get("checked_at"), str) and re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", h.get("checked_at", "")) is not None,
                str(h)[:300])
        nomes_h = [q.get("name") for q in serv.requests if not q.get("rejected")]
        c.check("health.so_lista", len(nomes_h) == 6 and all(n == "t3_thread_list" for n in nomes_h), str(nomes_h))
        c.check("health.sem_token", TOKEN not in (rh.stdout or "") + (rh.stderr or ""), "token vazou")

        # ---------- schema removido (API e comando), sem tocar o MCP
        serv.requests.clear()
        rs = rodar([binario, "schema"], timeout=10)
        linhas = [l for l in (rs.stdout or "").splitlines() if l.strip()]
        schema_obj = None
        try:
            schema_obj = json.loads(linhas[0]) if linhas else None
        except Exception:
            schema_obj = None
        c.check("schema.api_removido",
                schema_obj is not None and schema_obj.get("error") == "schema_removed"
                and schema_obj.get("removed") is True and "banco" in schema_obj.get("message", "")
                and "removido" in schema_obj.get("message", ""),
                str(linhas[:1])[:250])
        rc1, rc1r = chamar_resultado(binario, ["command", "--sub", "schema", "--base", serv.base, "--token-file", tok_path], [])
        schema_out = None
        try:
            schema_out = json.loads(rc1.get("stdout", "{}"))
        except Exception:
            schema_out = None
        c.check("schema.comando_removido",
                rc1.get("kind") == "ran" and rc1.get("ok") is False and rc1.get("exit_code") == 2
                and rc1.get("stderr") == "" and schema_out is not None
                and schema_out.get("error") == "schema_removed" and schema_out.get("removed") is True
                and "banco" in schema_out.get("message", "") and "schema_removed" in (rc1.get("error") or ""),
                str(rc1)[:300])
        c.check("schema.nao_toca_mcp", len(serv.requests) == 0, str(serv.requests[:2]))
        saidas_para_scan.append((rc1r.stdout or "") + (rc1r.stderr or ""))

        # ---------- comandos antigos status/health
        rc2, _ = chamar_resultado(binario, ["command", "--sub", "status", "--base", serv.base, "--token-file", tok_path,
                                            "--page-limit", "7", "--headers-timeout-ms", "2000", "--query-timeout-ms", "2000"], [])
        st_out = {}
        try:
            st_out = json.loads(rc2.get("stdout", "{}"))
        except Exception:
            pass
        c.check("comando.status_ok", rc2.get("kind") == "ran" and rc2.get("ok") is True and rc2.get("exit_code") == 0
                and rc2.get("truncated") is False and rc2.get("error") is None and st_out.get("source") == "mcp"
                and len(st_out.get("threads", [])) == 33, str(rc2)[:250])
        rc3, _ = chamar_resultado(binario, ["command", "--sub", "health", "--base", serv.base, "--token-file", tok_path,
                                            "--headers-timeout-ms", "2000", "--query-timeout-ms", "2000"], [])
        he_out = {}
        try:
            he_out = json.loads(rc3.get("stdout", "{}"))
        except Exception:
            pass
        c.check("comando.health_ok", rc3.get("kind") == "ran" and rc3.get("ok") is True and rc3.get("exit_code") == 0
                and he_out.get("ok") is True and he_out.get("source") == "mcp", str(rc3)[:250])
        rc4, _ = chamar_resultado(binario, ["command", "--sub", "bogus", "--base", serv.base, "--token-file", tok_path], [])
        c.check("comando.desconhecido_failed", rc4.get("kind") == "failed" and "unknown" in rc4.get("error", ""), str(rc4)[:200])
    finally:
        serv.parar_servidor()

    # ---------- 401: token recusado, sem vazamento
    serv = FakeMcp(TOKEN, threads, mode="auth401")
    try:
        r = status_cli(serv)
        erro = (r.stdout or "").strip()
        c.check("status.401_recusa", r.returncode == 0 and erro.startswith("ERR kind=token_refused detail=http_401"),
                erro[:200])
        c.check("status.401_sem_token", TOKEN not in (r.stdout or "") + (r.stderr or ""), "token vazou")
        rc, _ = chamar_resultado(binario, ["command", "--sub", "status", "--base", serv.base, "--token-file", tok_path,
                                           "--headers-timeout-ms", "2000", "--query-timeout-ms", "2000"], [])
        j = {}
        try:
            j = json.loads(rc.get("stdout", "{}"))
        except Exception:
            pass
        c.check("comando.401_exit3", rc.get("kind") == "ran" and rc.get("ok") is False and rc.get("exit_code") == 3
                and j.get("ok") is False and j.get("source") == "mcp" and j.get("error") == "token_refused"
                and j.get("detail") == "http_401" and "token_refused" in (rc.get("error") or ""),
                str(rc)[:250])
        rh = health_cli(serv)
        c.check("health.401_recusa", (rh.stdout or "").strip().startswith("ERR kind=token_refused detail=http_401"),
                (rh.stdout or "").strip()[:200])
        c.check("comando.401_sem_token", TOKEN not in json.dumps(rc, ensure_ascii=False) and TOKEN not in (rh.stdout or ""),
                "token vazou")
    finally:
        serv.parar_servidor()

    # ---------- resposta malformada
    serv = FakeMcp(TOKEN, threads, mode="malformed")
    try:
        r = status_cli(serv)
        c.check("status.malformada", (r.stdout or "").strip().startswith("ERR kind=malformed_response"),
                (r.stdout or "").strip()[:200])
        rc, _ = chamar_resultado(binario, ["command", "--sub", "status", "--base", serv.base, "--token-file", tok_path,
                                           "--headers-timeout-ms", "2000", "--query-timeout-ms", "2000"], [])
        c.check("comando.malformada_exit4", rc.get("kind") == "ran" and rc.get("ok") is False and rc.get("exit_code") == 4,
                str(rc)[:200])
        rh = health_cli(serv)
        c.check("health.malformada", (rh.stdout or "").strip().startswith("ERR kind=malformed_response"),
                (rh.stdout or "").strip()[:200])
    finally:
        serv.parar_servidor()

    # ---------- fora do ar (porta fechada)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    porta_fechada = s.getsockname()[1]
    s.close()
    base_fechada = f"http://127.0.0.1:{porta_fechada}"
    r = rodar([binario, "status", "--base", base_fechada, "--token-file", tok_path,
               "--connect-timeout-ms", "1500", "--headers-timeout-ms", "1500", "--query-timeout-ms", "1500"], timeout=15)
    linha = (r.stdout or "").strip()
    m = re.match(r"^ERR kind=(\S+) detail=(\S+)$", linha)
    c.check("status.fora_do_ar", r.returncode == 0 and m is not None and m.group(1) in ("unreachable", "timeout"),
            linha[:200])
    rc, _ = chamar_resultado(binario, ["command", "--sub", "status", "--base", base_fechada, "--token-file", tok_path,
                                       "--connect-timeout-ms", "1500", "--headers-timeout-ms", "1500",
                                       "--query-timeout-ms", "1500"], [])
    c.check("comando.fora_do_ar_exit4", rc.get("kind") == "ran" and rc.get("ok") is False and rc.get("exit_code") == 4,
            str(rc)[:200])
    c.check("fora_do_ar.sem_token", TOKEN not in (r.stdout or "") + json.dumps(rc, ensure_ascii=False), "token vazou")

    # ---------- servidor mudo: prazo proprio, nao pendura
    serv = FakeMcp(TOKEN, threads, mode="hang")
    try:
        t0 = time.time()
        r = rodar([binario, "status", "--base", serv.base, "--token-file", tok_path,
                   "--connect-timeout-ms", "1000", "--headers-timeout-ms", "400", "--query-timeout-ms", "400"], timeout=10)
        dt = time.time() - t0
        c.check("status.timeout_proprio", (r.stdout or "").strip().startswith("ERR kind=timeout") and dt < 2.0,
                f"dt={dt:.2f} out={(r.stdout or '').strip()[:120]}")
    finally:
        serv.parar_servidor()

    # ---------- sem token / token vazio: nem conecta
    serv = FakeMcp(TOKEN, threads)
    try:
        r_sem = rodar([binario, "status", "--base", serv.base, "--token-file", os.path.join(work, "ts", "nao-existe.txt"),
                       "--connect-timeout-ms", "1000", "--headers-timeout-ms", "1000", "--query-timeout-ms", "1000"], timeout=10)
        r_vazio = rodar([binario, "status", "--base", serv.base, "--token-file", vazio_path,
                         "--connect-timeout-ms", "1000", "--headers-timeout-ms", "1000", "--query-timeout-ms", "1000"], timeout=10)
        c.check("status.sem_token", (r_sem.stdout or "").strip().startswith("ERR kind=no_token") and len(serv.requests) == 0,
                (r_sem.stdout or "").strip()[:160])
        c.check("status.token_vazio", (r_vazio.stdout or "").strip().startswith("ERR kind=no_token") and len(serv.requests) == 0,
                (r_vazio.stdout or "").strip()[:160])
        rc, _ = chamar_resultado(binario, ["command", "--sub", "status", "--base", serv.base,
                                           "--token-file", os.path.join(work, "ts", "nao-existe.txt")], [])
        c.check("comando.sem_token_exit3", rc.get("kind") == "ran" and rc.get("ok") is False and rc.get("exit_code") == 3
                and "no_token" in (rc.get("error") or ""), str(rc)[:200])
    finally:
        serv.parar_servidor()

    # ---------- classificacao antiga
    def classif(argv):
        r = rodar([binario, "classify"] + argv, timeout=10)
        return (r.stdout or "").strip()
    c.check("allowlist.status_health_schema_aceitos",
            classif(["python3", "hellt3r.py", "status"]) == "QUICK"
            and classif(["python3", "hellt3r.py", "health"]) == "QUICK"
            and classif(["python3", "hellt3r.py", "schema"]) == "QUICK", "classificacao")
    c.check("allowlist.recusas",
            all(classif(a).startswith("REFUSED") for a in [
                ["python3", "hellt3r.py"], ["python3", "hellt3r.py", "status", "x"],
                ["python3", "hellt3r.py", "dump"], ["python3", "-c", "x"], ["/usr/bin/python3", "hellt3r.py", "status"],
                ["python3", "/tmp/hellt3r.py", "status"], ["python3", "../tools/hellt3r.py", "status"],
                ["sh", "-c", "id"], ["python3"], [],
            ]), "algum argv fora da allowlist passou")
    c.check("token_nunca_em_saida", all(TOKEN not in s for s in saidas_para_scan), "token em saida")


def parte_real(binario, work, t3iso, t3_app, c, sem_t3):
    if sem_t3:
        c.info("B: T3 isolado pulado por SEM_T3=1")
        return
    if WIN:
        t3_exe = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "t3code", "T3 Code (Nightly).exe")
        if not os.path.isfile(t3_exe):
            c.info("B: T3 isolado pulado: aplicativo nao instalado")
            return
    elif not t3_app or not os.path.exists(t3_app):
        c.info("B: T3 isolado pulado: aplicativo nao encontrado")
        return
    mcp_testes = os.path.abspath(os.path.join(AQUI, "..", "..", "mcp", "testes"))
    os.environ.setdefault("MCP_CLI_RUNNER", os.path.abspath(os.path.join(AQUI, "..", "cli_runner.exe")))
    sys.path.insert(0, mcp_testes)
    try:
        import comum as mc
    except Exception:
        c.info("B: T3 isolado pulado: utilitarios locais indisponiveis")
        return
    wb = os.path.join(work, "real")
    base_dir = os.path.join(wb, "t3")
    os.makedirs(os.path.join(wb, "logs"), exist_ok=True)
    port = 0
    for p in range(49360, 49380):
        if mc.porta_livre(p):
            port = p
            break
    if port == 0:
        c.info("B: T3 isolado pulado: sem porta livre")
        return
    base_url = f"http://127.0.0.1:{port}"
    t3 = None
    try:
        mc.preparar_mock_acp(base_dir, t3_app, wb)
        t3 = mc.iniciar_t3_com_pidfile(t3iso, base_dir, port, os.path.join(wb, "logs", "t3.log"))
        subiu = mc.esperar_t3(port, timeout=30.0)
        cli_ok = subiu and mc.esperar_cli(t3iso, base_dir, timeout=20.0)
        c.check("real.t3_sobe_e_cli", subiu and cli_ok, f"subiu={subiu} cli={cli_ok}")
        if not (subiu and cli_ok):
            return
        proj = os.path.join(base_dir, "proj")
        project_id = mc.adicionar_projeto(t3iso, base_dir, proj)
        c.check("real.projeto_criado", bool(project_id), str(project_id)[:40])
        tok_read = mc.emitir_token(t3iso, base_dir, os.path.join(wb, "read.tok"), False, "status-prova")
        tok_op = mc.emitir_token(t3iso, base_dir, os.path.join(wb, "op.tok"), True, "status-prova")
        with open(tok_read) as f:
            read_val = f.read().strip()
        with open(tok_op) as f:
            op_val = f.read().strip()
        thread_id = ""
        try:
            thread_id = mc.lancar_thread_retry(base_url, op_val, project_id, "alpha status", "mockAcp", "mock-model", timeout=10.0)
        except Exception:
            thread_id = ""
        c.check("real.thread_criada", bool(thread_id), str(thread_id)[:40])
        r = rodar([binario, "status", "--base", base_url, "--token-file", tok_read,
                   "--page-limit", "10", "--connect-timeout-ms", "3000",
                   "--headers-timeout-ms", "5000", "--query-timeout-ms", "8000"], timeout=30)
        data, err = parse_ok(r)
        c.check("real.status_responde", r.returncode == 0 and data is not None, f"rc={r.returncode} err={err}")
        data = data or {}
        lista = data.get("threads", [])
        por_id = {t.get("thread_id"): t for t in lista}
        c.check("real.status_thread_visivel",
                data.get("source") == "mcp" and data.get("complete") is True
                and data.get("counts", {}).get("visible_threads", 0) >= 1
                and (thread_id in por_id or any(t.get("title") == "alpha status" for t in lista)),
                f"n={len(lista)} counts={data.get('counts')}")
        tvis = por_id.get(thread_id) if thread_id in por_id else next((t for t in lista if t.get("title") == "alpha status"), {})
        c.check("real.status_campos",
                bool(tvis) and tvis.get("title") == "alpha status" and "status" in tvis
                and tvis.get("session_status") == tvis.get("status")
                and "updated_at" in tvis and tvis.get("provider") is None
                and tvis.get("project_title") is None and "last_error" in tvis,
                str(tvis)[:250])
        rh = rodar([binario, "health", "--base", base_url, "--token-file", tok_read,
                    "--page-limit", "10", "--connect-timeout-ms", "3000",
                    "--headers-timeout-ms", "5000", "--query-timeout-ms", "8000"], timeout=20)
        h, eh = parse_ok(rh)
        c.check("real.health_ok", rh.returncode == 0 and h is not None and h.get("ok") is True
                and h.get("source") == "mcp" and h.get("threads", 0) >= 1, f"err={eh} h={str(h)[:200]}")
        c.check("real.sem_token_em_saida", read_val not in (r.stdout or "") + (rh.stdout or "")
                and op_val not in (r.stdout or "") + (rh.stdout or ""), "token real vazou")
    finally:
        if t3 is not None:
            mc.parar_t3(t3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--t3iso", default="")
    ap.add_argument("--t3-app", default="")
    ap.add_argument("--sem-t3", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.work, exist_ok=True)
    c = C()
    parte_falsa(os.path.abspath(a.bin), a.work, c)
    parte_real(os.path.abspath(a.bin), a.work, a.t3iso, a.t3_app, c, a.sem_t3)
    return c.fim()


if __name__ == "__main__":
    sys.exit(main())
