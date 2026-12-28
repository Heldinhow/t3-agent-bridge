#!/usr/bin/env python3
"""Parte B: T3 isolado real (t3iso-win.py, agente ACP falso mockAcp/mockAcpDone/brokenAcp).

Concluida, falha antes de iniciar (sem evento; reconciliacao), pedido e resolucao,
reinicio do T3, T3 parado 10 s (alerta uma vez e volta ao normal). Cada fato
exatamente 1 vez por canal elegivel.
"""
import argparse
import json
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c
import fake_mcp as fm

TS = fm.TS


def esperar(cond, timeout=10.0, step=0.05):
    fim = time.time() + timeout
    while time.time() < fim:
        try:
            if cond():
                return True
        except Exception:
            pass
        time.sleep(step)
    return False


def mcp_thread_read(base, token, tid):
    st, j = c.mc.mcp_call(base, token, "tools/call", {"name": "t3_thread_read", "arguments": {"threadId": tid}}, name="t3_thread_read")
    if st != 200 or not isinstance(j, dict):
        return None
    res = j.get("result", {})
    if res.get("isError"):
        return None
    sc = res.get("structuredContent") or {}
    return sc.get("thread")


def mcp_list(base, token):
    st, j = c.mc.mcp_call(base, token, "tools/call", {"name": "t3_thread_list", "arguments": {"allProjects": True, "includeSubagents": True, "limit": 100}}, name="t3_thread_list")
    if st != 200 or not isinstance(j, dict):
        return []
    res = j.get("result", {})
    sc = res.get("structuredContent") or {}
    return sc.get("threads") or []


def status_de(base, token, tid):
    t = mcp_thread_read(base, token, tid)
    return (t or {}).get("status", "")


def esperar_status(base, token, tid, alvos, timeout=20.0):
    fim = time.time() + timeout
    ultimo = ""
    while time.time() < fim:
        ultimo = status_de(base, token, tid)
        if ultimo in alvos:
            return True, ultimo
        time.sleep(0.25)
    return False, ultimo


