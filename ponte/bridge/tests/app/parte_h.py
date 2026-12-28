#!/usr/bin/env python3
"""Parte H: observe e report.

H1: servidor falso com 3 canais + desligado; so eventos/stream/lista/leitura;
    nenhuma conexao aos canais, CLI nem filho; saida e SHUTDOWN_OK < 1 s; trava
    recusa segundo observe e report; report JSON, --since, so leitura, paginado.
H2: limpeza de 30 dias na partida e periodica; fato na fronteira dos 30 dias.
H3: sem token e token expirado mandam rodar login-mcp; sonda StoreTokenSource.
H4: token recusado gera alerta token_refused (3 canais) e para < 1 s.
H5: T3 fora do ar gera alerta unreachable e para < 1 s.
H6: morte forçada (2 quedas) e retomada sem perda nem repeticao.
H7: BLOOD_THREADS=1: 3 streams, reconciliacao, relatorio e parada funcionam.
H8: 1.000 avisos: bytes por 1.000 avisos e report paginado em 1.001 fatos.
H9: T3 isolado real: login sem --name usa installation.name, execucao concluida,
    pedido, reinicio do T3, outra execucao, alertas, relatorio.
"""
import argparse
import importlib.util
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c

AQUI = os.path.dirname(os.path.abspath(__file__))
TESTES = os.path.dirname(AQUI)
MCP_DIR = os.path.join(TESTES, "mcp", "testes")
EVENTS_DIR = os.path.join(TESTES, "events", "testes")


def _carregar(nome, caminho):
    spec = importlib.util.spec_from_file_location(nome, caminho)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[nome] = mod
    spec.loader.exec_module(mod)
    return mod


mc = _carregar("app_h_mcp_comum", os.path.join(MCP_DIR, "comum.py"))
mf = _carregar("app_h_mcp_fake", os.path.join(MCP_DIR, "fake.py"))
sys.path.insert(0, MCP_DIR)
sys.path.insert(0, EVENTS_DIR)
import fake_mcp as fm  # noqa: E402

DIAS30_MS = 2_592_000_000
NOTICE_TAGS = {"run.completed", "run.failed", "run.cancelled", "request.opened", "request.resolved", "bridge.alert"}
RULES = [("alpha", "important"), ("beta", "all"), ("gamma", "requests")]
CHANNELS_PADRAO = [("alpha", "important"), ("beta", "all"), ("gamma", "requests")]


def iso(delta_s=0.0):
    t = time.time() + delta_s
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".%03dZ" % int((t % 1) * 1000)


def now_ms():
    return int(time.time() * 1000)


def allowable(level, tag):
    if tag == "bridge.alert":
        return True
    if tag in ("request.opened", "request.resolved"):
        return True
    if tag == "run.failed":
        return level in ("all", "important")
    if tag in ("run.completed", "run.cancelled"):
        return level == "all"
    return False


def canais_elegiveis(tag, rules=RULES):
    return sorted(cid for cid, lv in rules if allowable(lv, tag))


class Hub(fm.Hub):
    """Hub do events + registro de toda chamada HTTP recebida."""

    def __init__(self):
        super().__init__()
        self.calls = []

    def callback(self, srv, conn, req):
        try:
            _j, name = fm.parse_req(req)
        except Exception:
            name = "?"
        with self.lock:
            self.calls.append((req.get("method", ""), req.get("path", ""), name))
        super().callback(srv, conn, req)


class ContadorConexoes:
    """Escuta TCP local: qualquer tentativa de conexao incrementa n."""

    def __init__(self, port):
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        fim = time.time() + 5.0
        while True:
            try:
                self.sock.bind(("127.0.0.1", port))
                break
            except OSError:
                if time.time() >= fim:
                    raise
                time.sleep(0.05)
        self.sock.listen(16)
        self.sock.settimeout(0.2)
        self.n = 0
        self.stop = False
        self.t = threading.Thread(target=self._loop, daemon=True)
        self.t.start()

    def _loop(self):
        while not self.stop:
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.n += 1
            try:
                conn.close()
            except OSError:
                pass

    def fechar(self):
        self.stop = True
        try:
            self.sock.close()
        except OSError:
            pass
        self.t.join(timeout=2)


def criar_cli_trap(base_path, marker):
    m = marker.replace("\\", "/")
    script = 'printf chamado > "%s"\nexit 1\n' % m
    if c.WIN:
        return c.tok.criar_cli_script(base_path, script)
    p = base_path + ".sh"
    with open(p, "w", newline="\n") as f:
        f.write("#!/bin/sh\n" + script)
    os.chmod(p, 0o755)
    return p


def canais_config(urls, incluir_delta=False):
    al, be, ga = urls
    ch = [
        {
            "id": "alpha", "enabled": True, "level": "important", "authenticator": True,
            "output": {"adapter": "webhook", "url": al, "auth": "bearer", "format": "canonical"},
            "input": {"adapter": "command_folder", "path": "/nao/existe/command_folder-h"},
        },
        {
            "id": "beta", "level": "all",
            "output": {"adapter": "webhook", "url": be, "auth": "standard-webhooks", "format": "canonical"},
            "input": {"adapter": "http_inbox", "url": be.replace("/webhook/", "/inbox/"), "max_poll_s": 30},
        },
        {"id": "gamma", "level": "requests", "output": {"adapter": "webhook", "url": ga, "auth": "bearer", "format": "canonical"}},
    ]
    if incluir_delta:
        ch.append({"id": "delta", "enabled": False, "level": "requests",
                   "output": {"adapter": "webhook", "url": "https://example.invalid/delta", "auth": "bearer"}})
    return ch


