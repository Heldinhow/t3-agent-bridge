#!/usr/bin/env python3
"""Parte C: 200 encerramentos forcos (TerminateProcess no Windows, kill -9 nos outros)
da ponte em instantes aleatorios, com servidor falso. 0 aviso perdido, 0 repetido,
cursor sempre coerente.

Cada rodada parte de um banco novo (copia de um banco vazio recem-criado): assim as
quedas atingem a ponte em fases diferentes (antes do baseline, no meio da entrega,
depois de drenar), nao so depois de tudo pronto.
"""
import argparse
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c
import fake_mcp as fm

TS = fm.TS
SEED = 20261227
KILLS = 200


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--secrets", required=True)
    ap.add_argument("--port-base", type=int, default=49480)
    a = ap.parse_args()
    cont = c.Contador("C")
    root = os.path.join(a.work, "c")
    c.preparar_raiz(root)
    db = c.init_db(root)
    tok = c.escrever_token(a.secrets, "tok-c.txt", "tok-c")
    # copia limpa do banco vazio (o init fechou limpo, sem WAL)
    with open(db, "rb") as f:
        banco_vazio = f.read()
    port = a.port_base
    hub = fm.Hub()
    hub.delay = 0.008
    hub.threads = {
        "thread-alpha": {"title": "Thread Alpha C", "status": "running", "latestRunId": None, "updatedAt": TS, "recentRuns": []},
        "thread-beta": {"title": "Thread Beta C", "status": "running", "latestRunId": None, "updatedAt": TS, "recentRuns": []},
    }
    # plano deterministico de eventos (mesmos ids/cursores em toda rodada)
    plano = []  # (stream, data, tipo_esperado, cursor, seq)
    esperados = {}

    def montar_eventos(h):
        h.reset_streams()
        seq = {n: 0 for n in fm.STREAMS}
        build = len(esperados) == 0

        def add(stream, data, tipo):
            seq[stream] += 1
            cur = "c%d" % seq[stream]
            h.add_event(stream, data, cursor=cur)
            if build:
                plano.append((stream, data, tipo, cur, seq[stream]))
                esperados[data["id"]] = (stream, cur, tipo)

        for i in range(1, 15):
            if i <= 4:
                st, tid = "completed", "thread-alpha"
            elif i <= 7:
                st, tid = "failed", "thread-beta"
            else:
                st, tid = "cancelled", "thread-alpha"
            add("thread.run_settled", fm.run_data(f"thread.run_settled:run-{i}", tid, f"run-{i}", st),
                {"completed": "run.completed", "failed": "run.failed", "cancelled": "run.cancelled"}[st])
        for j in range(1, 3):
            add("thread.run_settled", fm.run_data(f"thread.run_settled:run-sub-{j}", f"thread-sub-{j}", f"run-sub-{j}", "completed", sub=True), "run.settled")
        for i in range(1, 5):
            kind = "approval" if i % 2 else "user_input"
            add("thread.needs_input", fm.needs_data(f"thread.needs_input:req-{i}", "thread-alpha" if i % 2 else "thread-beta", f"req-{i}", kind), "request.opened")
        for i in range(1, 5):
            add("thread.input_resolved", fm.resolved_data(f"thread.input_resolved:req-g{i}", "thread-alpha", f"req-g{i}", "approval", "resolved"), "request.resolved.silent")

    # o primeiro hub cria o plano; nas rodadas seguintes so repovoa
    hub.reset_streams()
    montar_eventos(hub)
    n_eventos = len(esperados)
    n_avisos = sum(1 for v in esperados.values() if v[2] in c.NOTICE_TAGS)
    n_outbox_esperado = sum(len(c.canais_elegiveis(v[2])) for v in esperados.values() if v[2] in c.NOTICE_TAGS)
    plan_por_id = {d["id"]: (stream, cur, tipo, s) for stream, d, tipo, cur, s in plano}
    hub.start(port)
    args = c.args_run(root, f"http://127.0.0.1:{port}", tok, duration_ms=180000, reconcile_ms=60000, retry_ms=200, tick_ms=25)
    rnd = random.Random(SEED)
    falhas_inv = []
    hist = {"zero": 0, "parcial": 0, "todos": 0}
    inicio = time.time()

    def limpar_banco():
        for suf in ("", "-wal", "-shm", "-journal"):
            try:
                os.remove(db + suf)
            except OSError:
                pass
        with open(db, "wb") as f:
            f.write(banco_vazio)

    def checar(con):
        facts = {r[0]: r[1] for r in con.execute("SELECT id, tipo FROM facts")}
        outbox = con.execute("SELECT canal, fato_id, estado FROM outbox").fetchall()
        curs = {r[0]: r[1] for r in con.execute("SELECT stream, valor FROM cursors")}
        erros = []
        for fid, tipo in facts.items():
            if fid == "bridge.baseline":
                if tipo != "bridge.baseline":
                    erros.append(f"baseline tipo {tipo}")
                continue
            if fid not in esperados:
                erros.append(f"fato inesperado {fid}")
                continue
            if tipo != esperados[fid][2]:
                erros.append(f"{fid}: tipo {tipo} != {esperados[fid][2]}")
        por_fato = {}
        for canal, fid, estado in outbox:
            por_fato.setdefault(fid, []).append(canal)
            if fid not in facts:
                erros.append(f"outbox sem fato {fid}/{canal}")
            if estado != "pendente":
                erros.append(f"outbox estado {estado}")
            if fid in esperados and esperados[fid][2] not in c.NOTICE_TAGS:
                erros.append(f"outbox para fato silencioso {fid}")
        for fid, canais in por_fato.items():
            if len(canais) != len(set(canais)):
                erros.append(f"outbox duplicado {fid}")
            if fid in esperados and esperados[fid][2] in c.NOTICE_TAGS:
                if sorted(canais) != sorted(c.canais_elegiveis(esperados[fid][2])):
                    erros.append(f"outbox canais errados {fid}: {sorted(canais)}")
        for fid, tipo in facts.items():
            if fid in esperados and tipo in c.NOTICE_TAGS and fid not in por_fato:
                erros.append(f"fato de aviso sem outbox {fid}")
        # cursor coerente: por stream, os eventos cometidos sao um prefixo 1..m e o cursor e c<m>
        for stream in fm.STREAMS:
            seqs = sorted(plan_por_id[fid][3] for fid in facts if fid in plan_por_id and plan_por_id[fid][0] == stream)
            if seqs != list(range(1, len(seqs) + 1)):
                erros.append(f"{stream}: buraco no prefixo {seqs}")
            if seqs:
                ult = "c%d" % seqs[-1]
                if curs.get(stream) != ult:
                    erros.append(f"{stream}: cursor {curs.get(stream)} != {ult}")
            elif stream in curs:
                erros.append(f"{stream}: cursor {curs.get(stream)} sem fato")
        reqs = {r[0]: r[1] for r in con.execute("SELECT id, estado FROM requests")}
        esperadas_reqs = {fid.split(":", 1)[1]: "aberto" for fid, esp in esperados.items() if esp[2] == "request.opened" and fid in facts}
        if reqs != esperadas_reqs:
            erros.append(f"requests {reqs} != {esperadas_reqs}")
        return erros, len(facts), len(outbox)

    for k in range(KILLS):
        limpar_banco()
        montar_eventos(hub)
        p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        atraso = rnd.uniform(0.001, 0.260)
        if k >= KILLS - 5:
            atraso = rnd.uniform(2.0, 3.0)  # garante quedas depois de drenar em maquina lenta
        time.sleep(atraso)
        c.matar_pid_bruto(p)
        con = sqlite3.connect(db, timeout=10.0)
        try:
            erros, nf, no = checar(con)
            fatos_ids = {r[0] for r in con.execute("SELECT id FROM facts")}
        finally:
            con.close()
        if erros:
            falhas_inv.append(f"kill={k} atraso={atraso:.3f}: {erros[:4]}")
        n_eventos_fatos = len(fatos_ids - {"bridge.baseline"})
        if n_eventos_fatos == 0:
            hist["zero"] += 1
        elif n_eventos_fatos < n_eventos:
            hist["parcial"] += 1
        else:
            hist["todos"] += 1
    t_kills = time.time() - inicio

    # rodada final: banco novo, deixa drenar tudo e confirma o estado completo
    limpar_banco()
    montar_eventos(hub)
    p = c.iniciar_bridge(args, os.path.join(root, "final.out"))
    time.sleep(2.2)
    c.parar_bridge(p)
    con = sqlite3.connect(db, timeout=10.0)
    try:
        erros_final, nf, no = checar(con)
        facts_final = {r[0]: r[1] for r in con.execute("SELECT id, tipo FROM facts")}
        curs_final = {r[0]: r[1] for r in con.execute("SELECT stream, valor FROM cursors")}
        reqs_final = con.execute("SELECT count(*) FROM requests WHERE estado='aberto'").fetchone()[0]
        outbox_total = con.execute("SELECT count(*) FROM outbox").fetchone()[0]
    finally:
        con.close()
    hub.parar()
    faltando = [fid for fid in esperados if fid not in facts_final]
    cont.check("C: 200 quedas forcadas sem violar invariantes (fato+outbox+cursor atomicos)",
               not falhas_inv, f"{falhas_inv[:3]}")
    cont.check("C: 0 aviso perdido (todos os eventos e baseline no banco final)",
               not faltando and "bridge.baseline" in facts_final and len(facts_final) == n_eventos + 1, f"faltando={faltando[:5]} fatos={len(facts_final)}/{n_eventos + 1}")
    cont.check("C: 0 repetido (outbox exatamente uma vez por canal elegivel; pedidos abertos unicos)",
               no == n_outbox_esperado and outbox_total == n_outbox_esperado and not erros_final and reqs_final == 4,
               f"outbox={outbox_total}/{n_outbox_esperado} reqs={reqs_final} erros={erros_final[:3]}")
    cont.check("C: cursor final de cada stream no ultimo evento",
               curs_final.get("thread.run_settled") == "c16" and curs_final.get("thread.needs_input") == "c4" and curs_final.get("thread.input_resolved") == "c4", f"{curs_final}")
    cont.check("C: mistura de quedas (sem eventos, no meio e depois de drenar)",
               hist["zero"] > 0 and hist["parcial"] > 0 and hist["todos"] > 0, f"{hist}")
    print(f"c_kills={KILLS} c_semente={SEED} c_eventos={n_eventos} c_avisos={n_avisos} c_outbox_esperado={n_outbox_esperado} "
          f"c_hist_zero={hist['zero']} c_hist_parcial={hist['parcial']} c_hist_todos={hist['todos']} "
          f"c_inv_falhas={len(falhas_inv)} c_perdidos={len(faltando)} c_repetidos={outbox_total - n_outbox_esperado} "
          f"c_fatos_final={len(facts_final)} c_outbox_final={outbox_total} c_tempo_kills_s={t_kills:.1f}", flush=True)
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