def preparar_mock_done(base_dir, t3_app, work, extra_settings=None):
    c.mc.preparar_mock_acp(base_dir, t3_app, work)
    mock_dir = os.path.join(work, "mock")
    agente_done = os.path.join(c.AQUI, "mock_acp_done.js")
    if c.WIN:
        wrapper = os.path.join(mock_dir, "wrapper_done.exe")
        shutil.copyfile(c.mc.CLI_RUNNER, wrapper)
        cfg = os.path.join(mock_dir, "wrapper_done.cfg")
        with open(cfg, "w", encoding="utf-8", newline="\n") as f:
            f.write(f"prog={c.mc._win_path(c.mc.T3_EXE)}\n")
            f.write(f"arg={c.mc._win_path(agente_done)}\n")
            f.write("env=ELECTRON_RUN_AS_NODE=1\n")
    else:
        wrapper = os.path.join(mock_dir, "wrapper_done.sh")
        if sys.platform == "darwin":
            with open(wrapper, "w") as f:
                f.write("#!/bin/sh\n")
                f.write(f'APP="{t3_app}"\n')
                f.write('BIN=$(ls "$APP/MacOS" | head -n 1)\n')
                f.write(f'exec env ELECTRON_RUN_AS_NODE=1 "$APP/MacOS/$BIN" "{agente_done}"\n')
        else:
            lanc = os.environ.get("MCP_MOCK_LAUNCHER", "").strip()
            with open(wrapper, "w") as f:
                f.write("#!/bin/sh\n")
                f.write(f'exec env ELECTRON_RUN_AS_NODE=1 "{lanc}" "{agente_done}"\n')
        os.chmod(wrapper, 0o755)
    sp = os.path.join(base_dir, "base", "userdata", "settings.json")
    with open(sp, "r", encoding="utf-8") as f:
        settings = json.load(f)
    settings["providerInstances"]["mockAcpDone"] = {
        "driver": "acpRegistry", "displayName": "Mock Done", "enabled": True,
        "config": {"source": "local", "commandPath": wrapper, "commandArgs": [], "distribution": "auto"},
    }
    if extra_settings:
        settings["providerInstances"].update(extra_settings)
    with open(sp, "w", encoding="utf-8") as f:
        json.dump(settings, f)
    return sp


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--t3iso", required=True)
    ap.add_argument("--t3-app", required=True)
    ap.add_argument("--port", type=int, default=49350)
    ap.add_argument("--secrets", required=True)
    a = ap.parse_args()
    cont = c.Contador("B")
    work = os.path.join(a.work, "b")
    os.makedirs(work, exist_ok=True)
    logs = os.path.join(work, "logs")
    os.makedirs(logs, exist_ok=True)
    base_dir = os.path.join(work, "t3")
    preparar_mock_done(base_dir, a.t3_app, work)
    root = os.path.join(work, "ponte")
    c.preparar_raiz(root)
    db = c.init_db(root)
    base_url = f"http://127.0.0.1:{a.port}"
    t3 = None
    bridge = None
    t_inicio = time.time()
    try:
        t3 = c.mc.iniciar_t3_com_pidfile(a.t3iso, base_dir, a.port, os.path.join(logs, "t3.log"))
        cont.check("B: T3 isolado sobe e responde 401", c.mc.esperar_t3(a.port, 45.0), "")
        cont.check("B: CLI enxerga o T3 isolado", c.mc.esperar_cli(a.t3iso, base_dir, 20.0), "")
        project_id = c.mc.adicionar_projeto(a.t3iso, base_dir, os.path.join(base_dir, "proj"))
        read_tok_path = c.mc.emitir_token(a.t3iso, base_dir, os.path.join(a.secrets, "read-b.tok"), False, "prova-events-b")
        op_tok_path = c.mc.emitir_token(a.t3iso, base_dir, os.path.join(a.secrets, "op-b.tok"), True, "prova-events-b")
        op_tok = open(op_tok_path).read().strip()
        read_tok = open(read_tok_path).read().strip()
        bridge = c.iniciar_bridge(c.args_run(root, base_url, read_tok_path, duration_ms=180000, reconcile_ms=3000,
                                             retry_ms=600, alert_ms=5000, tick_ms=25,
                                             extra=["--heartbeat-ms", "1000", "--min-backoff-ms", "150", "--max-backoff-ms", "600"]),
                                  os.path.join(work, "bridge.out"))
        time.sleep(1.5)

        # 1) execucao concluida (mockAcpDone)
        tid_done = c.mc.lancar_thread_retry(base_url, op_tok, project_id, "Concluída B", "mockAcpDone")
        ok_done, st_done = esperar_status(base_url, read_tok, tid_done, {"completed", "failed", "cancelled", "interrupted"}, 25.0)
        info_done = mcp_thread_read(base_url, read_tok, tid_done) or {}
        run_done = info_done.get("latestRunId")
        raw = c.mc.mcp_call(base_url, read_tok, "tools/call", {"name": "t3_thread_read", "arguments": {"threadId": tid_done}}, name="t3_thread_read")[1]
        rr = (raw.get("result", {}).get("structuredContent") or {}).get("recentRuns") or []
        run_done_id = (rr[0] or {}).get("runId") if rr else run_done
        print(f"b_done status={st_done} run={run_done_id} recentRuns={len(rr)}", flush=True)
        cont.check("B: execucao concluida no T3 real", ok_done and st_done == "completed" and bool(run_done_id), f"status={st_done} run={run_done_id}")
        # campos novos que o T3 real expoe em thread_read/list
        lt = mcp_list(base_url, read_tok)
        item = next((x for x in lt if x.get("threadId") == tid_done), {})
        fields_ok = bool(item.get("updatedAt")) and item.get("latestRunId") == run_done_id and item.get("relationshipToParent") != "subagent"
        print(f"b_list_fields latestRunId={item.get('latestRunId')} waitingForInput={item.get('waitingForInput')} relationshipToParent={item.get('relationshipToParent')} updatedAt_present={bool(item.get('updatedAt'))} recentRuns_has_completedAt={bool(rr and rr[0].get('completedAt'))}", flush=True)
        cont.check("B: lista/leitura do T3 real trazem latestRunId, updatedAt, relationshipToParent e recentRuns", fields_ok, f"{item.get('latestRunId')} {item.get('updatedAt')} {rr[:1]}")
        time.sleep(1.2)

        # 2) pedido e resolucao (mockAcp pede permissao e sai sem resposta)
        tid_req = c.mc.lancar_thread_retry(base_url, op_tok, project_id, "Pedido B", "mockAcp")
        ok_req, st_req = esperar_status(base_url, read_tok, tid_req, {"completed", "failed", "cancelled", "interrupted"}, 25.0)
        print(f"b_req status={st_req}", flush=True)
        cont.check("B: thread do pedido terminou no T3 real", ok_req, f"status={st_req}")
        time.sleep(1.5)

        # 3) falha antes de iniciar (brokenAcp: executavel ausente; sem evento, so reconciliacao)
        tid_bad = ""
        erro_bad = ""
        try:
            tid_bad = c.mc.lancar_thread_retry(base_url, op_tok, project_id, "Falha B", "brokenAcp", "default")
        except Exception as e:
            erro_bad = str(e)[:120]
        info_bad = {}
        st_bad = ""
        if tid_bad:
            ok_bad, st_bad = esperar_status(base_url, read_tok, tid_bad, {"failed", "completed", "cancelled", "interrupted"}, 25.0)
            info_bad = mcp_thread_read(base_url, read_tok, tid_bad) or {}
        run_bad = info_bad.get("latestRunId")
        print(f"b_bad tid={tid_bad} status={st_bad} run={run_bad} erro={erro_bad}", flush=True)
        cont.check("B: falha antes de iniciar aparece como failed no T3 real", bool(tid_bad) and st_bad == "failed", f"tid={tid_bad} st={st_bad} err={erro_bad}")
        time.sleep(5.0)   # reconcile_ms=3000 + margem para o aviso reconciliado

        # 4) reinicio do T3 isolado (mesma pasta, mesma porta)
        c.mc.parar_t3(t3)
        t3 = None
        time.sleep(0.7)
        t3 = c.mc.iniciar_t3_com_pidfile(a.t3iso, base_dir, a.port, os.path.join(logs, "t3-restart.log"))
        cont.check("B: T3 reiniciado sobe", c.mc.esperar_t3(a.port, 45.0) and c.mc.esperar_cli(a.t3iso, base_dir, 20.0), "")
        time.sleep(2.0)   # reconecta streams (truncated) e reconcilia
        tid_done2 = c.mc.lancar_thread_retry(base_url, op_tok, project_id, "Depois do reinício B", "mockAcpDone")
        ok2, st2 = esperar_status(base_url, read_tok, tid_done2, {"completed", "failed", "cancelled", "interrupted"}, 25.0)
        run_done2 = (mcp_thread_read(base_url, read_tok, tid_done2) or {}).get("latestRunId")
        print(f"b_done2 status={st2} run={run_done2}", flush=True)
        cont.check("B: apos reiniciar o T3, nova execucao conclui e e entregue", ok2 and st2 == "completed" and bool(run_done2), f"status={st2} run={run_done2}")
        time.sleep(1.5)

        # 5) T3 parado por 10 s -> alerta (uma vez) e volta ao normal
        c.mc.parar_t3(t3)
        t3 = None
        t_down = time.time()
        time.sleep(10.5)
        t3 = c.mc.iniciar_t3_com_pidfile(a.t3iso, base_dir, a.port, os.path.join(logs, "t3-restart2.log"))
        cont.check("B: T3 volta depois de 10 s parado", c.mc.esperar_t3(a.port, 45.0) and c.mc.esperar_cli(a.t3iso, base_dir, 20.0), f"parado_s={time.time() - t_down:.1f}")
        time.sleep(2.5)
        tid_done3 = c.mc.lancar_thread_retry(base_url, op_tok, project_id, "Depois da parada B", "mockAcpDone")
        ok3, st3 = esperar_status(base_url, read_tok, tid_done3, {"completed", "failed", "cancelled", "interrupted"}, 25.0)
        run_done3 = (mcp_thread_read(base_url, read_tok, tid_done3) or {}).get("latestRunId")
        print(f"b_done3 status={st3} run={run_done3} parado_s={t_down and (time.time() - t_down):.1f}", flush=True)
        cont.check("B: apos a parada de 10 s, nova execucao conclui e e entregue", ok3 and st3 == "completed" and bool(run_done3), f"status={st3} run={run_done3}")
        time.sleep(2.0)
        c.parar_bridge(bridge)
        bridge = None
    finally:
        if bridge is not None:
            c.parar_bridge(bridge)
        c.mc.parar_t3(t3)
    snap = c.snapshot(db)
    facts = dict(snap["facts"])
    outbox = snap["outbox"]
    erros = c.checar_exatamente_uma_vez(snap)
    cont.check("B: cada fato exatamente 1 vez por canal elegivel (outbox)", not erros, "; ".join(erros[:4]))
    for rot, rid in (("antes do reinicio", run_done_id), ("depois do reinicio", run_done2), ("depois da parada", run_done3)):
        fid = f"thread.run_settled:{rid}"
        rows = [r for r in outbox if r["fato_id"] == fid]
        okp, whyp, op = c.verificar_payload(rows[0]["payload"], fid, "run.completed") if rows else (False, "sem linha", None)
        cont.check(f"B: execucao concluida ({rot}) vira run.completed uma vez", facts.get(fid) == "run.completed" and okp and len(rows) == 1 and rows[0]["canal"] == "beta",
                   f"fato={facts.get(fid)} rows={len(rows)} {whyp}")
    if run_bad:
        fidb = f"thread.run_settled:{run_bad}"
        rowsb = [r for r in outbox if r["fato_id"] == fidb]
        okb, whyb, ob = c.verificar_payload(rowsb[0]["payload"], fidb, "run.failed") if rowsb else (False, "sem linha", None)
        cont.check("B: falha antes de iniciar vira run.failed pela reconciliacao",
                   facts.get(fidb) == "run.failed" and okb and ob["thread"]["title"] == "Falha B" and ob["text"] == '"Falha B" falhou.'
                   and sorted(r["canal"] for r in rowsb) == ["alpha", "beta"], f"fato={facts.get(fidb)} rows={[(r['canal']) for r in rowsb]} {whyb}")
    else:
        cont.check("B: falha antes de iniciar tem latestRunId para reconciliar", False, "sem run_bad")
    needs_ids = [k for k, v in facts.items() if k.startswith("thread.needs_input:") and v == "request.opened"]
    resolved_ids = [k for k, v in facts.items() if k.startswith("thread.input_resolved:") and v == "request.resolved"]
    cont.check("B: pedido e resolucao viram request.opened e request.resolved", len(needs_ids) >= 1 and len(resolved_ids) >= 1, f"needs={needs_ids} resolved={resolved_ids}")
    if needs_ids:
        rid = needs_ids[0].split(":", 1)[1]
        res_id = f"thread.input_resolved:{rid}"
        rowsn = [r for r in outbox if r["fato_id"] == needs_ids[0]]
        okn, whyn, on = c.verificar_payload(rowsn[0]["payload"], needs_ids[0], "request.opened") if rowsn else (False, "sem linha", None)
        cont.check("B: request.opened do pedido real (kind approval/question, titulo Pedido B)",
                   okn and on["request"]["kind"] in ("approval", "question") and on["thread"]["title"] == "Pedido B"
                   and sorted(r["canal"] for r in rowsn) == ["alpha", "beta", "gamma"], whyn)
        rowsr = [r for r in outbox if r["fato_id"] == res_id]
        okr, whyr, orr = c.verificar_payload(rowsr[0]["payload"], res_id, "request.resolved") if rowsr else (False, "sem linha", None)
        cont.check("B: request.resolved do mesmo pedido", facts.get(res_id) == "request.resolved" and okr and orr["thread"]["title"] == "Pedido B", whyr)
        reqs = {r["id"]: r for r in snap["requests"]}
        cont.check("B: pedido real foi encerrado no banco", rid in reqs and reqs[rid]["estado"] != "aberto", f"{reqs}")
    alerts = sorted(k for k in facts if k.startswith("bridge.alert:unreachable:"))
    recs = sorted(k for k in facts if k.startswith("bridge.alert:recovered:"))
    cont.check("B: T3 parado 10 s gera alerta e aviso de volta ao normal (uma vez cada por episodio)",
               len(alerts) >= 1 and len(recs) == len(alerts), f"alerts={alerts} recovered={recs}")
    for aid in alerts:
        rows = [r for r in outbox if r["fato_id"] == aid]
        oka, whya, oa = c.verificar_payload(rows[0]["payload"], aid, "bridge.alert") if rows else (False, "sem linha", None)
        cont.check(f"B: alerta {aid} em todos os canais", oka and sorted(r["canal"] for r in rows) == ["alpha", "beta", "gamma"] and oa["text"] == "A ponte não consegue falar com o T3.", whya)
    for rid_ in recs:
        rows = [r for r in outbox if r["fato_id"] == rid_]
        okc, whyc, oc = c.verificar_payload(rows[0]["payload"], rid_, "bridge.alert") if rows else (False, "sem linha", None)
        cont.check(f"B: volta ao normal {rid_} em todos os canais", okc and sorted(r["canal"] for r in rows) == ["alpha", "beta", "gamma"] and "voltou a falar" in oc["text"], whyc)
    # nenhum id interno vazou nos payloads
    vazou = []
    for r in outbox:
        js = r["payload"]
        for tid in (tid_done, tid_req, tid_bad, tid_done2, tid_done3):
            if tid and tid in js:
                vazou.append(tid)
        if run_done_id and run_done_id in js:
            vazou.append(run_done_id)
    cont.check("B: nenhum id interno de thread/run aparece no payload", not vazou, f"{vazou[:3]}")
    print(f"b_fatos={len(facts)} b_outbox={len(outbox)} b_alerts={len(alerts)} b_recovered={len(recs)} b_needs={len(needs_ids)} b_resolved={len(resolved_ids)} b_tempo_s={time.time() - t_inicio:.1f}", flush=True)
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