def criar_config_h(root, port, cli_path, canais=None, installation=None, intervals=None):
    if canais is None:
        canais = canais_config(("https://example.invalid/alpha", "https://example.invalid/beta", "https://example.invalid/gamma"))
    cfg = {
        "version": 2,
        "installation": installation or {"name": "ponte-blood", "locale": "pt-BR"},
        "t3": {"address": f"http://127.0.0.1:{port}"},
        "channels": canais,
        "paths": {"t3_cli": cli_path},
        "intervals": intervals or {"reconcile_s": 60},
        "limits": {
            "command_request_bytes": 524288,
            "command_output_bytes": 200000,
            "webhook_body_bytes": 1048576,
            "request_timeout_s": 600,
        },
    }
    p = os.path.join(root, "config.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)
    os.chmod(p, 0o600)
    return p


def sql_exec(db, sql, params=()):
    os.umask(0o077)
    con = sqlite3.connect(db, timeout=10.0)
    try:
        con.execute(sql, params)
        con.commit()
    finally:
        con.close()
    for suf in ("", "-wal", "-shm"):
        p = db + suf
        if os.path.exists(p):
            os.chmod(p, 0o600)


def inserir_token(db, valor, issuer="http://127.0.0.1:1", nome="mcp-read", escopo="orchestration:read", expira=10**15):
    sql_exec(db,
             "INSERT OR REPLACE INTO tokens(nome, valor, escopo, emitido_em, expira_em, sessao_id, issuer, criado_em, atualizado_em) "
             "VALUES(?,?,?,?,?,?,?,?,?)",
             (nome, valor, escopo, 1, expira, "", issuer, 1, 1))


def preparar_cenario(a, nome, port, canais=None, installation=None, token=None, incluir_delta=False, token_exp=None):
    w = os.path.join(a.work, "h", nome)
    os.makedirs(w, exist_ok=True)
    root = os.path.join(w, "raiz")
    home = os.path.join(w, "home")
    tmp = os.path.join(w, "tmp")
    for d in (home, tmp):
        os.makedirs(d, exist_ok=True)
    c.preparar_pasta_privada(root, a.base)
    marker = os.path.join(w, "cli-chamado.txt")
    cli = criar_cli_trap(os.path.join(w, "cli-trap"), marker)
    if canais is None:
        canais = canais_config(("https://example.invalid/alpha", "https://example.invalid/beta", "https://example.invalid/gamma"),
                               incluir_delta=incluir_delta)
    criar_config_h(root, port, cli, canais, installation)
    r = c.rodar([a.base, "create", root], timeout=30)
    if r.returncode != 0 or "CREATE_OK" not in (r.stdout or ""):
        raise RuntimeError("create falhou: " + c.texto(r)[:300])
    db = os.path.join(root, "ponte.sqlite")
    if token is not None:
        inserir_token(db, token, f"http://127.0.0.1:{port}", expira=(token_exp if token_exp is not None else 10**15))
    return {"w": w, "root": root, "db": db, "home": home, "tmp": tmp, "marker": marker}


def ler_log(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def esperar_log(log_path, cond, timeout=10.0, proc=None):
    fim = time.time() + timeout
    while time.time() < fim:
        txt = ler_log(log_path)
        if cond(txt):
            return True
        if proc is not None and proc.poll() is not None:
            return cond(txt)
        time.sleep(0.04)
    return False


def linhas_observe(txt):
    out = []
    for line in txt.splitlines():
        m = re.fullmatch(r"OBSERVE facts=(\d+) queued=(\d+) streams=([0-3]) uptime_s=(\d+)", line.strip())
        if m:
            out.append(dict(facts=int(m.group(1)), queued=int(m.group(2)), streams=int(m.group(3)), uptime=int(m.group(4))))
    return out


def iniciar_observe(a, root, extra=(), log_path=None, env=None):
    log_path = log_path or os.path.join(os.path.dirname(root), "observe.log")
    f = open(log_path, "w", encoding="utf-8")
    args = [a.base, "observe", root] + list(extra)
    kw = dict(stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    if env is not None:
        kw["env"] = env
    if c.WIN:
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen(args, **kw)
    p._log = f
    p._log_path = log_path
    return p


def parar_observe_gracioso(p, timeout=5.0):
    t0 = time.time()
    if p is None:
        return None, 0.0
    if p.poll() is None:
        if c.WIN:
            p.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            p.send_signal(signal.SIGTERM)
        try:
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if c.WIN:
                p.kill()
            else:
                os.killpg(p.pid, signal.SIGKILL)
            p.wait(timeout=3)
    dt = time.time() - t0
    try:
        p._log.close()
    except Exception:
        pass
    return p.returncode, dt


def matar_observe(p):
    if p is None:
        return
    if p.poll() is None:
        if c.WIN:
            p.kill()
        else:
            os.killpg(p.pid, signal.SIGKILL)
        try:
            p.wait(timeout=5)
        except Exception:
            pass
    try:
        p._log.close()
    except Exception:
        pass


def snapshot(db):
    con = sqlite3.connect(db, timeout=10.0)
    con.row_factory = sqlite3.Row
    try:
        facts = [(r["id"], r["tipo"], r["criado_em"]) for r in con.execute("SELECT id, tipo, criado_em FROM facts ORDER BY id")]
        outbox = [dict(r) for r in con.execute("SELECT canal, fato_id, payload, estado FROM outbox ORDER BY fato_id, canal")]
        channels = {r["canal"]: r["ativo"] for r in con.execute("SELECT canal, ativo FROM channels")}
        cursors = {r["stream"]: r["valor"] for r in con.execute("SELECT stream, valor FROM cursors")}
        tokens = {r["nome"]: (r["valor"], r["escopo"], r["expira_em"], r["issuer"]) for r in con.execute("SELECT nome, valor, escopo, expira_em, issuer FROM tokens")}
        reqs = [dict(r) for r in con.execute("SELECT id, thread, estado, decisao_final, origem_final FROM requests ORDER BY id")]
        return {"facts": facts, "outbox": outbox, "channels": channels, "cursors": cursors, "tokens": tokens, "requests": reqs}
    finally:
        con.close()


def verificar_filas(snap):
    """Todo aviso tem exatamente os canais elegiveis pendentes; silencioso nao tem fila."""
    fatos = {fid: tipo for fid, tipo, _ in snap["facts"]}
    por_fato = {}
    for r in snap["outbox"]:
        por_fato.setdefault(r["fato_id"], []).append(r)
    erros = []
    for fid, tipo in fatos.items():
        rows = por_fato.get(fid, [])
        if tipo in NOTICE_TAGS:
            esperado = canais_elegiveis(tipo)
            got = sorted(r["canal"] for r in rows)
            if got != esperado:
                erros.append(f"{fid}: canais {got} != {esperado}")
            for r in rows:
                if r["estado"] != "pendente":
                    erros.append(f"{fid}/{r['canal']}: estado {r['estado']}")
        else:
            if rows:
                erros.append(f"silencioso {fid} com fila {[r['canal'] for r in rows]}")
    for fid in por_fato:
        if fid not in fatos:
            erros.append(f"outbox sem fato: {fid}")
    return erros


# ---------------------------------------------------------------- H1
def h1(a, cont, port):
    p_hook = port + 1
    p_inbox = port + 2
    l_hook = ContadorConexoes(p_hook)
    l_inbox = ContadorConexoes(p_inbox)
    canais = canais_config((f"https://127.0.0.1:{p_hook}/webhook/alpha",
                            "https://example.invalid/beta",
                            "https://example.invalid/gamma"), incluir_delta=True)
    # beta usa a mesma url acima no output; o inbox https aponta para o listener local
    canais[1]["input"]["url"] = f"https://127.0.0.1:{p_inbox}/inbox/beta"
    sc = preparar_cenario(a, "h1", port, canais=canais, token="tok-h1-sintetico", incluir_delta=True)
    db = sc["db"]
    hub = Hub()
    hub.threads = {
        "t-hist": {"title": "Histórico", "status": "completed", "latestRunId": "run-old", "updatedAt": iso(-300),
                   "recentRuns": [{"runId": "run-old", "ordinal": 1, "status": "completed", "startedAt": iso(-300), "completedAt": iso(-300)}]},
    }
    hub.start(port)
    # canal desativado antes existia ativo; a limpeza de partida leva o fato velho; o fato na fronteira fica para a limpeza periodica
    sql_exec(db, "INSERT INTO channels(canal, ativo, pausado, pausado_em) VALUES('delta', 1, 0, NULL)")
    sql_exec(db, "INSERT INTO facts(id, tipo, criado_em) VALUES('old.fato:1', 'event.ignored', ?)", (now_ms() - DIAS30_MS - 2000,))
    obs = None
    try:
        args = ["--report-ms", "200", "--reconcile-ms", "150", "--retry-ms", "150", "--alert-ms", "400", "--tick-ms", "20"]
        obs = iniciar_observe(a, sc["root"], args)
        log = obs._log_path
        ok_base = esperar_log(log, lambda t: "OBSERVE_OK channels=3" in t and any(x["facts"] >= 2 for x in linhas_observe(t)), 10.0, obs)
        cont.check("H1: observe sobe, sincroniza 3 canais ligados e faz a linha de base", ok_base, ler_log(log)[-300:])
        # segundo processo e report recusados pela trava
        r2 = c.rodar([a.base, "observe", sc["root"]], timeout=15)
        cont.check("H1: segundo observe recusado pela trava", r2.returncode != 0 and "already_locked" in c.texto(r2), c.texto(r2)[-200:])
        rrep = c.rodar([a.base, "report", sc["root"], "--since", iso(-60)], timeout=15)
        cont.check("H1: report durante observe recusado pela trava", rrep.returncode != 0 and "already_locked" in c.texto(rrep), c.texto(rrep)[-200:])

        t_ev = iso(0)
        hub.threads["t-new"] = {"title": "Nova tarefa", "status": "completed", "latestRunId": "run-new", "updatedAt": t_ev,
                                "recentRuns": [{"runId": "run-new", "ordinal": 1, "status": "completed", "startedAt": t_ev, "completedAt": t_ev}]}
        hub.add_event("thread.run_settled", fm.run_data("thread.run_settled:run-new", "t-new", "run-new", "completed", occurred=t_ev))
        hub.threads["t-fail"] = {"title": "Falha tarefa", "status": "failed", "latestRunId": "run-fail", "updatedAt": t_ev,
                                 "recentRuns": [{"runId": "run-fail", "ordinal": 1, "status": "failed", "startedAt": t_ev, "completedAt": t_ev}]}
        hub.add_event("thread.run_settled", fm.run_data("thread.run_settled:run-fail", "t-fail", "run-fail", "failed", occurred=t_ev))
        hub.threads["t-req"] = {"title": "Pedido de aprovação", "status": "running", "latestRunId": "run-req", "updatedAt": t_ev, "recentRuns": []}
        hub.add_event("thread.needs_input", fm.needs_data("thread.needs_input:req-1", "t-req", "req-1", "approval", occurred=t_ev))
        # Streams independentes: so manda a resolucao depois de a abertura estar gravada (6 avisos na fila).
        # ">=" porque a reconciliacao pode encerrar o pedido entre duas linhas do registro.
        ok_pre = esperar_log(log, lambda t: any(x["facts"] >= 5 and x["queued"] >= 6 for x in linhas_observe(t)), 8.0, obs)
        t_res = iso(0)
        hub.add_event("thread.input_resolved", fm.resolved_data("thread.input_resolved:req-1", "t-req", "req-1", "approval", "resolved", occurred=t_res))
        # no mesmo stream e depois da resolucao: o 7o fato prova que a resolucao tambem ja foi processada
        hub.add_event("thread.input_resolved", fm.envelope("event.ignored:1", "thread.unknown", occurred=t_res), event_id="evt_ignored_1")
        ok_all = ok_pre and esperar_log(log, lambda t: any(x["facts"] == 7 and x["queued"] == 9 and x["streams"] == 3 for x in linhas_observe(t)), 8.0, obs)
        cont.check("H1: 7 fatos, 9 avisos na fila, 3 streams conectados", ok_all, ler_log(log)[-400:])
        rc, dt = parar_observe_gracioso(obs)
        obs = None
        log_txt = ler_log(log)
        obsl = linhas_observe(log_txt)
        cont.check("H1: parada limpa rc=0 SHUTDOWN_OK e < 1 s", rc == 0 and "SHUTDOWN_OK" in log_txt and dt < 1.0, f"rc={rc} dt={dt:.3f} {log_txt[-200:]}")
        cont.check("H1: linha OBSERVE_OK e linhas por minuto configuraveis", "OBSERVE_OK channels=3" in log_txt and len(obsl) >= 2 and all(x["uptime"] >= 0 for x in obsl), log_txt[:300])
        proibidos = ["Nova tarefa", "Falha tarefa", "Pedido de aprovação", "run-new", "run-fail", "req-1", "tok-h1-sintetico"]
        cont.check("H1: saida sem titulos, ids ou segredos", all(p not in log_txt for p in proibidos) and "event.ignored:1" not in log_txt, log_txt[-300:])
        nomes = {name for _m, _path, name in hub.calls}
        caminhos = {path for _m, path, _name in hub.calls}
        cont.check("H1: servidor falso so recebeu events/stream, t3_thread_list e t3_thread_read",
                   nomes <= {"events/stream", "t3_thread_list", "t3_thread_read"}
                   and {"events/stream", "t3_thread_list", "t3_thread_read"} <= nomes and caminhos == {"/mcp"},
                   f"nomes={nomes} caminhos={caminhos}")
        cont.check("H1: nenhuma conexao as URLs dos canais e a CLI nem foi chamada",
                   l_hook.n == 0 and l_inbox.n == 0 and not os.path.exists(sc["marker"]),
                   f"hook={l_hook.n} inbox={l_inbox.n} marker={os.path.exists(sc['marker'])}")
        snap = snapshot(db)
        fatos = {fid: tipo for fid, tipo, _ in snap["facts"]}
        cont.check("H1: limpeza de partida apagou o fato velho e preservou os novos",
                   "old.fato:1" not in fatos and "thread.run_settled:run-old" in fatos and "bridge.baseline" in fatos and len(snap["facts"]) == 7, str(sorted(fatos)))
        cont.check("H1: sincronizacao deixou alpha/beta/gamma ativos e delta inativo",
                   snap["channels"] == {"alpha": 1, "beta": 1, "gamma": 1, "delta": 0}, str(snap["channels"]))
        cont.check("H1: token guardado nao foi emitido, renovado nem revogado",
                   snap["tokens"].get("mcp-read", (None,))[0] == "tok-h1-sintetico" and snap["tokens"]["mcp-read"][2] == 10**15, str(snap["tokens"].keys()))
        erros = verificar_filas(snap)
        cont.check("H1: filas exatamente nos canais elegiveis, todas pendentes (nada enviado)",
                   not erros and all(r["estado"] == "pendente" for r in snap["outbox"]) and len(snap["outbox"]) == 9, "; ".join(erros[:3]) or str(len(snap["outbox"])))
        cont.check("H1: pedidos abertos/encerrados e cursores gravados",
                   len(snap["requests"]) == 1 and snap["requests"][0]["estado"] != "aberto" and len(snap["cursors"]) == 3, str(snap["cursors"]))
        # report: JSON por fato, sem rodape, so leitura, --since
        antes = snapshot(db)
        rr = c.rodar([a.base, "report", sc["root"], "--since", iso(-3600)], timeout=20)
        linhas = [l for l in (rr.stdout or "").splitlines() if l.strip()]
        try:
            objs = [json.loads(l) for l in linhas]
        except Exception:
            objs = []
        cont.check("H1: report sai com rc=0 e so linhas JSON (sem SHUTDOWN_OK)",
                   rr.returncode == 0 and len(linhas) == 7 and len(objs) == 7 and "SHUTDOWN_OK" not in (rr.stdout or ""), c.texto(rr)[:300])
        depois = snapshot(db)
        cont.check("H1: report nao altera o banco (so leitura)", antes == depois)
        por_tipo = {}
        for o in objs:
            por_tipo.setdefault(o.get("type"), []).append(o)
        chaves_ok = all(set(o.keys()) == {"type", "recorded_at", "occurred_at", "title", "channels", "silent"} for o in objs)
        rc_ok = all(re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", o.get("recorded_at", "")) for o in objs)
        cont.check("H1: cada linha tem type/recorded_at/occurred_at/title/channels/silent", chaves_ok and rc_ok, str(objs[:1]))
        base_sil = por_tipo.get("bridge.baseline", [])
        silenciosos = [o for o in objs if o["silent"] is True]
        tipos_ok = sorted(o["type"] for o in objs) == sorted(["run.settled", "bridge.baseline", "request.opened", "run.completed", "run.failed", "event.rejected", "request.resolved"])
        cont.check("H1: fatos silenciosos vem com silent:true, canais vazios e sem titulo/ocorrido",
                   len(base_sil) == 1 and len(silenciosos) == 3 and tipos_ok
                   and all(o["silent"] is True and o["channels"] == [] and o["title"] is None and o["occurred_at"] is None for o in silenciosos)
                   and all(o["silent"] is False and o["occurred_at"] is not None for o in objs if o["silent"] is False),
                   str(silenciosos)[:400] + " " + str(sorted(o["type"] for o in objs)))
        comp = por_tipo.get("run.completed", [])
        fal = por_tipo.get("run.failed", [])
        opn = por_tipo.get("request.opened", [])
        res = por_tipo.get("request.resolved", [])
        cont.check("H1: report traz tipo, ocorrido, titulo e canais na fila por nivel",
                   len(comp) == 1 and comp[0]["silent"] is False and comp[0]["channels"] == ["beta"] and comp[0]["title"] == "Nova tarefa" and comp[0]["occurred_at"] == t_ev
                   and len(fal) == 1 and fal[0]["channels"] == ["alpha", "beta"] and fal[0]["title"] == "Falha tarefa"
                   and len(opn) == 1 and opn[0]["channels"] == ["alpha", "beta", "gamma"] and opn[0]["title"] == "Pedido de aprovação"
                   and len(res) == 1 and res[0]["channels"] == ["alpha", "beta", "gamma"] and res[0]["occurred_at"] is not None and res[0]["title"] == "Pedido de aprovação",
                   f"t_ev={t_ev} t_res={t_res} comp={comp} fal={fal} opn={opn} res={res}")
        rv = c.rodar([a.base, "report", sc["root"], "--since", iso(3600)], timeout=20)
        cont.check("H1: --since no futuro nao retorna fatos", rv.returncode == 0 and (rv.stdout or "").strip() == "", c.texto(rv)[:200])
        rmiss = c.rodar([a.base, "report", sc["root"]], timeout=20)
        rbad = c.rodar([a.base, "report", sc["root"], "--since", "2026-13-99T99:99:99Z"], timeout=20)
        cont.check("H1: report sem --since ou com --since invalido falha com uso",
                   rmiss.returncode != 0 and "usage" in c.texto(rmiss) and "--since" in c.texto(rmiss)
                   and rbad.returncode != 0 and "usage" in c.texto(rbad) and "--since" in c.texto(rbad), c.texto(rmiss)[:150] + c.texto(rbad)[:150])
        # paginacao: 130 fatos sinteticos a mais (> 100 por pagina)
        base_ms = now_ms() + 1000
        con = sqlite3.connect(db, timeout=10.0)
        try:
            for i in range(130):
                con.execute("INSERT INTO facts(id, tipo, criado_em) VALUES(?,?,?)",
                            (f"seed.silent:{i:03d}", "event.ignored", base_ms + i))
            con.commit()
        finally:
            con.close()
        for suf in ("", "-wal", "-shm"):
            p = db + suf
            if os.path.exists(p):
                os.chmod(p, 0o600)
        since_pg = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime((base_ms - 1) / 1000.0)) + ".%03dZ" % ((base_ms - 1) % 1000)
        rp = c.rodar([a.base, "report", sc["root"], "--since", since_pg], timeout=25)
        linhas_pg = [l for l in (rp.stdout or "").splitlines() if l.strip()]
        try:
            objs_pg = [json.loads(l) for l in linhas_pg]
        except Exception:
            objs_pg = []
        cont.check("H1: report pagina (>100 fatos) sem perder nem repetir linhas",
                   rp.returncode == 0 and len(objs_pg) == 130 and len(linhas_pg) == 130
                   and all(o["silent"] is True and o["type"] == "event.ignored" for o in objs_pg), f"rc={rp.returncode} linhas={len(objs_pg)} {c.texto(rp)[:200]}")
        print(f"h1_linhas_observe={len(obsl)} h1_parada_ms={dt * 1000:.0f} h1_calls={len(hub.calls)} h1_conexoes_canais={l_hook.n + l_inbox.n}", flush=True)
    finally:
        matar_observe(obs)
        hub.parar()
        l_hook.fechar()
        l_inbox.fechar()


# ---------------------------------------------------------------- H2
def h2(a, cont, port):
    sc = preparar_cenario(a, "h2", port, token="tok-h2-sintetico", canais=canais_config(
        ("https://example.invalid/alpha", "https://example.invalid/beta", "https://example.invalid/gamma")))
    db = sc["db"]
    hub = Hub()
    hub.start(port)
    obs = None
    try:
        base_ms = now_ms()
        # velho: sai na partida; fronteira: ainda nao venceu na partida, vence na limpeza periodica
        sql_exec(db, "INSERT INTO facts(id, tipo, criado_em) VALUES('old.fato:2', 'event.ignored', ?)", (base_ms - DIAS30_MS - 1000,))
        sql_exec(db, "INSERT INTO facts(id, tipo, criado_em) VALUES('limite.fato:2', 'event.ignored', ?)", (base_ms - DIAS30_MS + 1400,))
        args = ["--report-ms", "120", "--cleanup-ms", "200", "--reconcile-ms", "150", "--retry-ms", "150", "--alert-ms", "400", "--tick-ms", "20"]
        obs = iniciar_observe(a, sc["root"], args)
        log = obs._log_path
        viu2 = esperar_log(log, lambda t: any(x["facts"] == 2 and x["streams"] == 3 for x in linhas_observe(t)), 8.0, obs)
        viu1 = esperar_log(log, lambda t: viu2 and any(x["facts"] == 1 for x in linhas_observe(t)), 8.0, obs)
        rc, dt = parar_observe_gracioso(obs)
        obs = None
        txt = ler_log(log)
        cont.check("H2: limpeza de partida apaga o fato de 30 dias e preserva o da fronteira", viu2, txt[-300:])
        cont.check("H2: limpeza periodica (200 ms na prova) apaga o fato que venceu depois", viu1, txt[-300:])
        snap = snapshot(db)
        cont.check("H2: so sobra a linha de base; parada limpa", rc == 0 and "SHUTDOWN_OK" in txt and [f[0] for f in snap["facts"]] == ["bridge.baseline"], str(snap["facts"]))
        print(f"h2_parada_ms={dt * 1000:.0f}", flush=True)
    finally:
        matar_observe(obs)
        hub.parar()


# ---------------------------------------------------------------- H3
def h3(a, cont, port):
    w = os.path.join(a.work, "h", "h3")
    os.makedirs(w, exist_ok=True)
    # sem token
    sc1 = preparar_cenario(a, "h3-sem", port, token=None, canais=canais_config(
        ("https://example.invalid/alpha", "https://example.invalid/beta", "https://example.invalid/gamma")))
    r1 = c.rodar([a.base, "observe", sc1["root"]], timeout=15)
    s1 = c.texto(r1)
    cont.check("H3: sem token MCP sai com erro mandando rodar login-mcp e sem OBSERVE_OK",
               r1.returncode != 0 and "login-mcp" in s1 and "OBSERVE_OK" not in s1 and "SHUTDOWN_OK" not in s1, s1[-300:])
    cont.check("H3: sem token nao grava fatos", len(snapshot(sc1["db"])["facts"]) == 0, str(len(snapshot(sc1["db"])["facts"])))
    # token expirado
    sc2 = preparar_cenario(a, "h3-exp", port, token="tok-h3-expirado", token_exp=1, canais=canais_config(
        ("https://example.invalid/alpha", "https://example.invalid/beta", "https://example.invalid/gamma")))
    r2 = c.rodar([a.base, "observe", sc2["root"]], timeout=15)
    s2 = c.texto(r2)
    cont.check("H3: token MCP vencido sai com erro mandando rodar login-mcp",
               r2.returncode != 0 and "login-mcp" in s2 and "OBSERVE_OK" not in s2, s2[-300:])
    cont.check("H3: token vencido nao grava fatos", len(snapshot(sc2["db"])["facts"]) == 0, str(len(snapshot(sc2["db"])["facts"])))
    # sonda da fonte do token (le o banco a cada chamada)
    sc3 = preparar_cenario(a, "h3-probe", port, token=None, canais=canais_config(
        ("https://example.invalid/alpha", "https://example.invalid/beta", "https://example.invalid/gamma")))
    r3 = c.rodar([a.base, "token-source-probe", sc3["root"]], timeout=15)
    s3 = c.texto(r3)
    cont.check("H3: StoreTokenSource le do banco a cada chamada (A, depois B, depois apagado -> None)",
               r3.returncode == 0 and "TOKEN_SOURCE_PROBE first=1 second=1 third_none=1 writes=1" in s3 and "probe-tok" not in s3, s3[-300:])
    cont.check("H3: sonda nao deixa token no banco", "mcp-read" not in snapshot(sc3["db"])["tokens"], str(snapshot(sc3["db"])["tokens"].keys()))


# ---------------------------------------------------------------- H4
def h4(a, cont, port):
    sc = preparar_cenario(a, "h4", port, token="tok-h4-recusado", canais=canais_config(
        ("https://example.invalid/alpha", "https://example.invalid/beta", "https://example.invalid/gamma")))
    hub = Hub()

    def recusa(h, conn, name, cur, hb):
        fm.mf.enviar(conn, fm.mf.montar_resposta(401, b"{}", ctype="application/json", reason="Recusado"))

    hub.stream_script = recusa
    hub.list_fn = lambda args: (401, b"{}")
    hub.read_fn = lambda tid: (401, b"{}")
    hub.start(port)
    obs = None
    try:
        args = ["--report-ms", "150", "--reconcile-ms", "150", "--retry-ms", "150", "--alert-ms", "300", "--tick-ms", "20"]
        obs = iniciar_observe(a, sc["root"], args)
        log = obs._log_path
        ok = esperar_log(log, lambda t: any(x["facts"] == 1 and x["queued"] == 3 and x["streams"] == 0 for x in linhas_observe(t)), 8.0, obs)
        rc, dt = parar_observe_gracioso(obs)
        obs = None
        txt = ler_log(log)
        cont.check("H4: token recusado grava 1 alerta (3 canais), 0 streams e nao cai", ok, txt[-300:])
        cont.check("H4: parada limpa < 1 s com token recusado", rc == 0 and "SHUTDOWN_OK" in txt and dt < 1.0, f"rc={rc} dt={dt:.3f} {txt[-200:]}")
        snap = snapshot(sc["db"])
        fatos = {fid: tipo for fid, tipo, _ in snap["facts"]}
        cont.check("H4: fato bridge.alert:token_refused:1 com fila nos 3 canais",
                   fatos == {"bridge.alert:token_refused:1": "bridge.alert"} and canais_elegiveis("bridge.alert") == ["alpha", "beta", "gamma"]
                   and sorted(r["canal"] for r in snap["outbox"]) == ["alpha", "beta", "gamma"], str(fatos) + str(snap["outbox"]))
        cont.check("H4: token recusado nao aparece na saida", "tok-h4-recusado" not in txt)
        rr = c.rodar([a.base, "report", sc["root"], "--since", iso(-60)], timeout=15)
        objs = [json.loads(l) for l in (rr.stdout or "").splitlines() if l.strip()]
        cont.check("H4: report mostra o alerta com canais e sem titulo",
                   rr.returncode == 0 and len(objs) == 1 and objs[0]["type"] == "bridge.alert" and objs[0]["title"] is None
                   and objs[0]["channels"] == ["alpha", "beta", "gamma"] and objs[0]["silent"] is False, str(objs))
        print(f"h4_parada_ms={dt * 1000:.0f}", flush=True)
    finally:
        matar_observe(obs)
        hub.parar()


# ---------------------------------------------------------------- H5
def h5(a, cont, port):
    # porta fechada: nenhum servidor sobe
    sc = preparar_cenario(a, "h5", port, token="tok-h5-fora", canais=canais_config(
        ("https://example.invalid/alpha", "https://example.invalid/beta", "https://example.invalid/gamma")))
    obs = None
    try:
        args = ["--report-ms", "150", "--reconcile-ms", "150", "--retry-ms", "100", "--alert-ms", "300", "--tick-ms", "20"]
        obs = iniciar_observe(a, sc["root"], args)
        log = obs._log_path
        ok = esperar_log(log, lambda t: "OBSERVE_OK channels=3" in t and any(x["facts"] == 1 and x["queued"] == 3 and x["streams"] == 0 for x in linhas_observe(t)), 8.0, obs)
        rc, dt = parar_observe_gracioso(obs)
        obs = None
        txt = ler_log(log)
        cont.check("H5: T3 fora do ar gera alerta unreachable (3 canais) e 0 streams", ok, txt[-300:])
        cont.check("H5: parada < 1 s com o T3 fora do ar", rc == 0 and "SHUTDOWN_OK" in txt and dt < 1.0, f"rc={rc} dt={dt:.3f} {txt[-200:]}")
        snap = snapshot(sc["db"])
        fatos = {fid: tipo for fid, tipo, _ in snap["facts"]}
        cont.check("H5: fato bridge.alert:unreachable:1 com 3 avisos pendentes",
                   fatos == {"bridge.alert:unreachable:1": "bridge.alert"} and sorted(r["canal"] for r in snap["outbox"]) == ["alpha", "beta", "gamma"], str(fatos))
        print(f"h5_parada_ms={dt * 1000:.0f}", flush=True)
    finally:
        matar_observe(obs)


# ---------------------------------------------------------------- H6
def h6(a, cont, port):
    sc = preparar_cenario(a, "h6", port, token="tok-h6-kill", canais=canais_config(
        ("https://example.invalid/alpha", "https://example.invalid/beta", "https://example.invalid/gamma")))
    db = sc["db"]
    hub = Hub()
    hub.start(port)
    args = ["--report-ms", "150", "--reconcile-ms", "150", "--retry-ms", "120", "--alert-ms", "500", "--tick-ms", "15"]
    obs = None
    mortes = 0
    esperados = []
    try:
        obs = iniciar_observe(a, sc["root"], args)
        ok0 = esperar_log(obs._log_path, lambda t: any(x["facts"] == 1 and x["streams"] == 3 for x in linhas_observe(t)), 8.0, obs)
        cont.check("H6: primeira partida grava so a linha de base", ok0, ler_log(obs._log_path)[-200:])
        for ciclo, n in enumerate((8, 4)):
            lote = []
            for j in range(n):
                rid = f"run-k{ciclo}-{j}"
                fid = f"thread.run_settled:{rid}"
                esperados.append(fid)
                lote.append(hub.add_event("thread.run_settled", fm.run_data(fid, "", rid, "failed", occurred=iso(0)), event_id=f"evt_k{ciclo}_{j}"))
            time.sleep(0.05 + 0.04 * ciclo)
            matar_observe(obs)
            obs = None
            mortes += 1
            obs = iniciar_observe(a, sc["root"], args, log_path=os.path.join(sc["w"], f"observe-retomada{ciclo}.log"))
        # espera retomar tudo o que os dois lotes produziram
        ok1 = esperar_log(obs._log_path, lambda t: any(x["facts"] == 1 + len(esperados) and x["queued"] == 2 * len(esperados) and x["streams"] == 3 for x in linhas_observe(t)), 15.0, obs)
        cont.check("H6: apos 2 mortes forçadas, retomou todos os fatos dos lotes sem duplicar", ok1, ler_log(obs._log_path)[-300:])
        # terceiro lote depois da retomada
        for j in range(3):
            rid = f"run-k2-{j}"
            fid = f"thread.run_settled:{rid}"
            esperados.append(fid)
            hub.add_event("thread.run_settled", fm.run_data(fid, "", rid, "failed", occurred=iso(0)), event_id=f"evt_k2_{j}")
        ok2 = esperar_log(obs._log_path, lambda t: any(x["facts"] == 1 + len(esperados) and x["queued"] == 2 * len(esperados) and x["streams"] == 3 for x in linhas_observe(t)), 10.0, obs)
        rc, dt = parar_observe_gracioso(obs)
        obs = None
        txt = ler_log(obs._log_path) if obs is not None else ""
        snap = snapshot(db)
        fatos = {fid: tipo for fid, tipo, _ in snap["facts"]}
        cont.check("H6: lote final apos retomada foi processado", ok2, ler_log(os.path.join(sc["w"], "observe-retomada1.log"))[-300:])
        cont.check("H6: nenhum dos 15 avisos perdido e nenhum repetido",
                   fatos == dict({"bridge.baseline": "bridge.baseline"}, **{fid: "run.failed" for fid in esperados})
                   and len(snap["facts"]) == 16 and len(snap["outbox"]) == 30
                   and all(sorted(r["canal"] for r in snap["outbox"] if r["fato_id"] == fid) == ["alpha", "beta"] for fid in esperados),
                   f"fatos={len(snap['facts'])} outbox={len(snap['outbox'])} faltam={[f for f in esperados if f not in fatos][:3]}")
        cont.check("H6: parada limpa depois das quedas", rc == 0 and "SHUTDOWN_OK" in ler_log(os.path.join(sc["w"], "observe-retomada1.log")), f"rc={rc} dt={dt:.3f}")
        print(f"h6_mortes={mortes} h6_fatos={len(snap['facts'])} h6_outbox={len(snap['outbox'])} h6_parada_ms={dt * 1000:.0f}", flush=True)
    finally:
        matar_observe(obs)
        hub.parar()


# ---------------------------------------------------------------- H7
def h7(a, cont, port):
    sc = preparar_cenario(a, "h7", port, token="tok-h7-um", canais=canais_config(
        ("https://example.invalid/alpha", "https://example.invalid/beta", "https://example.invalid/gamma")))
    hub = Hub()
    hub.start(port)
    obs = None
    try:
        env = dict(os.environ, BLOOD_THREADS="1")
        args = ["--report-ms", "150", "--reconcile-ms", "120", "--retry-ms", "120", "--alert-ms", "400", "--tick-ms", "15"]
        obs = iniciar_observe(a, sc["root"], args, env=env)
        log = obs._log_path
        ok0 = esperar_log(log, lambda t: all(hub.stream_conns.get(n, 0) >= 1 for n in fm.STREAMS) and hub.list_calls >= 2
                          and any(x["facts"] == 1 and x["streams"] == 3 for x in linhas_observe(t)), 10.0, obs)
        hub.add_event("thread.run_settled", fm.run_data("thread.run_settled:run-um", "", "run-um", "failed", occurred=iso(0)), event_id="evt_um_1")
        ok1 = esperar_log(log, lambda t: any(x["facts"] == 2 and x["queued"] == 2 and x["streams"] == 3 for x in linhas_observe(t)), 8.0, obs)
        rc, dt = parar_observe_gracioso(obs)
        obs = None
        txt = ler_log(log)
        cont.check("H7: com BLOOD_THREADS=1 os 3 streams e a reconciliacao rodam", ok0, f"streams={hub.stream_conns} listas={hub.list_calls} {txt[-200:]}")
        cont.check("H7: com 1 nucleo o evento vira aviso e a parada e limpa", ok1 and rc == 0 and "SHUTDOWN_OK" in txt and dt < 1.0, f"ok1={ok1} rc={rc} dt={dt:.3f}")
        print(f"h7_parada_ms={dt * 1000:.0f}", flush=True)
    finally:
        matar_observe(obs)
        hub.parar()


# ---------------------------------------------------------------- H8
def _tamanho_db(db):
    total = 0
    for suf in ("", "-wal", "-shm"):
        p = db + suf
        if os.path.exists(p):
            total += os.path.getsize(p)
    return total


def h8(a, cont, port_ctl, port_big):
    canais = [{"id": "alpha", "level": "all", "output": {"adapter": "webhook", "url": "https://example.invalid/alpha", "auth": "bearer", "format": "canonical"}}]
    args = ["--report-ms", "150", "--reconcile-ms", "150", "--retry-ms", "120", "--alert-ms", "500", "--tick-ms", "15"]
    # controle: so a linha de base
    sc0 = preparar_cenario(a, "h8-ctl", port_ctl, token="tok-h8-ctl", canais=canais)
    hub0 = Hub()
    hub0.start(port_ctl)
    obs = None
    try:
        obs = iniciar_observe(a, sc0["root"], args)
        ok0 = esperar_log(obs._log_path, lambda t: any(x["facts"] == 1 and x["queued"] == 0 and x["streams"] == 3 for x in linhas_observe(t)), 8.0, obs)
        parar_observe_gracioso(obs)
        obs = None
    finally:
        matar_observe(obs)
        hub0.parar()
    size0 = _tamanho_db(sc0["db"])
    # 1.000 avisos run.failed no stream
    sc1 = preparar_cenario(a, "h8-big", port_big, token="tok-h8-big", canais=canais)
    N = 1000
    hub1 = Hub()
    for i in range(N):
        hub1.add_event("thread.run_settled", fm.run_data(f"thread.run_settled:bulk-{i:04d}", "", f"bulk-{i:04d}", "failed", occurred=iso(0)), event_id=f"evt_bulk_{i}")
    hub1.start(port_big)
    obs = None
    try:
        t0 = time.time()
        obs = iniciar_observe(a, sc1["root"], args)
        ok1 = esperar_log(obs._log_path, lambda t: any(x["facts"] == 1 + N and x["queued"] == N and x["streams"] == 3 for x in linhas_observe(t)), 45.0, obs)
        dur = time.time() - t0
        rc, dt = parar_observe_gracioso(obs)
        obs = None
        txt = ler_log(obs._log_path) if obs is not None else ""
        snap = snapshot(sc1["db"])
        fatos = {fid: tipo for fid, tipo, _ in snap["facts"]}
        okf = ok1 and len(snap["facts"]) == 1 + N and len(snap["outbox"]) == N and "bridge.baseline" in fatos \
            and all(f"thread.run_settled:bulk-{i:04d}" in fatos for i in (0, 499, 999))
        cont.check("H8: 1.000 avisos processados (1 linha de base + 1.000 fatos, 1.000 na fila)", okf, f"ok={ok1} fatos={len(snap['facts'])} outbox={len(snap['outbox'])} {ler_log(os.path.join(sc1['w'], 'observe.log'))[-200:] if os.path.exists(os.path.join(sc1['w'], 'observe.log')) else ''}")
        size1 = _tamanho_db(sc1["db"])
        delta = size1 - size0
        por_aviso = delta / float(N)
        bytes_48h_1s = por_aviso * 172800.0
        cont.check("H8: bytes por 1.000 avisos medido e compativel com 48 h",
                   delta > 0 and delta < 10_000_000 and bytes_48h_1s < 1_000_000_000, f"delta={delta} por_aviso={por_aviso:.1f}")
        rr = c.rodar([a.base, "report", sc1["root"], "--since", "2000-01-01T00:00:00Z"], timeout=40)
        linhas = [l for l in (rr.stdout or "").splitlines() if l.strip()]
        try:
            objs = [json.loads(l) for l in linhas]
        except Exception:
            objs = []
        tipos = {}
        for o in objs:
            tipos[o["type"]] = tipos.get(o["type"], 0) + 1
        cont.check("H8: report paginado le os 1.001 fatos sem perder nem repetir",
                   rr.returncode == 0 and len(objs) == 1 + N and tipos.get("run.failed") == N and tipos.get("bridge.baseline") == 1
                   and all(re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", o["recorded_at"]) for o in objs)
                   and all(o["channels"] == ["alpha"] for o in objs if o["type"] == "run.failed"),
                   f"rc={rr.returncode} linhas={len(objs)} tipos={tipos} {c.texto(rr)[:150]}")
        print(f"h8_1000_s={dur:.1f} h8_bytes_controle={size0} h8_bytes_1000={size1} h8_bytes_por_1000={delta} h8_bytes_por_aviso={por_aviso:.1f} h8_48h_1_por_s={bytes_48h_1s:.0f} h8_report_linhas={len(objs)} h8_parada_ms={dt * 1000:.0f}", flush=True)
    finally:
        matar_observe(obs)
        hub1.parar()


# ---------------------------------------------------------------- H9 (T3 isolado real)
def preparar_mock_done(base_dir, t3_app, work):
    mc.preparar_mock_acp(base_dir, t3_app, work)
    mock_dir = os.path.join(work, "mock")
    agente_done = os.path.join(EVENTS_DIR, "mock_acp_done.js")
    if c.WIN:
        wrapper = os.path.join(mock_dir, "wrapper_done.exe")
        shutil.copyfile(mc.CLI_RUNNER, wrapper)
        cfg = os.path.join(mock_dir, "wrapper_done.cfg")
        with open(cfg, "w", encoding="utf-8", newline="\n") as f:
            f.write(f"prog={mc._win_path(mc.T3_EXE)}\n")
            f.write(f"arg={mc._win_path(agente_done)}\n")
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
    with open(sp, "w", encoding="utf-8") as f:
        json.dump(settings, f)


def mcp_thread_read(base, token, tid):
    st, j = mc.mcp_call(base, token, "tools/call", {"name": "t3_thread_read", "arguments": {"threadId": tid}}, name="t3_thread_read")
    if st != 200 or not isinstance(j, dict):
        return None
    res = j.get("result", {})
    if res.get("isError"):
        return None
    sc = res.get("structuredContent") or {}
    return sc.get("thread")


def mcp_recent_runs(base, token, tid):
    st, j = mc.mcp_call(base, token, "tools/call", {"name": "t3_thread_read", "arguments": {"threadId": tid}}, name="t3_thread_read")
    if st != 200 or not isinstance(j, dict):
        return []
    res = j.get("result", {})
    if res.get("isError"):
        return []
    sc = res.get("structuredContent") or {}
    return sc.get("recentRuns") or []


def esperar_status(base, token, tid, alvos, timeout=25.0):
    fim = time.time() + timeout
    ultimo = ""
    while time.time() < fim:
        t = mcp_thread_read(base, token, tid) or {}
        ultimo = t.get("status", "")
        if ultimo in alvos:
            return True, ultimo
        time.sleep(0.25)
    return False, ultimo


def h9(a, cont):
    port = a.port
    aprovar = os.path.join(TESTES, "token", "aprovar.py")
    base_url = f"http://127.0.0.1:{port}"
    w = os.path.join(a.work, "h", "t3")
    logs = os.path.join(a.work, "logs")
    os.makedirs(w, exist_ok=True)
    os.makedirs(logs, exist_ok=True)
    t3base = os.path.join(a.work, "h-t3base")
    preparar_mock_done(t3base, a.t3_app, w)
    root = os.path.join(w, "raiz")
    home = os.path.join(w, "home")
    tmp = os.path.join(w, "tmp")
    for d in (home, tmp):
        os.makedirs(d, exist_ok=True)
    c.preparar_pasta_privada(root, a.base)
    p_hook, p_inbox = 49230, 49231
    l_hook = ContadorConexoes(p_hook)
    l_inbox = ContadorConexoes(p_inbox)
    canais = canais_config((f"https://127.0.0.1:{p_hook}/webhook/alpha", "https://example.invalid/beta", "https://example.invalid/gamma"))
    canais[1]["input"]["url"] = f"https://127.0.0.1:{p_inbox}/inbox/beta"
    cli = c.criar_wrapper(os.path.join(w, "cli"), a.t3iso, t3base)
    criar_config_h(root, port, cli, canais, installation={"name": "alpha-h", "locale": "pt-BR"})
    r = c.rodar([a.base, "create", root], timeout=30)
    if r.returncode != 0 or "CREATE_OK" not in (r.stdout or ""):
        raise RuntimeError("create falhou: " + c.texto(r)[:200])
    db = os.path.join(root, "ponte.sqlite")
    t3 = None
    obs = None
    try:
        t3 = mc.iniciar_t3_com_pidfile(a.t3iso, t3base, port, os.path.join(logs, "h-t3-1.log"))
        cont.check("H9: T3 isolado sobe e responde 401", mc.esperar_t3(port, 45.0), "")
        cont.check("H9: CLI enxerga o T3 isolado", mc.esperar_cli(a.t3iso, t3base, 20.0), "")
        # login-mcp sem --name: usa installation.name = alpha-h
        args_login = ["login-mcp", root, "--home", home, "--t3-home", t3base, "--tmp", tmp,
                      "--prazo-ms", "5000", "--timeout-ms", "15000"]
        rc_l, saida_l, apr_l, _ = c.executar_com_aprovacao(a.base, args_login, os.path.join(logs, "h-login.log"),
                                                           aprovar, a.t3iso, t3base, base_url, timeout=60)
        cont.check("H9: login-mcp sem --name grava o token MCP", rc_l == 0 and "SAVE_OK kind=mcp" in saida_l, f"rc={rc_l} apr={apr_l} {saida_l[-200:]}")
        # issue-operate usa o mesmo nome de sessao (--label/--subject) e fica visivel na lista de sessoes
        args_op = ["issue-operate", root, "--home", home, "--t3-home", t3base, "--tmp", tmp,
                   "--prazo-ms", "5000", "--timeout-ms", "15000"]
        r_op = c.rodar([a.base] + args_op, timeout=30, log_dir=logs, rotulo="h-issue-op")
        sessoes = c.sessoes_ativas(a.t3iso, t3base, "alpha-h")
        cont.check("H9: installation.name vira o nome padrao da sessao (issue-operate sem --name)",
                   r_op.returncode == 0 and "SAVE_OK kind=operate" in (r_op.stdout or "") and bool(sessoes),
                   f"rc={r_op.returncode} sessoes={str(sessoes)[:80]} {c.texto(r_op)[:200]}")
        c.inventariar(a.work, db, "h-t3")
        toks_antes = snapshot(db)["tokens"]
        project_id = mc.adicionar_projeto(a.t3iso, t3base, os.path.join(t3base, "proj"))
        op_path = mc.emitir_token(a.t3iso, t3base, os.path.join(w, "op.tok"), True, "prova-h")
        op_tok = open(op_path).read().strip()
        extra = ["--report-ms", "250", "--reconcile-ms", "500", "--retry-ms", "200", "--alert-ms", "500", "--tick-ms", "20"]
        obs = iniciar_observe(a, root, extra, log_path=os.path.join(logs, "h-observe-1.log"))
        log = obs._log_path
        ok0 = esperar_log(log, lambda t: "OBSERVE_OK channels=3" in t and any(x["facts"] == 1 and x["streams"] == 3 for x in linhas_observe(t)), 12.0, obs)
        cont.check("H9: observe sobe no T3 real, 3 streams e linha de base", ok0, ler_log(log)[-300:])
        # 1) execucao concluida
        tid1 = mc.lancar_thread_retry(base_url, op_tok, project_id, "Concluída H", "mockAcpDone")
        ok1, st1 = esperar_status(base_url, op_tok, tid1, {"completed", "failed", "cancelled", "interrupted"}, 25.0)
        cont.check("H9: execucao concluida no T3 real", ok1 and st1 == "completed", f"status={st1}")
        okc = esperar_log(log, lambda t: any(x["facts"] >= 2 and x["queued"] >= 1 for x in linhas_observe(t)), 10.0, obs)
        cont.check("H9: observe grava a execucao concluida sem enviar (1 aviso no canal all)", okc, ler_log(log)[-250:])
        # 2) pedido real (mockAcp pede permissao e termina)
        tid2 = mc.lancar_thread_retry(base_url, op_tok, project_id, "Pedido H", "mockAcp")
        ok2, st2 = esperar_status(base_url, op_tok, tid2, {"completed", "failed", "cancelled", "interrupted"}, 25.0)
        cont.check("H9: thread do pedido terminou no T3 real", ok2, f"status={st2}")
        time.sleep(1.5)
        # 3) reinicio do T3 isolado
        mc.parar_t3(t3)
        t3 = None
        time.sleep(0.8)
        t3 = mc.iniciar_t3_com_pidfile(a.t3iso, t3base, port, os.path.join(logs, "h-t3-2.log"))
        cont.check("H9: T3 reinicia e responde", mc.esperar_t3(port, 45.0) and mc.esperar_cli(a.t3iso, t3base, 20.0), "")
        time.sleep(2.0)
        tid3 = mc.lancar_thread_retry(base_url, op_tok, project_id, "Depois do reinício H", "mockAcpDone")
        ok3, st3 = esperar_status(base_url, op_tok, tid3, {"completed", "failed", "cancelled", "interrupted"}, 25.0)
        cont.check("H9: nova execucao conclui depois do reinicio", ok3 and st3 == "completed", f"status={st3}")
        time.sleep(2.5)
        rc, dt = parar_observe_gracioso(obs)
        obs = None
        txt = ler_log(log)
        obsl = linhas_observe(txt)
        cont.check("H9: parada limpa do observe no T3 real < 1 s", rc == 0 and "SHUTDOWN_OK" in txt and dt < 1.0, f"rc={rc} dt={dt:.3f} {txt[-250:]}")
        cont.check("H9: saida so com OBSERVE_OK/OBSERVE/SHUTDOWN_OK e sem titulos/ids/token",
                   "OBSERVE_OK channels=3" in txt and len(obsl) >= 2
                   and all(t not in txt for t in ("Concluída H", "Pedido H", "Depois do reinício H", tid1, tid2, tid3, op_tok))
                   and all(n not in txt for n in ("run_done",)),
                   txt[:300])
        cont.check("H9: nenhuma conexao as URLs dos canais no T3 real", l_hook.n == 0 and l_inbox.n == 0, f"{l_hook.n}/{l_inbox.n}")
        snap = snapshot(db)
        fatos = {fid: tipo for fid, tipo, _ in snap["facts"]}
        # fatos esperados
        run_ids = []
        for tid in (tid1, tid2, tid3):
            rr = mcp_recent_runs(base_url, op_tok, tid)
            run_ids.append((rr[0] or {}).get("runId") if rr else None)
        comp = [fid for fid, t in fatos.items() if t == "run.completed"]
        opn = [fid for fid, t in fatos.items() if t == "request.opened"]
        res = [fid for fid, t in fatos.items() if t == "request.resolved"]
        cont.check("H9: 2 execucoes concluidas viraram run.completed",
                   len(comp) == 2 and "thread.run_settled:" + str(run_ids[0]) in fatos and "thread.run_settled:" + str(run_ids[2]) in fatos,
                   f"comp={comp} runs={run_ids}")
        cont.check("H9: o pedido real virou request.opened e request.resolved",
                   len(opn) >= 1 and len(res) >= 1 and len(snap["requests"]) >= 1 and all(r["estado"] != "aberto" for r in snap["requests"]),
                   f"opn={opn} res={res} reqs={snap['requests']}")
        alertas = [fid for fid in fatos if fid.startswith("bridge.alert:unreachable:")]
        recs = [fid for fid in fatos if fid.startswith("bridge.alert:recovered:")]
        cont.check("H9: reinicio do T3 gerou alerta unreachable e recovered", len(alertas) >= 1 and len(recs) == len(alertas), f"alertas={alertas} recs={recs}")
        erros = verificar_filas(snap)
        cont.check("H9: filas exatamente nos canais elegiveis por nivel e todas pendentes (nada enviado)",
                   not erros and "bridge.baseline" in fatos
                   and all(r["estado"] == "pendente" for r in snap["outbox"]), "; ".join(erros[:3]) or str(len(snap["outbox"])))
        cont.check("H9: tokens guardados continuam os mesmos depois do observe",
                   snap["tokens"].get("mcp-read", (None,))[0] is not None and snap["tokens"].get("t3-operate", (None,))[0] is not None
                   and set(snap["tokens"].keys()) == {"mcp-read", "t3-operate"} and snap["tokens"]["mcp-read"][0] == toks_antes["mcp-read"][0],
                   str(snap["tokens"].keys()))
        rr = c.rodar([a.base, "report", root, "--since", iso(-3600)], timeout=20)
        objs = [json.loads(l) for l in (rr.stdout or "").splitlines() if l.strip()]
        cont.check("H9: report tem exatamente uma linha por fato",
                   rr.returncode == 0 and len(objs) == len(fatos) and sum(1 for o in objs if o["silent"] is True) == sum(1 for _f, t in fatos.items() if t not in NOTICE_TAGS),
                   f"linhas={len(objs)} fatos={len(fatos)}")
        print(f"h9_fatos={len(fatos)} h9_outbox={len(snap['outbox'])} h9_comp={len(comp)} h9_opn={len(opn)} h9_res={len(res)} h9_alertas={len(alertas)} h9_parada_ms={dt * 1000:.0f}", flush=True)
    finally:
        matar_observe(obs)
        mc.parar_t3(t3)
        l_hook.fechar()
        l_inbox.fechar()
        # inventaria de novo caso o login tenha gravado token depois da primeira chamada
        try:
            if os.path.exists(db):
                c.inventariar(a.work, db, "h-t3")
        except Exception:
            pass


# ---------------------------------------------------------------- H10
def encher_fila(db, n=6000):
    """Fila maior que o cache do banco: a contagem precisa ler o arquivo."""
    con = sqlite3.connect(db, timeout=10.0)
    try:
        agora = now_ms()
        con.execute("INSERT INTO channels(canal) VALUES('alpha')")  # aviso sem canal cadastrado e recusado na abertura
        con.executemany("INSERT INTO facts(id, tipo, criado_em) VALUES(?, 'run.completed', ?)", [(f"velho:{i}", agora) for i in range(n)])
        con.executemany("INSERT INTO outbox(canal, fato_id, payload, criado_em) VALUES('alpha', ?, ?, ?)",
                        [(f"velho:{i}", "{}" + " " * 2000, agora) for i in range(n)])
        con.commit()
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return con.execute("PRAGMA page_size").fetchone()[0]
    finally:
        con.close()


def estragar_arquivo(db, tam):
    """Zera tudo depois da primeira pagina, com o observe ligado."""
    total = os.path.getsize(db)
    with open(db, "r+b") as f:
        f.seek(tam)
        f.write(b"\xff" * (total - tam))
    return total


def h10(a, cont, port):
    """Banco que estraga com o observe ligado: a falha aparece e nunca vira contagem zero."""
    sc = preparar_cenario(a, "h10", port, token="tok-h10-sintetico", canais=canais_config(
        ("https://example.invalid/alpha", "https://example.invalid/beta", "https://example.invalid/gamma")))
    tam = encher_fila(sc["db"])
    hub = Hub()
    hub.start(port)
    obs = None
    try:
        args = ["--report-ms", "150", "--cleanup-ms", "200", "--reconcile-ms", "150", "--retry-ms", "150", "--alert-ms", "400", "--tick-ms", "20"]
        obs = iniciar_observe(a, sc["root"], args)
        log = obs._log_path
        antes = esperar_log(log, lambda t: any(x["queued"] == 6000 for x in linhas_observe(t)), 15.0, obs)
        cont.check("H10: antes do estrago a contagem e a real", antes, ler_log(log)[-300:])
        estragar_arquivo(sc["db"], tam)
        viu = esperar_log(log, lambda t: t.count("OBSERVE status=store_error kind=") >= 2, 8.0, obs)
        rc, dt = parar_observe_gracioso(obs)
        obs = None
        txt = ler_log(log)
        cont.check("H10: falha de leitura do banco aparece como store_error", viu, txt[-300:])
        cont.check("H10: falha do banco nunca vira contagem zero", linhas_observe(txt) != [] and all(x["queued"] >= 6000 for x in linhas_observe(txt)), txt[-300:])
        cont.check("H10: falha da limpeza aparece como cleanup_error", "OBSERVE status=cleanup_error kind=" in txt, txt[-300:])
        cont.check("H10: parada limpa < 1 s com o banco falhando", rc == 0 and "SHUTDOWN_OK" in txt and dt < 1.0, f"rc={rc} dt={dt:.3f}")
        cont.check("H10: saida de erro sem token nem caminho", "tok-h10-sintetico" not in txt and sc["w"] not in txt)
    finally:
        matar_observe(obs)
        hub.parar()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--t3iso", required=True)
    ap.add_argument("--t3-app", default="")
    ap.add_argument("--port", type=int, default=49218)
    ap.add_argument("--port-base", type=int, default=49220)
    a = ap.parse_args()
    os.umask(0o077)
    cont = c.Contador("H")
    p = a.port_base

    def seguro(nome, fn):
        try:
            fn()
        except Exception as e:
            import traceback
            traceback.print_exc()
            cont.check(f"{nome}: sem excecao", False, repr(e)[:300])

    seguro("H1", lambda: h1(a, cont, p))
    seguro("H2", lambda: h2(a, cont, p + 3))
    seguro("H3", lambda: h3(a, cont, p))
    seguro("H4", lambda: h4(a, cont, p + 4))
    seguro("H5", lambda: h5(a, cont, p + 5))
    seguro("H6", lambda: h6(a, cont, p + 6))
    seguro("H7", lambda: h7(a, cont, p + 7))
    seguro("H8", lambda: h8(a, cont, p + 8, p + 9))
    seguro("H9", lambda: h9(a, cont))
    seguro("H10", lambda: h10(a, cont, p + 10))
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
