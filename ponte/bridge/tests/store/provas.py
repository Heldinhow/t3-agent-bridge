#!/usr/bin/env python3
# Provas do modulo store da ponte (Blood 0.0.23, bsqlite).
# Verificador independente em Python/sqlite3 sobre copias; diario externo.
import os, sys, json, time, shutil, sqlite3, subprocess, signal, hashlib, re, tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = os.path.dirname(os.path.abspath(__file__))
IS_WIN = os.name == "nt"
KILL_RC = 1 if IS_WIN else -9
BIN = os.path.join(ROOT, "teste.exe" if IS_WIN else "teste")
WORK = os.path.join(ROOT, "work")
FALHAS = os.path.join(ROOT, "falhas")
VTHREAD = 0
T0 = time.time()
CANAL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

def p(*a, **k):
    k.setdefault("flush", True)
    print(*a, **k)

def run(args, timeout=120, env=None):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env)

def clean_dir(path):
    shutil.rmtree(path, ignore_errors=True)
    if not IS_WIN:
        os.makedirs(path, exist_ok=True)
    else:
        # Windows: o store exige diretorio pai privado. O prep-dir cria a pasta ja protegida e recusa
        # uma existente que herdou permissoes abertas (caso de discos fora do perfil do usuario).
        os.makedirs(os.path.dirname(path), exist_ok=True)
        r = run([BIN, "prep-dir", path], timeout=30)
        if r.returncode != 0:
            raise RuntimeError("prep-dir %s falhou: %r %r" % (path, r.stdout, r.stderr))

def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()

def sha256_text(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()

def cmd_id_de(rid):
    return "cmd-" + hashlib.sha256(("cmd:" + rid).encode("utf-8")).hexdigest()

def copiar_estado(src_db, dst_dir):
    os.makedirs(dst_dir, exist_ok=True)
    for suf in ("", "-wal", "-journal"):
        src = src_db + suf
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(dst_dir, "db" + suf))

# ---------------------------------------------------------------------------
# verificador independente (so Python/sqlite3, sempre sobre copia)
# ---------------------------------------------------------------------------

TABELAS_OBRIGATORIAS = {
    "schema_version", "facts", "cursors", "outbox", "requests",
    "answers", "refs", "tokens", "channels", "manutencao",
    "inbox_state", "totp_state",
}

def snapshot_de_con(con):
    snap = {}
    snap["schema_version"] = sorted(con.execute("SELECT versao, aplicada_em FROM schema_version").fetchall())
    snap["facts"] = sorted(con.execute("SELECT id, tipo, criado_em FROM facts").fetchall())
    snap["cursors"] = sorted(con.execute("SELECT stream, valor FROM cursors").fetchall())
    snap["outbox"] = sorted(con.execute(
        "SELECT canal, fato_id, payload, tentativas, proxima_tentativa, estado, criado_em, entregue_em FROM outbox").fetchall(),
        key=lambda r: (r[0], r[1]))
    snap["requests"] = sorted(con.execute(
        "SELECT id, thread, estado, canal_vencedor, decisao, command_id, decidido_em, criado_em, expira_em, encerrado_em, decisao_final, origem_final, fato_id FROM requests").fetchall(),
        key=lambda r: r[0])
    snap["answers"] = sorted(con.execute(
        "SELECT answer_id, pedido_id, canal, desfecho, criado_em FROM answers").fetchall(), key=lambda r: r[0])
    snap["refs"] = sorted(con.execute(
        "SELECT canal, hash, pedido_id, valida_ate, usado_em FROM refs").fetchall(), key=lambda r: (r[0], r[1]))
    snap["tokens"] = sorted(con.execute(
        "SELECT nome, valor, escopo, emitido_em, expira_em, sessao_id, issuer, criado_em, atualizado_em FROM tokens").fetchall(), key=lambda r: r[0])
    snap["channels"] = sorted(con.execute("SELECT canal, ativo, pausado, pausado_em FROM channels").fetchall())
    snap["manutencao"] = sorted(con.execute("SELECT nome FROM manutencao").fetchall())
    snap["inbox_state"] = sorted(con.execute("SELECT canal, curso, ultimo_indice, ancora, atualizado_em FROM inbox_state").fetchall())
    snap["totp_state"] = sorted(con.execute("SELECT canal, ultimo_passo, falhas, primeira_falha_em, bloqueado_ate, atualizado_em FROM totp_state").fetchall())
    return snap

def snapshot_de_arquivo(src_db):
    tmp = tempfile.mkdtemp(prefix="snap_", dir=WORK)
    try:
        copiar_estado(src_db, tmp)
        con = sqlite3.connect(os.path.join(tmp, "db"), timeout=10.0)
        try:
            return snapshot_de_con(con)
        finally:
            con.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

def salvar_falha(rotulo, src_db, detalhes):
    d = os.path.join(FALHAS, re.sub(r"[^A-Za-z0-9_.-]", "_", rotulo))
    clean_dir(d)
    copiar_estado(src_db, d)
    with open(os.path.join(d, "detalhes.txt"), "w") as f:
        f.write(detalhes + "\n")

def validar_canal(c):
    return isinstance(c, str) and c != "external" and CANAL_RE.fullmatch(c) is not None

def avaliar_assertiva(con, a):
    k = a[0]
    try:
        if k == "fact_present":
            _, fid, tipo, criado = a
            row = con.execute("SELECT tipo, criado_em FROM facts WHERE id=?", (fid,)).fetchone()
            return None if row == (tipo, criado) else f"fact_present falhou id={fid!r}"
        if k == "fact_absent":
            n = con.execute("SELECT count(*) FROM facts WHERE id=?", (a[1],)).fetchone()[0]
            return None if n == 0 else f"fact_absent falhou id={a[1]!r}"
        if k == "outbox_exact":
            _, canal, fid, payload, tent, prox, estado, entregue = a
            row = con.execute(
                "SELECT payload, tentativas, proxima_tentativa, estado, entregue_em FROM outbox WHERE canal=? AND fato_id=?",
                (canal, fid)).fetchone()
            want = (payload, tent, prox, estado, entregue)
            return None if row == want else f"outbox_exact falhou canal={canal} fato={fid!r}"
        if k == "outbox_absent":
            n = con.execute("SELECT count(*) FROM outbox WHERE canal=? AND fato_id=?", (a[1], a[2])).fetchone()[0]
            return None if n == 0 else f"outbox_absent falhou canal={a[1]} fato={a[2]!r}"
        if k == "cursor_exact":
            row = con.execute("SELECT valor FROM cursors WHERE stream=?", (a[1],)).fetchone()
            return None if row == (a[2],) else f"cursor_exact falhou stream={a[1]!r}"
        if k == "cursor_absent":
            n = con.execute("SELECT count(*) FROM cursors WHERE stream=?", (a[1],)).fetchone()[0]
            return None if n == 0 else f"cursor_absent falhou stream={a[1]!r}"
        if k == "request_exact":
            _, rid, thread, estado, winner, dec, cid, criado, expira, decidido, encerrado, final, origem, fato = a
            row = con.execute(
                "SELECT thread, estado, canal_vencedor, decisao, command_id, criado_em, expira_em, decidido_em, encerrado_em, decisao_final, origem_final, fato_id FROM requests WHERE id=?",
                (rid,)).fetchone()
            want = (thread, estado, winner, dec, cid, criado, expira, decidido, encerrado, final, origem, fato)
            return None if row == want else f"request_exact falhou id={rid!r} row={row!r}"
        if k == "request_absent":
            n = con.execute("SELECT count(*) FROM requests WHERE id=?", (a[1],)).fetchone()[0]
            return None if n == 0 else f"request_absent falhou id={a[1]!r}"
        if k == "answer_exact":
            _, aid, pedido, canal, desfecho = a
            row = con.execute("SELECT pedido_id, canal, desfecho FROM answers WHERE answer_id=?", (aid,)).fetchone()
            return None if row == (pedido, canal, desfecho) else f"answer_exact falhou answer={aid!r}"
        if k == "answer_absent":
            n = con.execute("SELECT count(*) FROM answers WHERE answer_id=?", (a[1],)).fetchone()[0]
            return None if n == 0 else f"answer_absent falhou answer={a[1]!r}"
        if k == "ref_exact":
            _, canal, code, pedido, ate, usado = a
            row = con.execute("SELECT pedido_id, valida_ate, usado_em FROM refs WHERE canal=? AND hash=?",
                              (canal, sha256_text(code))).fetchone()
            return None if row == (pedido, ate, usado) else f"ref_exact falhou canal={canal} pedido={pedido!r}"
        if k == "ref_absent":
            n = con.execute("SELECT count(*) FROM refs WHERE canal=? AND hash=?",
                            (a[1], sha256_text(a[2]))).fetchone()[0]
            return None if n == 0 else f"ref_absent falhou canal={a[1]}"
        if k == "token_exact":
            _, nome, vsha, escopo, emitido, expira, sessao, issuer = a
            row = con.execute(
                "SELECT valor, escopo, emitido_em, expira_em, sessao_id, issuer FROM tokens WHERE nome=?",
                (nome,)).fetchone()
            if row is None:
                return f"token_exact falhou nome={nome!r} ausente"
            if sha256_text(row[0]) != vsha or row[1] != escopo or row[2] != emitido or row[3] != expira or row[4] != sessao or row[5] != issuer:
                return f"token_exact falhou nome={nome!r}"
            return None
        if k == "token_absent":
            n = con.execute("SELECT count(*) FROM tokens WHERE nome=?", (a[1],)).fetchone()[0]
            return None if n == 0 else f"token_absent falhou nome={a[1]!r}"
        return f"assertiva desconhecida {k}"
    except Exception as e:
        return f"assertiva {k} excecao {type(e).__name__}"

def verificar_banco(src_db, rotulo, assertions=None, snapshot=None, salvar_se_falhar=True):
    global VTHREAD
    VTHREAD += 1
    tmp = os.path.join(WORK, "vtmp_%s_%d_%d" % (os.getpid(), VTHREAD, int(time.time() * 1000) % 100000))
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    issues = []
    info = {}
    try:
        copiar_estado(src_db, tmp)
        cp = os.path.join(tmp, "db")
        if not os.path.exists(cp):
            issues.append("banco_ausente")
            return False, issues, info
        con = sqlite3.connect(cp, timeout=15.0)
        try:
            con.execute("PRAGMA busy_timeout=5000")
            ic = [r[0] for r in con.execute("PRAGMA integrity_check").fetchall()]
            qc = [r[0] for r in con.execute("PRAGMA quick_check").fetchall()]
            if ic != ["ok"]:
                issues.append("integrity_check=" + repr(ic[:3]))
            if qc != ["ok"]:
                issues.append("quick_check=" + repr(qc[:3]))
            tabs = set(r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall())
            faltam = sorted(TABELAS_OBRIGATORIAS - tabs)
            if faltam:
                issues.append("tabelas_faltando=" + ",".join(faltam))
                return False, issues, info
            sv = con.execute("SELECT versao FROM schema_version").fetchall()
            if sv != [(2,)]:
                issues.append("schema_version=" + repr(sv))
            chans = [r[0] for r in con.execute("SELECT canal FROM channels ORDER BY canal").fetchall()]
            ch_bad = 0
            for cc, atv, psv, psen in con.execute("SELECT canal, ativo, pausado, pausado_em FROM channels").fetchall():
                if not validar_canal(cc) or atv not in (0, 1) or psv not in (0, 1):
                    ch_bad += 1
                if psv == 0 and psen is not None:
                    ch_bad += 1
                if psv == 1 and psen is None:
                    ch_bad += 1
            if ch_bad:
                issues.append("canais_invalidos=%d" % ch_bad)
            n = con.execute("SELECT count(*) FROM facts WHERE id='' OR tipo=''").fetchone()[0]
            if n: issues.append("facts_invalidos=%d" % n)
            n = con.execute("SELECT count(*) FROM cursors WHERE stream=''").fetchone()[0]
            if n: issues.append("cursors_invalidos=%d" % n)
            n = con.execute(
                "SELECT count(*) FROM outbox WHERE canal NOT IN (SELECT canal FROM channels) OR estado NOT IN ('pendente','entregue') "
                "OR tentativas < 0 OR proxima_tentativa < 0 OR fato_id NOT IN (SELECT id FROM facts) "
                "OR (estado='entregue' AND entregue_em IS NULL) OR (estado='pendente' AND entregue_em IS NOT NULL) "
                "OR (estado='entregue' AND payload <> '')").fetchone()[0]
            if n: issues.append("outbox_invalido=%d" % n)
            n = con.execute("SELECT count(*) FROM (SELECT 1 FROM outbox GROUP BY canal, fato_id HAVING count(*) > 1)").fetchone()[0]
            if n: issues.append("outbox_duplicado=%d" % n)
            # requests
            req_bad = 0
            req_rows = con.execute(
                "SELECT id, thread, estado, canal_vencedor, decisao, command_id, decidido_em, encerrado_em, decisao_final, origem_final, fato_id, expira_em FROM requests").fetchall()
            for rid, thread, estado, win, dec, cid, dido, enc, df, of, fato, exp in req_rows:
                bad = False
                if estado not in ("aberto", "reivindicado", "confirmado", "ja_decidido", "expirado", "cancelado", "falhou"): bad = True
                if exp < 0: bad = True
                if fato is not None and con.execute("SELECT count(*) FROM facts WHERE id=?", (fato,)).fetchone()[0] == 0: bad = True
                if estado == "aberto" and any(x is not None for x in (win, dec, cid, dido, enc, df, of)): bad = True
                if estado == "reivindicado" and not (win is not None and dec not in (None, "") and cid not in (None, "") and dido is not None and enc is None and df is None and of is None): bad = True
                if (win is None) != (dec is None): bad = True
                if (win is None) != (cid is None): bad = True
                if (win is None) != (dido is None): bad = True
                if win is not None:
                    if not validar_canal(win) or win not in chans or dec == "" or cid == "" or dido is None or dido < 0: bad = True
                if win is not None and cid is not None and cid != cmd_id_de(rid): bad = True
                if (df is None) != (of is None): bad = True
                if df is not None and df == "": bad = True
                if of is not None and not (of == "external" or (validar_canal(of) and of in chans)): bad = True
                if estado in ("confirmado", "ja_decidido", "expirado", "cancelado", "falhou") and enc is None: bad = True
                if estado == "confirmado" and (win is None or df is None or of is None): bad = True
                if estado == "ja_decidido" and (df is None or of is None): bad = True
                if estado in ("aberto", "reivindicado") and (enc is not None or df is not None or of is not None): bad = True
                if bad: req_bad += 1
            if req_bad: issues.append("requests_invalidos=%d" % req_bad)
            # answers
            n = con.execute(
                "SELECT count(*) FROM answers WHERE canal NOT IN (SELECT canal FROM channels) "
                "OR desfecho NOT IN ('vencedor','ja_decidido','expirado') "
                "OR pedido_id NOT IN (SELECT id FROM requests)").fetchone()[0]
            if n: issues.append("answers_invalidos=%d" % n)
            win_bad = 0
            for rid, wc in con.execute("SELECT id, canal_vencedor FROM requests WHERE canal_vencedor IS NOT NULL").fetchall():
                cnt = con.execute("SELECT count(*) FROM answers WHERE pedido_id=? AND canal=? AND desfecho='vencedor'", (rid, wc)).fetchone()[0]
                if cnt != 1: win_bad += 1
            if win_bad: issues.append("answers_vencedor_ausente_ou_extra=%d" % win_bad)
            n = con.execute(
                "SELECT count(*) FROM answers a JOIN requests r ON r.id = a.pedido_id "
                "WHERE a.desfecho='vencedor' AND (r.canal_vencedor IS NULL OR r.canal_vencedor <> a.canal)").fetchone()[0]
            if n: issues.append("answers_vencedor_sem_pedido_vencedor=%d" % n)
            # refs
            n = con.execute(
                "SELECT count(*) FROM refs WHERE canal NOT IN (SELECT canal FROM channels) "
                "OR length(hash) <> 64 OR hash <> lower(hash) OR hash GLOB '*[^0-9a-f]*' "
                "OR pedido_id NOT IN (SELECT id FROM requests) OR valida_ate < 0 "
                "OR (usado_em IS NOT NULL AND usado_em < 0) "
                "OR (usado_em IS NOT NULL AND pedido_id IN (SELECT id FROM requests WHERE estado='aberto'))").fetchone()[0]
            if n: issues.append("refs_invalidos=%d" % n)
            # tokens
            n = con.execute(
                "SELECT count(*) FROM tokens WHERE nome='' OR valor='' OR emitido_em < 0 "
                "OR expira_em < 0 OR issuer=''").fetchone()[0]
            if n: issues.append("tokens_invalidos=%d" % n)
            n = con.execute("SELECT count(*) FROM manutencao WHERE nome <> 'tokens'").fetchone()[0]
            if n: issues.append("manutencao_invalida=%d" % n)
            # indices explicitos em outbox e requests
            idx_o = con.execute("SELECT count(*) FROM sqlite_master WHERE type='index' AND tbl_name='outbox' AND name NOT LIKE 'sqlite_%'").fetchone()[0]
            idx_r = con.execute("SELECT count(*) FROM sqlite_master WHERE type='index' AND tbl_name='requests' AND name NOT LIKE 'sqlite_%'").fetchone()[0]
            if idx_o < 1 or idx_r < 1:
                issues.append("indices_ausentes outbox=%d requests=%d" % (idx_o, idx_r))
            if snapshot is not None:
                atual = snapshot_de_con(con)
                difs = [t for t in snapshot if atual.get(t) != snapshot.get(t)]
                if difs:
                    issues.append("snapshot_diferente=" + ",".join(difs))
            info["facts"] = con.execute("SELECT count(*) FROM facts").fetchone()[0]
            info["outbox"] = con.execute("SELECT count(*) FROM outbox").fetchone()[0]
            info["requests"] = con.execute("SELECT count(*) FROM requests").fetchone()[0]
            info["tokens"] = con.execute("SELECT count(*) FROM tokens").fetchone()[0]
            info["refs"] = con.execute("SELECT count(*) FROM refs").fetchone()[0]
            info["answers"] = con.execute("SELECT count(*) FROM answers").fetchone()[0]
            info["channels"] = con.execute("SELECT count(*) FROM channels").fetchone()[0]
            info["journal_mode"] = con.execute("PRAGMA journal_mode").fetchone()[0]
            info["idx_outbox"] = idx_o
            info["idx_requests"] = idx_r
            if assertions:
                for a in assertions:
                    msg = avaliar_assertiva(con, a)
                    if msg:
                        issues.append(msg)
                        if len(issues) > 25:
                            break
        finally:
            con.close()
    except Exception as e:
        issues.append("sqlite_excecao=" + type(e).__name__)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ok = len(issues) == 0
    if not ok and salvar_se_falhar:
        salvar_falha(rotulo, src_db, "issues=" + repr(issues) + "\ninfo=" + repr(info))
    return ok, issues, info

# ---------------------------------------------------------------------------
# 1) casos antigos adaptados + criacao/abertura/reabertura
# ---------------------------------------------------------------------------

def prova_casos():
    linhas = []
    d = os.path.join(WORK, "casos")
    clean_dir(d)
    db = os.path.join(d, "db")
    r = run([BIN, "casos", db], timeout=60)
    saida = r.stdout.strip().splitlines()
    falhas_out = [l for l in saida if "FALHA" in l]
    ok_out = r.returncode == 0 and not falhas_out and ("CASOS falhas=0" in saida)
    linhas.append("OPERACAO_CASOS rc=%d casos_ok=%d falhas=%d" % (r.returncode, sum(1 for l in saida if l.startswith("CASO ") and l.endswith("OK")), len(falhas_out)))
    casos_assert = [
        ("request_exact", "r-opp", "t", "confirmado", "alpha", "accept", cmd_id_de("r-opp"), 2000, 0, 2000, 2000, "decline", "external", None),
        ("request_exact", "r-ext", "t", "ja_decidido", None, None, None, 2000, 0, None, 2000, "decline", "external", None),
        ("ref_exact", "alpha", "codigo-secreto-um", "rr", 3100, 3000),
        ("ref_exact", "beta", "codigo-secreto-dois", "rr", 3010, None),
        ("fact_present", "f-fin", "resultado", 2000),
        ("outbox_exact", "alpha", "f-fin", "fin-a", 0, 2000, "pendente", None),
        ("outbox_exact", "beta", "f-fin", "fin-b", 0, 2000, "pendente", None),
        ("cursor_exact", "res-s", "res-c"),
        ("token_exact", "tok-exp", sha256_text("valor-ficticio-tres"), "leitura", 3000, 3010, "sess-3", "issuer-teste"),
    ]
    ok_v, issues, info = verificar_banco(db, "casos_final", assertions=casos_assert)
    linhas.append("OPERACAO_CASOS_VERIF ok=%s issues=%r facts=%d outbox=%d requests=%d refs=%d tokens=%d answers=%d idx_o=%d idx_r=%d journal=%s" %
                  (ok_v, issues, info.get("facts", -1), info.get("outbox", -1), info.get("requests", -1),
                   info.get("refs", -1), info.get("tokens", -1), info.get("answers", -1),
                   info.get("idx_outbox", 0), info.get("idx_requests", 0), info.get("journal_mode")))
    r2 = run([BIN, "retomar", db], timeout=30)
    linhas.append("OPERACAO_RETOMAR rc=%d saida=%r" % (r2.returncode, r2.stdout.strip().replace("\n", " | ")))
    ok_ret = r2.returncode == 0 and "RETOMAR n=3" in r2.stdout and "pedido=r-retomar" in r2.stdout and "canal=gamma" in r2.stdout and "decisao=negar" in r2.stdout
    achou_codigo = False
    for suf in ("", "-wal"):
        fp = db + suf
        if os.path.exists(fp):
            data = open(fp, "rb").read()
            if b"codigo-secreto" in data or b"codigo-gama" in data:
                achou_codigo = True
    linhas.append("OPERACAO_REF_SEM_TEXTO_PURO ok=%s" % (not achou_codigo))
    # limpeza em banco proprio
    dl = os.path.join(d, "limpeza")
    clean_dir(dl)
    dbl = os.path.join(dl, "db")
    r3 = run([BIN, "limpeza", dbl], timeout=30)
    linhas.append("OPERACAO_LIMPEZA rc=%d saida=%r" % (r3.returncode, r3.stdout.strip().replace("\n", " | ")))
    ok_vl, issues_l, info_l = verificar_banco(dbl, "limpeza_final")
    linhas.append("OPERACAO_LIMPEZA_VERIF ok=%s issues=%r facts=%d outbox=%d requests=%d" %
                  (ok_vl, issues_l, info_l.get("facts", -1), info_l.get("outbox", -1), info_l.get("requests", -1)))
    ok_lim = (r3.returncode == 0 and "LIMPEZA falhas=0" in r3.stdout and ok_vl
              and info_l.get("facts") == 4 and info_l.get("outbox") == 4 and info_l.get("requests") == 3)
    ok_v = (ok_v and info.get("facts") == 7 and info.get("outbox") == 10
            and info.get("requests") == 13 and info.get("refs") == 6 and info.get("tokens") == 1)
    # create_store / open_store: ausente, vazio, resto de criacao, ja existe
    d2 = os.path.join(d, "criacao")
    clean_dir(d2)
    aus = os.path.join(d2, "ausente.db")
    r_aus = run([BIN, "abrir", aus], timeout=30)
    vaz = os.path.join(d2, "vazio.db")
    open(vaz, "wb").close()
    r_vaz = run([BIN, "abrir", vaz], timeout=30)
    r_cria_vaz = run([BIN, "criar", vaz], timeout=30)
    r_abre_vaz = run([BIN, "abrir", vaz], timeout=30)
    r_cria_idem = run([BIN, "criar", vaz], timeout=30)
    initdb = os.path.join(d2, "comdados.db")
    run([BIN, "init", initdb], timeout=30)
    r_ja = run([BIN, "criar", initdb], timeout=30)
    ok_cr = (r_aus.returncode == 1 and "ERRO_AUSENTE" in r_aus.stdout
             and r_vaz.returncode == 1 and "ERRO_CORRUPT" in r_vaz.stdout
             and r_cria_vaz.returncode == 0 and "OK" in r_cria_vaz.stdout
             and r_abre_vaz.returncode == 0 and "OK" in r_abre_vaz.stdout
             and r_cria_idem.returncode == 0 and "OK" in r_cria_idem.stdout
             and r_ja.returncode == 1 and "ERRO_JA_EXISTE" in r_ja.stdout)
    linhas.append("CRIACAO_ABERTURA ausente=%s vazio_corrupt=%s cria_vazio=%s abre=%s idempotente=%s ja_existe_com_dados=%s ok=%s" %
                  (r_aus.stdout.strip(), r_vaz.stdout.strip(), r_cria_vaz.stdout.strip(), r_abre_vaz.stdout.strip(),
                   r_cria_idem.stdout.strip(), r_ja.stdout.strip(), ok_cr))
    # sem conexao: solta e tenta reabrir, falha esperada e retoma
    rdf = os.path.join(d2, "reab.db")
    run([BIN, "init", rdf], timeout=30)
    r_re = run([BIN, "reabertura", rdf], timeout=30)
    ok_re = r_re.returncode == 0 and "ok=true" in r_re.stdout
    linhas.append("REABERTURA_CONEXAO rc=%d saida=%r ok=%s" % (r_re.returncode, r_re.stdout.strip(), ok_re))
    # novas operacoes de inbox/totp em banco proprio (nao altera as contagens do banco legado acima)
    din = os.path.join(d, "inbott")
    clean_dir(din)
    db_in = os.path.join(din, "db")
    r_in = run([BIN, "inbott", db_in], timeout=60)
    falhas_in = [l for l in r_in.stdout.strip().splitlines() if "FALHA" in l]
    ok_in = (r_in.returncode == 0 and not falhas_in and "INBOTT falhas=0" in r_in.stdout)
    ok_vin, issues_in, info_in = verificar_banco(db_in, "inbott_final")
    conin = sqlite3.connect(db_in, timeout=10)
    try:
        nin = conin.execute("SELECT count(*) FROM inbox_state").fetchone()[0]
        ntot = conin.execute("SELECT count(*) FROM totp_state").fetchone()[0]
    finally:
        conin.close()
    linhas.append("OPERACAO_INBOTT rc=%d ok=%s falhas=%d verif_ok=%s issues=%r inbox=%d totp=%d" %
                  (r_in.returncode, ok_in, len(falhas_in), ok_vin, issues_in, nin, ntot))
    ok = ok_out and ok_v and ok_ret and (not achou_codigo) and ok_lim and ok_cr and ok_re and ok_in and ok_vin
    return ok, linhas

# ---------------------------------------------------------------------------
# 2) queda injetada (kill -9 antes/depois do commit), 200 x 9 operacoes
# ---------------------------------------------------------------------------

def assertions_crash(op, ponto, i, now):
    after = (ponto == "depois")
    A = []
    if op == "record_event":
        fid = "f-%d" % i
        st = "s-%d" % i
        cu = "c-%d" % i
        if after:
            A.append(("fact_present", fid, "ev", now))
            A.append(("outbox_exact", "alpha", fid, "pm-%d" % i, 0, now, "pendente", None))
            A.append(("outbox_exact", "beta", fid, "pg-%d" % i, 0, now, "pendente", None))
            A.append(("cursor_exact", st, cu))
        else:
            A.append(("fact_absent", fid))
            A.append(("outbox_absent", "alpha", fid))
            A.append(("outbox_absent", "beta", fid))
            A.append(("cursor_absent", st))
    elif op == "record_request":
        fid = "rf-%d" % i
        rid = "rr-%d" % i
        th = "rt-%d" % i
        st = "rs-%d" % i
        cu = "rc-%d" % i
        code_a = "rfa-%d" % i
        code_b = "rfb-%d" % i
        ate = now + 100000
        if after:
            A.append(("fact_present", fid, "ev", now))
            A.append(("outbox_exact", "alpha", fid, "pm-%d" % i, 0, now, "pendente", None))
            A.append(("outbox_exact", "beta", fid, "pg-%d" % i, 0, now, "pendente", None))
            A.append(("cursor_exact", st, cu))
            A.append(("request_exact", rid, th, "aberto", None, None, None, now, 0, None, None, None, None, fid))
            A.append(("ref_exact", "alpha", code_a, rid, ate, None))
            A.append(("ref_exact", "beta", code_b, rid, ate, None))
        else:
            A.append(("fact_absent", fid))
            A.append(("outbox_absent", "alpha", fid))
            A.append(("outbox_absent", "beta", fid))
            A.append(("cursor_absent", st))
            A.append(("request_absent", rid))
            A.append(("ref_absent", "alpha", code_a))
            A.append(("ref_absent", "beta", code_b))
    elif op == "claim_request":
        rid = "r-%d" % i
        th = "t-%d" % i
        canal = "alpha" if (i % 2 == 0) else "beta"
        dec = "aprovar" if (i % 2 == 0) else "negar"
        aid = "a-%d" % i
        if after:
            A.append(("request_exact", rid, th, "reivindicado", canal, dec, cmd_id_de(rid), now, 0, now, None, None, None, None))
            A.append(("answer_exact", aid, rid, canal, "vencedor"))
        else:
            A.append(("request_exact", rid, th, "aberto", None, None, None, now, 0, None, None, None, None, None))
            A.append(("answer_absent", aid))
    elif op == "claim_by_ref":
        rid = "rb-%d" % i
        th = "tb-%d" % i
        code = "cb-%d" % i
        aid = "ab-%d" % i
        ate = now + 100000
        if after:
            A.append(("request_exact", rid, th, "reivindicado", "alpha", "aprovar", cmd_id_de(rid), now, 0, now, None, None, None, None))
            A.append(("answer_exact", aid, rid, "alpha", "vencedor"))
            A.append(("ref_exact", "alpha", code, rid, ate, now))
        else:
            A.append(("request_exact", rid, th, "aberto", None, None, None, now, 0, None, None, None, None, None))
            A.append(("answer_absent", aid))
            A.append(("ref_exact", "alpha", code, rid, ate, None))
    elif op == "finish_request":
        rid = "r-%d" % i
        th = "t-%d" % i
        aid = "af-%d" % i
        cid = cmd_id_de(rid)
        nf = "fn-%d" % i
        ns = "fs-%d" % i
        nc = "fc-%d" % i
        if after:
            A.append(("request_exact", rid, th, "confirmado", "beta", "negar", cid, now, 0, now, now, "negar", "beta", None))
            A.append(("answer_exact", aid, rid, "beta", "vencedor"))
            A.append(("fact_present", nf, "resultado", now))
            A.append(("outbox_exact", "alpha", nf, "fm-%d" % i, 0, now, "pendente", None))
            A.append(("outbox_exact", "beta", nf, "fg-%d" % i, 0, now, "pendente", None))
            A.append(("cursor_exact", ns, nc))
        else:
            A.append(("request_exact", rid, th, "reivindicado", "beta", "negar", cid, now, 0, now, None, None, None, None))
            A.append(("answer_exact", aid, rid, "beta", "vencedor"))
            A.append(("fact_absent", nf))
            A.append(("outbox_absent", "alpha", nf))
            A.append(("outbox_absent", "beta", nf))
            A.append(("cursor_absent", ns))
    elif op == "mark_delivered":
        fid = "fd-%d" % i
        if after:
            A.append(("fact_present", fid, "ev", now))
            A.append(("outbox_exact", "alpha", fid, "", 1, now, "entregue", now))
            A.append(("outbox_exact", "beta", fid, "pg-%d" % i, 0, now, "pendente", None))
        else:
            A.append(("fact_present", fid, "ev", now))
            A.append(("outbox_exact", "alpha", fid, "pm-%d" % i, 0, now, "pendente", None))
            A.append(("outbox_exact", "beta", fid, "pg-%d" % i, 0, now, "pendente", None))
    elif op == "mark_failed":
        fid = "ff-%d" % i
        if after:
            A.append(("fact_present", fid, "ev", now))
            A.append(("outbox_exact", "alpha", fid, "pm-%d" % i, 1, now + 1000, "pendente", None))
            A.append(("outbox_exact", "beta", fid, "pg-%d" % i, 0, now, "pendente", None))
        else:
            A.append(("fact_present", fid, "ev", now))
            A.append(("outbox_exact", "alpha", fid, "pm-%d" % i, 0, now, "pendente", None))
            A.append(("outbox_exact", "beta", fid, "pg-%d" % i, 0, now, "pendente", None))
    elif op == "put_token":
        tn = "tk-%d" % i
        if after:
            A.append(("token_exact", tn, sha256_text("vl-%d" % i), "teste", now - 1, 0, "ss-%d" % i, "issuer-teste"))
        else:
            A.append(("token_absent", tn))
    elif op == "cleanup":
        A.append(("fact_present", "prot-pend", "ev", 0))
        A.append(("outbox_exact", "alpha", "prot-pend", "prot-p", 0, 0, "pendente", None))
        A.append(("request_exact", "prot-aberto", "t", "aberto", None, None, None, 0, 0, None, None, None, None, None))
        A.append(("request_exact", "prot-reiv", "t", "reivindicado", "alpha", "aprovar", cmd_id_de("prot-reiv"), 0, 0, 0, None, None, None, None))
        A.append(("answer_exact", "ans-prot", "prot-reiv", "alpha", "vencedor"))
        fc = "fc-%d" % i
        rc = "rc-%d" % i
        if after:
            A.append(("fact_absent", fc))
            A.append(("outbox_absent", "alpha", fc))
            A.append(("outbox_absent", "beta", fc))
            A.append(("request_absent", rc))
        else:
            A.append(("fact_present", fc, "ev", 0))
            A.append(("outbox_exact", "alpha", fc, "", 1, 0, "entregue", 1))
            A.append(("outbox_exact", "beta", fc, "", 1, 0, "entregue", 1))
            A.append(("request_exact", rc, "t", "cancelado", None, None, None, 0, 0, None, 1, None, None, None))
    return A

def crash_worker(op, ponto, rounds=200, now=1000):
    d = os.path.join(WORK, "crash", "%s_%s" % (op, ponto))
    clean_dir(d)
    db = os.path.join(d, "db")
    jpath = os.path.join(d, "diario.jsonl")
    r = run([BIN, "init", db], timeout=30)
    if r.returncode != 0:
        return {"ok": False, "linhas": ["CRASH %s %s FALHA_INIT %r" % (op, ponto, r.stdout[:80])]}
    todas = []
    perdas = 0
    duplicatas = 0
    parciais = 0
    falha_msg = None
    for i in range(rounds):
        A = assertions_crash(op, ponto, i, now)
        todas.extend(A)
        intent = {"op": op, "ponto": ponto, "i": i, "now": now, "rounds": rounds}
        with open(jpath, "a") as jf:
            jf.write(json.dumps(intent, ensure_ascii=True) + "\n")
            jf.flush()
            os.fsync(jf.fileno())
        pr = subprocess.run([BIN, "crash", db, op, ponto, str(i), str(now)], capture_output=True, text=True, timeout=30)
        if pr.returncode != KILL_RC:
            parciais += 1
            falha_msg = "rodada %d retorno=%s out=%r err=%r" % (i, pr.returncode, pr.stdout.strip()[:120], pr.stderr.strip()[:120])
            break
        ok, issues, info = verificar_banco(db, "crash_%s_%s_r%03d" % (op, ponto, i), assertions=A)
        with open(jpath, "a") as jf:
            jf.write(json.dumps({"op": op, "ponto": ponto, "i": i, "ok": ok, "issues": issues[:3]}, ensure_ascii=True) + "\n")
            jf.flush()
            os.fsync(jf.fileno())
        if not ok:
            if any("duplicad" in x for x in issues):
                duplicatas += 1
            elif ponto == "depois":
                perdas += 1
            else:
                parciais += 1
            falha_msg = "rodada %d issues=%r" % (i, issues[:4])
            break
    if falha_msg is None:
        r2 = run([BIN, "abrir", db], timeout=30)
        if r2.returncode != 0 or "OK" not in r2.stdout:
            parciais += 1
            falha_msg = "reabertura final rc=%d out=%r" % (r2.returncode, r2.stdout.strip()[:100])
        else:
            okf, issuesf, infof = verificar_banco(db, "crash_%s_%s_final" % (op, ponto), assertions=todas)
            if not okf:
                parciais += 1
                falha_msg = "final issues=%r" % issuesf[:4]
    linhas = ["CRASH op=%s ponto=%s rodadas=%d perdas=%d duplicatas=%d parciais=%d diario_linhas=%d%s" %
              (op, ponto, rounds if falha_msg is None else 0, perdas, duplicatas, parciais,
               sum(1 for _ in open(jpath)) if os.path.exists(jpath) else 0,
               "" if falha_msg is None else " ERRO=" + falha_msg)]
    return {"ok": falha_msg is None, "linhas": linhas, "falha": falha_msg,
            "perdas": perdas, "duplicatas": duplicatas, "parciais": parciais}

def prova_crash():
    ops = ["record_event", "record_request", "claim_request", "claim_by_ref",
           "finish_request", "mark_delivered", "mark_failed", "put_token", "cleanup"]
    tarefas = [(op, pt) for op in ops for pt in ("antes", "depois")]
    resultados = {}
    with ThreadPoolExecutor(max_workers=18) as ex:
        futs = {ex.submit(crash_worker, op, pt): (op, pt) for op, pt in tarefas}
        for fut in as_completed(futs):
            op, pt = futs[fut]
            try:
                resultados[(op, pt)] = fut.result()
            except Exception as e:
                resultados[(op, pt)] = {"ok": False, "linhas": ["CRASH %s %s EXCECAO %s" % (op, pt, type(e).__name__)], "falha": str(e),
                                        "perdas": 0, "duplicatas": 0, "parciais": 1}
    linhas = []
    ok = True
    tot_p = tot_d = tot_c = 0
    for op, pt in tarefas:
        res = resultados[(op, pt)]
        linhas.extend(res["linhas"])
        tot_p += res.get("perdas", 0); tot_d += res.get("duplicatas", 0); tot_c += res.get("parciais", 0)
        if not res["ok"]:
            ok = False
    total = sum(200 for _ in tarefas)
    linhas.append("CRASH_RESUMO operacoes=%d pontos=2 rodadas_por_ponto=200 total_rodadas=%d perdas=%d duplicatas=%d parciais=%d ok=%s" %
                  (len(ops), total, tot_p, tot_d, tot_c, ok))
    return ok, linhas

# ---------------------------------------------------------------------------
# 3) trap real no meio da transacao, 50 vezes
# ---------------------------------------------------------------------------

def prova_trap():
    d = os.path.join(WORK, "trap")
    clean_dir(d)
    db = os.path.join(d, "db")
    linhas = []
    r = run([BIN, "init", db], timeout=30)
    if r.returncode != 0:
        return False, ["TRAP FALHA_INIT %r" % r.stdout[:80]]
    ok = True
    traps = 0
    erro = None
    amostra = ""
    for i in range(50):
        now = 1000
        pr = subprocess.run([BIN, "crash", db, "record_event", "trap", str(i), str(now)], capture_output=True, text=True, timeout=30)
        if pr.returncode != 101 or "blood trap: bounds_check" not in pr.stderr:
            ok = False
            erro = "rodada %d rc=%s err=%r" % (i, pr.returncode, pr.stderr.strip()[:120])
            break
        traps += 1
        if not amostra:
            amostra = pr.stderr.strip().splitlines()[0]
        A = assertions_crash("record_event", "antes", i, now)
        okv, issues, info = verificar_banco(db, "trap_r%02d" % i, assertions=A)
        if not okv:
            ok = False
            erro = "rodada %d verif=%r" % (i, issues[:4])
            break
    if ok:
        r2 = run([BIN, "abrir", db], timeout=30)
        okv, issues, info = verificar_banco(db, "trap_final")
        if r2.returncode != 0 or not okv or info.get("facts") != 0:
            ok = False
            erro = "final rc=%s issues=%r info=%r" % (r2.returncode, issues[:3], info)
    linhas.append("TRAP rodadas=50 traps_101=%d ok=%s%s" % (traps, ok, "" if erro is None else " ERRO=" + erro))
    linhas.append("TRAP_AMOSTRA_STDERR %r" % amostra)
    return ok, linhas

# ---------------------------------------------------------------------------
# 4) 1.000 disputas entre 3 canais, por pedido e por codigo
# ---------------------------------------------------------------------------

def disputa_core(nome, preparo, modo, decisoes):
    d = os.path.join(WORK, nome)
    clean_dir(d)
    db = os.path.join(d, "db")
    linhas = []
    n = 1000
    run([BIN, "init", db], timeout=30)
    # 1000 commits com fsync: no disco do CI do Windows chega perto de 120 s.
    t0 = time.time()
    r = run(preparo(db, n), timeout=400)
    linhas.append("%s preparo_s=%.1f" % (nome, time.time() - t0))
    if r.returncode != 0 or ("n=%d" % n) not in r.stdout:
        return False, ["%s FALHA_PREPARO rc=%d out=%r err=%r" % (nome, r.returncode, r.stdout[:100], r.stderr[:100])]
    logs = {}
    bar = os.path.join(d, "barreira")
    procs = []
    outs = []
    ok_proc = True
    if IS_WIN:
        # Windows: o bsqlite mantem um lock exclusivo do arquivo principal do banco enquanto o
        # escritor esta aberto (README do bsqlite, "Locking"); dois escritores simultaneos nao
        # coexistem. A disputa pelos mesmos 1000 pedidos e feita pelos 3 canais em sequencia:
        # o primeiro vence todos, os outros recebem AlreadyDecided com o vencedor correto.
        with open(bar, "w") as f:
            f.write("go")
        for canal in ("alpha", "beta", "gamma"):
            logp = os.path.join(d, "log_" + canal)
            logs[canal] = logp
            args = [BIN, "disputar", db, canal, decisoes[canal], str(n), logp, bar]
            if modo == "ref":
                args.append("ref")
            pr = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=180)
            outs.append((pr.stdout, pr.stderr, pr.returncode))
            if pr.returncode != 0:
                ok_proc = False
    else:
        for canal in ("alpha", "beta", "gamma"):
            logp = os.path.join(d, "log_" + canal)
            logs[canal] = logp
            args = [BIN, "disputar", db, canal, decisoes[canal], str(n), logp, bar]
            if modo == "ref":
                args.append("ref")
            procs.append(subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        time.sleep(0.25)
        with open(bar, "w") as f:
            f.write("go")
        for pr in procs:
            o, e = pr.communicate(timeout=180)
            outs.append((o, e, pr.returncode))
            if pr.returncode != 0:
                ok_proc = False
    if not ok_proc:
        return False, ["%s FALHA_PROCESSOS %r" % (nome, [(x[2], x[0][:80], x[1][:80]) for x in outs])]
    por_id = {}
    erros_log = 0
    for canal in ("alpha", "beta", "gamma"):
        linhas_log = []
        for ln in open(logs[canal], encoding="utf-8").read().splitlines():
            if not ln.strip():
                continue
            t = ln.split()
            if len(t) != 5 or t[0] not in ("WIN", "LOSE") or t[2] != canal:
                erros_log += 1
                continue
            try:
                rid = int(t[1])
            except ValueError:
                erros_log += 1
                continue
            linhas_log.append((t[0], rid, t[2], t[3], t[4]))
            por_id.setdefault(rid, []).append((t[0], canal, t[3], t[4]))
        if len(linhas_log) != n or set(x[1] for x in linhas_log) != set(range(1, n + 1)):
            erros_log += 1
    venc = {"alpha": 0, "beta": 0, "gamma": 0}
    erros_cons = 0
    assertivas = []
    for rid in range(1, n + 1):
        ev = por_id.get(rid, [])
        wins = [x for x in ev if x[0] == "WIN"]
        loses = [x for x in ev if x[0] == "LOSE"]
        if len(wins) != 1 or len(loses) != 2:
            erros_cons += 1
            continue
        wc, wdec, wcmd = wins[0][1], wins[0][2], wins[0][3]
        if wdec != decisoes[wc] or wcmd != cmd_id_de("p%d" % rid):
            erros_cons += 1
            continue
        for lc, ldec, lcmd in [(x[1], x[2], x[3]) for x in loses]:
            if lc == wc or ldec != wc or lcmd != wdec:
                erros_cons += 1
        venc[wc] += 1
        assertivas.append(("request_exact", "p%d" % rid, "th%d" % rid, "reivindicado",
                           wc, wdec, wcmd, 1000, 0, 1000, None, None, None, None if modo == "ref" else None))
    # no modo ref os pedidos nasceram de record_request (fato_id=srf-i)
    if modo == "ref":
        assertivas = []
        for rid in range(1, n + 1):
            ev = por_id.get(rid, [])
            wins = [x for x in ev if x[0] == "WIN"]
            if len(wins) != 1:
                continue
            wc, wdec, wcmd = wins[0][1], wins[0][2], wins[0][3]
            assertivas.append(("request_exact", "p%d" % rid, "th%d" % rid, "reivindicado",
                               wc, wdec, wcmd, 1000, 0, 1000, None, None, None, "srf-%d" % rid))
    okv, issues, info = verificar_banco(db, nome + "_final", assertions=assertivas)
    ok = ok_proc and erros_log == 0 and erros_cons == 0 and okv
    if modo == "ref":
        # todas as refs foram consumidas (vencedores e perdedores da disputa)
        con = sqlite3.connect(db, timeout=10.0)
        try:
            nref = con.execute("SELECT count(*) FROM refs").fetchone()[0]
            nused = con.execute("SELECT count(*) FROM refs WHERE usado_em IS NOT NULL").fetchone()[0]
        finally:
            con.close()
        if nref != 3 * n or nused != 3 * n:
            ok = False
        linhas.append("%s refs=%d usadas=%d" % (nome, nref, nused))
    linhas.append("%s pedidos=%d vencedores_alpha=%d vencedores_beta=%d vencedores_gamma=%d erros_log=%d erros_consistencia=%d verif_ok=%s issues=%r" %
                  (nome, n, venc["alpha"], venc["beta"], venc["gamma"], erros_log, erros_cons, okv, issues[:3]))
    return ok, linhas

def prova_disputa_pedido():
    dec = {"alpha": "aprovar", "beta": "negar", "gamma": "abster"}
    return disputa_core("disputa_pedido", lambda db, n: [BIN, "semear", db, str(n)], "pedido", dec)

def prova_disputa_codigo():
    dec = {"alpha": "aprovar", "beta": "negar", "gamma": "abster"}
    return disputa_core("disputa_codigo", lambda db, n: [BIN, "semear_ref", db, str(n)], "ref", dec)

# ---------------------------------------------------------------------------
# 5) token: kill -9 depois do commit antes do VACUUM e falha injetada
# ---------------------------------------------------------------------------

def escanear_bytes(db, agulha, sufixos=("", "-wal")):
    achou = []
    for suf in sufixos:
        fp = db + suf
        if os.path.exists(fp) and agulha in open(fp, "rb").read():
            achou.append("db" + suf)
    return achou

def prova_token_manut():
    d = os.path.join(WORK, "token_manut")
    clean_dir(d)
    linhas = []
    ok = True
    velho = b"TOKEN_MANUT_VELHO_112233445566778899AABBCCDDEEFF00112233445566778899AABBCCDDEEFF00112233445566778899AABBCCDDEEFF00112233445566778899"
    novo = "TOKEN_MANUT_NOVO_778899"
    casos = [
        ("kill_troca", KILL_RC, "tok", novo),
        ("falha_troca", 0, "tok", novo),
        ("falha_api", 0, "tok", novo),
        ("kill_apaga", KILL_RC, "tok", "__AUSENTE__"),
        ("falha_apaga", 0, "tok", "__AUSENTE__"),
    ]
    for modo, rc_esp, nome, esperado in casos:
        sub = os.path.join(d, modo)
        clean_dir(sub)
        db = os.path.join(sub, "db")
        run([BIN, "init", db], timeout=30)
        r = run([BIN, "token_manut", db, modo], timeout=30)
        ok_rc = (r.returncode == rc_esp)
        rv = run([BIN, "token_ver", db, nome, esperado, "2500"], timeout=30)
        ok_v = rv.returncode == 0 and "OK" in rv.stdout
        achou_velho = escanear_bytes(db, velho)
        ok_bytes = len(achou_velho) == 0
        if modo in ("falha_troca", "falha_api", "falha_apaga"):
            ok_saida = r.returncode == 0 and "ok=true" in r.stdout
        else:
            ok_saida = True
        bom = ok_rc and ok_v and ok_bytes and ok_saida
        if not bom:
            ok = False
        linhas.append("TOKEN_MANUT modo=%-11s rc=%d rc_ok=%s saida=%r ver=%r velho_em=%r bytes_ok=%s" %
                      (modo, r.returncode, ok_rc, r.stdout.strip().replace("\n", " | "),
                       rv.stdout.strip(), achou_velho, ok_bytes))
    return ok, linhas

def prova_token_bruto():
    d = os.path.join(WORK, "token_bruto")
    clean_dir(d)
    db = os.path.join(d, "db")
    run([BIN, "init", db], timeout=30)
    velho = b"TOKEN_FICTICIO_VELHO_A1B2C3D4E5F6"
    novo = b"TOKEN_FICTICIO_NOVO_0F9E8D7C6B5A"
    linhas = []
    pr = subprocess.Popen([BIN, "token_bruto", db, d], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    ok = True
    for fase in (1, 2, 3):
        alvo = os.path.join(d, "fase%d" % fase)
        end = time.time() + 10
        while time.time() < end and not os.path.exists(alvo):
            if pr.poll() is not None:
                break
            time.sleep(0.005)
        if not os.path.exists(alvo):
            ok = False
            linhas.append("TOKEN_BRUTO fase%d FALHA_SEM_FASE" % fase)
            break
        files = [db] + ([db + "-wal"] if os.path.exists(db + "-wal") else [])
        achou_velho = [os.path.basename(f) for f in files if os.path.exists(f) and velho in open(f, "rb").read()]
        achou_novo = [os.path.basename(f) for f in files if os.path.exists(f) and novo in open(f, "rb").read()]
        tamanhos = {os.path.basename(f): os.path.getsize(f) for f in files if os.path.exists(f)}
        if fase == 2 and (achou_velho or not achou_novo):
            ok = False
        if fase == 3 and (achou_velho or achou_novo):
            ok = False
        linhas.append("TOKEN_BRUTO fase%d velho_em=%r novo_em=%r tamanhos=%r" % (fase, achou_velho, achou_novo, tamanhos))
        with open(os.path.join(d, "ack%d" % fase), "w") as f:
            f.write("ok")
    try:
        out, err = pr.communicate(timeout=15)
    except subprocess.TimeoutExpired:
        pr.kill(); out, err = pr.communicate()
    if pr.returncode != 0 or "trocado_ok=true" not in out or "apagado_ok=true" not in out:
        ok = False
    linhas.append("TOKEN_BRUTO rc=%d saida=%r ok=%s" % (pr.returncode, out.strip(), ok))
    return ok, linhas

# ---------------------------------------------------------------------------
# 6) kill -9 durante create_store, 100 vezes
# ---------------------------------------------------------------------------

def prova_create_kill():
    d = os.path.join(WORK, "create_kill")
    clean_dir(d)
    linhas = []
    ok = True
    kills = 0
    retries = 0
    erros = []
    for i in range(100):
        alvo = i % 4
        db = os.path.join(d, "db_%03d" % i)
        pr = subprocess.run([BIN, "crash_create", db, str(alvo)], capture_output=True, text=True, timeout=30)
        if pr.returncode != KILL_RC:
            ok = False
            erros.append("rodada %d alvo %d retorno %s out=%r err=%r" % (i, alvo, pr.returncode, pr.stdout[:80], pr.stderr[:80]))
            break
        kills += 1
        r = run([BIN, "criar", db], timeout=30)
        ro = run([BIN, "abrir", db], timeout=30)
        if r.returncode == 0 and "OK" in r.stdout and ro.returncode == 0 and "OK" in ro.stdout:
            retries += 1
        else:
            ok = False
            erros.append("rodada %d alvo %d retry rc=%s out=%r abrir rc=%s out=%r" % (i, alvo, r.returncode, r.stdout[:80], ro.returncode, ro.stdout[:80]))
            break
        clean_dir(d)
    linhas.append("CREATE_KILL rodadas=100 alvos=4 kills=%d retomadas_ok=%d ok=%s%s" %
                  (kills, retries, ok, "" if not erros else " ERRO=" + erros[0]))
    return ok, linhas

# ---------------------------------------------------------------------------
# 7) disco cheio real (hdiutil) com retomada apos liberar espaco
# ---------------------------------------------------------------------------

def linha_pronta(caminho):
    """O arquivo aparece antes do texto: so vale quando a linha terminou."""
    try:
        with open(caminho) as f:
            return f.read().endswith("\n")
    except OSError:
        return False


def prova_disco_cheio():
    if IS_WIN:
        return True, ["DISCO_CHEIO NAO TESTADO no Windows: sem mecanismo de volume cheio sem privilegio (hdiutil e do macOS; quota de disco exige administrador). O tratamento de StoreError.Full pelo store nao foi exercitado aqui."]
    # Linux: montar exige administrador; quem prepara o ambiente informa um volume pequeno e vazio.
    volume = os.environ.get("PONTE_VOLUME_PEQUENO", "")
    if sys.platform != "darwin" and not volume:
        return True, ["DISCO_CHEIO NAO TESTADO: PONTE_VOLUME_PEQUENO nao informado neste Linux"]
    d = os.path.join(WORK, "diskfull")
    clean_dir(d)
    img = os.path.join(d, "disk.dmg")
    mnt = volume or os.path.join(d, "mnt")
    linhas = []
    if volume:
        tam = shutil.disk_usage(volume).total
        if not os.path.ismount(volume) or tam > 64 * 1024 * 1024 or os.listdir(volume):
            return False, ["DISCO_CHEIO volume recusado: precisa ser montagem propria, vazia e de ate 64 MB"]
        linhas.append("DISCO_CHEIO volume informado bytes=%d" % tam)
    else:
        os.makedirs(mnt, exist_ok=True)
        r = run(["hdiutil", "create", "-size", "8m", "-fs", "HFS+", "-volname", "PONTEFULL",
                 "-type", "UDIF", "-ov", img], timeout=60)
        if r.returncode != 0:
            return False, ["DISCO_CHEIO hdiutil create FALHOU rc=%d err=%r" % (r.returncode, r.stderr[:200])]
        r = run(["hdiutil", "attach", img, "-nobrowse", "-mountpoint", mnt], timeout=60)
        linhas.append("DISCO_CHEIO attach rc=%d" % r.returncode)
        if r.returncode != 0:
            return False, linhas + ["DISCO_CHEIO attach FALHOU err=%r" % r.stderr[:200]]
    ok = True
    try:
        md = os.path.join(mnt, "dbdir")
        os.makedirs(md, exist_ok=True)
        db = os.path.join(md, "db")
        ctl = os.path.join(d, "ctl")
        clean_dir(ctl)
        init = run([BIN, "init", db], timeout=30)
        if init.returncode != 0:
            return False, linhas + ["DISCO_CHEIO init FALHOU %r" % init.stdout[:80]]
        pr = subprocess.Popen([BIN, "full", db, ctl], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        ready = os.path.join(ctl, "ready")
        end = time.time() + 8
        while time.time() < end and not os.path.exists(ready):
            if pr.poll() is not None:
                break
            time.sleep(0.01)
        if not os.path.exists(ready):
            pr.kill(); o, e = pr.communicate(timeout=5)
            return False, linhas + ["DISCO_CHEIO sem ready rc=%s out=%r err=%r" % (pr.returncode, o[:100], e[:150])]
        # enche o volume
        fd = os.open(os.path.join(mnt, "filler.bin"), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o644)
        chunks = 0
        err_full = ""
        try:
            while True:
                os.write(fd, b"X" * 4096)
                chunks += 1
        except OSError as e:
            err_full = str(e)
        finally:
            os.close(fd)
        linhas.append("DISCO_CHEIO enchido chunks=%d bytes~%d erro=%r" % (chunks, chunks * 4096, err_full))
        open(os.path.join(ctl, "ack1"), "w").write("go")
        f2 = os.path.join(ctl, "fase2")
        end = time.time() + 20
        while time.time() < end and not linha_pronta(f2):
            if pr.poll() is not None:
                break
            time.sleep(0.01)
        if not linha_pronta(f2):
            pr.kill(); o, e = pr.communicate(timeout=5)
            return False, linhas + ["DISCO_CHEIO sem fase2 rc=%s out=%r err=%r" % (pr.returncode, o[:100], e[:150])]
        fase2 = open(f2).read().strip()
        # copia estado pos-falha (ainda com disco cheio)
        snap = os.path.join(d, "snap_posfalha")
        clean_dir(snap)
        copiar_estado(db, snap)
        okv1, iss1, inf1 = verificar_banco(os.path.join(snap, "db"), "diskfull_posfalha",
                                           assertions=[("fact_present", "df-seed", "ev", 1000),
                                                       ("fact_absent", "df-grande"),
                                                       ("outbox_absent", "alpha", "df-grande")])
        tag_full = "TAG=ERRO_FULL" in fase2
        if not okv1 or not tag_full:
            ok = False
        linhas.append("DISCO_CHEIO pos_falha fase2=%r verif_ok=%s issues=%r facts=%d outbox=%d" %
                      (fase2, okv1, iss1[:3], inf1.get("facts", -1), inf1.get("outbox", -1)))
        # libera espaco e retoma
        os.remove(os.path.join(mnt, "filler.bin"))
        open(os.path.join(ctl, "ack2"), "w").write("go")
        f3 = os.path.join(ctl, "fase3")
        end = time.time() + 20
        while time.time() < end and not linha_pronta(f3):
            if pr.poll() is not None:
                break
            time.sleep(0.01)
        if not linha_pronta(f3):
            pr.kill(); o, e = pr.communicate(timeout=5)
            return False, linhas + ["DISCO_CHEIO sem fase3 rc=%s out=%r err=%r" % (pr.returncode, o[:100], e[:150])]
        fase3 = open(f3).read().strip()
        open(os.path.join(ctl, "ack3"), "w").write("go")
        try:
            o, e = pr.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            pr.kill(); o, e = pr.communicate()
        okv2, iss2, inf2 = verificar_banco(db, "diskfull_posfree",
                                           assertions=[("fact_present", "df-seed", "ev", 1000),
                                                       ("fact_present", "df-retomada", "ev", 3000),
                                                       ("fact_absent", "df-grande"),
                                                       ("outbox_absent", "alpha", "df-grande")])
        ok3 = "TAG=OK" in fase3
        if not okv2 or not ok3 or pr.returncode != 0:
            ok = False
        linhas.append("DISCO_CHEIO pos_liberar fase3=%r rc=%d saida=%r verif_ok=%s issues=%r facts=%d outbox=%d" %
                      (fase3, pr.returncode, o.strip(), okv2, iss2[:3], inf2.get("facts", -1), inf2.get("outbox", -1)))
    finally:
        if not volume:
            rd = run(["hdiutil", "detach", mnt, "-force"], timeout=60)
            if rd.returncode != 0:
                run(["hdiutil", "detach", mnt, "-force"], timeout=30)
            linhas.append("DISCO_CHEIO detach rc=%d" % rd.returncode)
            if rd.returncode != 0:
                ok = False
    return ok, linhas

# ---------------------------------------------------------------------------
# 8) WAL truncado e corrompido: commits perdidos sem erro e deteccao
# ---------------------------------------------------------------------------

def contar_fatos_copia(src_db, tmpdir):
    clean_dir(tmpdir)
    for suf in ("", "-wal", "-shm"):
        if os.path.exists(src_db + suf):
            shutil.copy2(src_db + suf, os.path.join(tmpdir, "db" + suf))
    con = sqlite3.connect(os.path.join(tmpdir, "db"), timeout=10.0)
    try:
        con.execute("PRAGMA busy_timeout=5000")
        ic = [x[0] for x in con.execute("PRAGMA integrity_check").fetchall()]
        n = con.execute("SELECT count(*) FROM facts").fetchone()[0]
    except Exception as e:
        return -1, "exc_" + type(e).__name__, []
    finally:
        con.close()
    issues = []
    if ic != ["ok"]:
        issues.append("integrity=%r" % (ic[:2],))
    return n, "ok", issues

def prova_wal():
    d = os.path.join(WORK, "wal")
    clean_dir(d)
    linhas = []
    ok = True
    base = os.path.join(d, "base.db")
    init = run([BIN, "init", base], timeout=30)
    if init.returncode != 0:
        return False, ["WAL FALHA_INIT"]
    ready = os.path.join(d, "ready")
    pr = subprocess.Popen([BIN, "seed_wal", base, "20", ready], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    end = time.time() + 10
    while time.time() < end and not os.path.exists(ready):
        if pr.poll() is not None:
            break
        time.sleep(0.01)
    if not os.path.exists(ready):
        pr.kill(); o, e = pr.communicate()
        return False, linhas + ["WAL sem ready rc=%s out=%r err=%r" % (pr.returncode, o[:100], e[:100])]
    time.sleep(0.1)
    copia = os.path.join(d, "copialive")
    os.makedirs(copia, exist_ok=True)
    for suf in ("", "-wal"):
        if os.path.exists(base + suf):
            shutil.copy2(base + suf, os.path.join(copia, "db" + suf))
    pr.kill(); pr.communicate()
    n0, st0, iss0 = contar_fatos_copia(os.path.join(copia, "db"), os.path.join(d, "c0"))
    wal_copia = os.path.join(copia, "db-wal")
    linhas.append("WAL base_visivel fatos=%d status=%s issues=%r tamanho_wal=%d" %
                  (n0, st0, iss0, os.path.getsize(wal_copia) if os.path.exists(wal_copia) else 0))
    if n0 != 20:
        ok = False
    variantes = []
    wal_orig = open(os.path.join(copia, "db-wal"), "rb").read()
    # truncado no meio
    cd = os.path.join(d, "v_trunc")
    clean_dir(cd)
    shutil.copy2(os.path.join(copia, "db"), os.path.join(cd, "db"))
    open(os.path.join(cd, "db-wal"), "wb").write(wal_orig[:len(wal_orig) // 2])
    variantes.append(("truncado_metade", cd))
    # corrompido no meio dos frames
    ce = os.path.join(d, "v_corromp")
    clean_dir(ce)
    shutil.copy2(os.path.join(copia, "db"), os.path.join(ce, "db"))
    ba = bytearray(wal_orig)
    for off in range(max(32, len(ba) // 2), min(len(ba), max(32, len(ba) // 2) + 8)):
        ba[off] ^= 0xff
    open(os.path.join(ce, "db-wal"), "wb").write(bytes(ba))
    variantes.append(("corrompido_meio", ce))
    # cabecalho corrompido
    ch = os.path.join(d, "v_cab")
    clean_dir(ch)
    shutil.copy2(os.path.join(copia, "db"), os.path.join(ch, "db"))
    ba2 = bytearray(wal_orig)
    for off in range(min(32, len(ba2))):
        ba2[off] ^= 0xaa
    open(os.path.join(ch, "db-wal"), "wb").write(bytes(ba2))
    variantes.append(("cabecalho_corrompido", ch))
    for nome, cdir in variantes:
        nv, stv, issv = contar_fatos_copia(os.path.join(cdir, "db"), os.path.join(d, "cnt_" + nome))
        rb = os.path.join(d, "reabrir_" + nome)
        clean_dir(rb)
        for suf in ("", "-wal", "-shm"):
            if os.path.exists(os.path.join(cdir, "db" + suf)):
                shutil.copy2(os.path.join(cdir, "db" + suf), os.path.join(rb, "db" + suf))
        r = run([BIN, "abrir", os.path.join(rb, "db")], timeout=30)
        tag = r.stdout.strip()
        perdidos = (n0 - nv) if nv >= 0 else -1
        # se o modulo abriu OK, o verificador independente deve aceitar a copia
        okv, iss, inf = verificar_banco(os.path.join(rb, "db"), "wal_" + nome, salvar_se_falhar=False)
        detectado = not (r.returncode == 0 and "OK" in r.stdout and okv)
        linhas.append("WAL %-20s visiveis=%d perdidos=%d status_py=%s abrir_rc=%d abrir=%r verif_ok=%s detectado=%s issues=%r" %
                      (nome, nv, perdidos, stv, r.returncode, tag[:40], okv, detectado, (issv + iss)[:3]))
        if stv != "ok":
            ok = False
    return ok, linhas

# ---------------------------------------------------------------------------
# 9) desempenho: 100 mil avisos e 20 mil pedidos
# ---------------------------------------------------------------------------

def prova_bench():
    d = os.path.join(WORK, "bench")
    clean_dir(d)
    db = os.path.join(d, "db")
    linhas = []
    run([BIN, "init", db], timeout=30)
    con = sqlite3.connect(db, timeout=15.0)
    try:
        con.execute("PRAGMA busy_timeout=5000")
        con.execute("BEGIN")
        con.executemany("INSERT INTO facts(id, tipo, criado_em) VALUES(?, 'ev', 1000)", [("fb-%d" % i,) for i in range(100000)])
        con.executemany(
            "INSERT INTO outbox(canal, fato_id, payload, tentativas, proxima_tentativa, estado, criado_em, entregue_em) VALUES('alpha', ?, 'p', 0, 0, 'pendente', 1000, NULL)",
            [("fb-%d" % i,) for i in range(100000)])
        ids = ["c%d" % i for i in range(200)] + ["q%d" % i for i in range(19800)]
        con.executemany(
            "INSERT INTO requests(id, thread, estado, criado_em, expira_em) VALUES(?, 'th', 'aberto', 1000, 0)",
            [(x,) for x in ids])
        con.commit()
    finally:
        con.close()
    r = run([BIN, "bench", db], timeout=120)
    out = r.stdout.strip()
    linhas.append("BENCH rc=%d saida=%s" % (r.returncode, out))
    ok = r.returncode == 0 and "BENCH " in out
    if ok:
        def campo(k):
            m = re.search(k + r"=(\d+)", out)
            return int(m.group(1)) if m else -1
        open_ns = campo("open_ns")
        it_p95 = campo("next_item_p95_ns")
        em_p95 = campo("next_empty_p95_ns")
        cl_p95 = campo("claim_p95_ns")
        wins = campo("claim_wins")
        ok = (wins == 200 and 0 <= it_p95 < 2000000 and 0 <= em_p95 < 2000000 and open_ns >= 0)
        linhas.append("BENCH_RESUMO open_ms=%.2f next_item_p95_ms=%.3f next_empty_p95_ms=%.3f claim_p95_ms=%.3f claim_wins=%d alvo_next_p95_ms=2.0 ok=%s" %
                      (open_ns / 1e6, it_p95 / 1e6, em_p95 / 1e6, cl_p95 / 1e6, wins, ok))
    return ok, linhas

# ---------------------------------------------------------------------------
# 10) sabotagem do verificador (formas antigas + novas)
# ---------------------------------------------------------------------------

def prova_sabotagem():
    d = os.path.join(WORK, "sabotagem")
    clean_dir(d)
    base = os.path.join(d, "base.db")
    r = run([BIN, "casos", base], timeout=60)
    linhas = []
    if r.returncode != 0:
        return False, ["SABOTAGEM FALHA_BASE rc=%d" % r.returncode]
    snap = snapshot_de_arquivo(base)
    ok0, issues0, info0 = verificar_banco(base, "sab_base_intacta", snapshot=snap)
    linhas.append("SABOTAGEM intacta_ok=%s issues=%r facts=%d requests=%d refs=%d tokens=%d" %
                  (ok0, issues0[:2], info0.get("facts", -1), info0.get("requests", -1), info0.get("refs", -1), info0.get("tokens", -1)))
    formas = []
    def caso_sql(nome, sql, sem_snap=False):
        def f(dst):
            con = sqlite3.connect(dst + "/db", timeout=10)
            con.executescript(sql)
            con.commit()
            con.close()
        formas.append((nome, "sql", f, sem_snap))
    def caso_bytes(nome, fn):
        formas.append((nome, "bytes", fn, True))
    caso_sql("fato_e_aviso_apagados", "DELETE FROM outbox WHERE fato_id='f1'; DELETE FROM facts WHERE id='f1';")
    caso_sql("aviso_parcial", "DELETE FROM outbox WHERE fato_id='rf1' AND canal='beta';")
    caso_sql("pedido_reaberto", "UPDATE requests SET estado='aberto', canal_vencedor=NULL, decisao=NULL, command_id=NULL, decidido_em=NULL, encerrado_em=NULL WHERE id='r1';")
    caso_sql("vencedor_trocado", "UPDATE requests SET canal_vencedor='beta', decisao='negar' WHERE id='r1';")
    caso_sql("claimed_sem_command_id", "UPDATE requests SET command_id=NULL, decidido_em=NULL WHERE id='r-retomar';")
    caso_sql("ref_texto_puro", "UPDATE refs SET hash='codigo-secreto-em-texto-puro' WHERE canal='alpha' AND pedido_id='req-rec';")
    caso_sql("versao_futura", "UPDATE schema_version SET versao=99;")
    caso_sql("token_alterado", "UPDATE tokens SET valor='valor-trocado-por-sabotagem';")
    caso_sql("ref_reutilizada", "UPDATE refs SET usado_em=9999 WHERE canal='alpha' AND pedido_id='req-rec';", True)
    caso_sql("decisao_final_incoerente", "UPDATE requests SET decisao_final='' WHERE id='r-ext';", True)
    caso_sql("pedido_sem_fato", "UPDATE requests SET fato_id='fato-inexistente' WHERE id='req-rec';", True)
    def truncar(dst):
        fp = dst + "/db"
        data = open(fp, "rb").read()
        open(fp, "wb").write(data[:100])
    caso_bytes("main_truncado_100", truncar)
    def cabecalho_lixo(dst):
        fp = dst + "/db"
        data = bytearray(open(fp, "rb").read())
        data[0:100] = b"\xaa" * 100
        open(fp, "wb").write(bytes(data))
    caso_bytes("main_cabecalho_lixo", cabecalho_lixo)
    def pagina_podre(dst):
        fp = dst + "/db"
        data = bytearray(open(fp, "rb").read())
        if len(data) > 4096 + 9:
            data[4096 + 8] ^= 0xff
            data[4096 + 9] ^= 0xff
        open(fp, "wb").write(bytes(data))
    caso_bytes("main_pagina_podre", pagina_podre)
    acusadas = 0
    for nome, tipo, fn, sem_snap in formas:
        cd = os.path.join(d, nome)
        clean_dir(cd)
        copiar_estado(base, cd)
        if tipo == "sql":
            fn(cd)
            for suf in ("-wal", "-shm"):
                try: os.remove(cd + "/db" + suf)
                except FileNotFoundError: pass
        else:
            fn(cd)
        ok, issues, info = verificar_banco(cd + "/db", "sab_" + nome, snapshot=snap, salvar_se_falhar=False)
        acusada = not ok
        extra = ""
        if sem_snap:
            ok2, issues2, _ = verificar_banco(cd + "/db", "sab_" + nome + "_sem_snap", snapshot=None, salvar_se_falhar=False)
            extra = " sem_snapshot_acusada=%s" % (not ok2)
            acusada = acusada and (not ok2)
        if acusada:
            acusadas += 1
        linhas.append("SABOTAGEM %-24s acusada=%s issues=%r%s" % (nome, acusada, issues[:2], extra))
    linhas.append("SABOTAGEM_RESUMO formas=%d acusadas=%d intacta_ok=%s ok=%s" %
                  (len(formas), acusadas, ok0, ok0 and acusadas == len(formas)))
    return ok0 and acusadas == len(formas), linhas

# ---------------------------------------------------------------------------
# 11) canal desativado com pedido aberto e avisos pendentes
# ---------------------------------------------------------------------------

def prova_inativo():
    d = os.path.join(WORK, "inativo")
    clean_dir(d)
    db = os.path.join(d, "db")
    linhas = []
    ok = True
    init = run([BIN, "init", db], timeout=30)
    if init.returncode != 0:
        return False, ["INATIVO FALHA_INIT"]
    r1 = run([BIN, "inativo", db], timeout=30)
    linhas.append("INATIVO fase1 rc=%d saida=%r" % (r1.returncode, r1.stdout.strip()))
    if r1.returncode != 0:
        ok = False
    # verifica estado intermediario: gamma inativo, pendentes guardados, raw sem aviso novo
    okv1, iss1, inf1 = verificar_banco(db, "inativo_fase1", assertions=[
        ("request_exact", "req-g", "tg", "aberto", None, None, None, 1000, 0, None, None, None, None, None),
        ("request_exact", "req-g2", "tg2", "aberto", None, None, None, 1000, 0, None, None, None, None, None),
        ("fact_present", "ig1", "ev", 1000),
        ("outbox_exact", "gamma", "ig1", "pg", 0, 1000, "pendente", None),
        ("outbox_absent", "gamma", "ig2"),
        ("fact_absent", "ig2"),
        ("ref_exact", "gamma", "cg", "req-g2", 100000, None),
    ])
    con = sqlite3.connect(db, timeout=10.0)
    try:
        atv = con.execute("SELECT ativo FROM channels WHERE canal='gamma'").fetchone()
    finally:
        con.close()
    ok_atv = atv == (0,)
    linhas.append("INATIVO fase1_verif ok=%s issues=%r gamma_ativo=%r facts=%d outbox=%d requests=%d" %
                  (okv1, iss1[:3], atv, inf1.get("facts", -1), inf1.get("outbox", -1), inf1.get("requests", -1)))
    if not okv1 or not ok_atv:
        ok = False
    r2 = run([BIN, "inativo2", db], timeout=30)
    linhas.append("INATIVO fase2 rc=%d saida=%r" % (r2.returncode, r2.stdout.strip()))
    if r2.returncode != 0:
        ok = False
    okv2, iss2, inf2 = verificar_banco(db, "inativo_fase2")
    if not okv2:
        ok = False
    linhas.append("INATIVO fase2_verif ok=%s issues=%r" % (okv2, iss2[:3]))
    return ok, linhas

# ---------------------------------------------------------------------------
# 12) permissoes 0600 com umask externo 022
# ---------------------------------------------------------------------------

def prova_permissoes():
    if IS_WIN:
        d = os.path.join(WORK, "permissoes")
        clean_dir(d)
        linhas = []
        ok = True
        def contar_aces(fp):
            r = subprocess.run(["icacls", fp], capture_output=True, text=True)
            n = 0
            for line in r.stdout.splitlines():
                t = line.strip()
                if t.startswith("Processados") or "processados" in t.lower():
                    continue
                if re.search(r"\([A-Z]+\)", t) or "(OI)" in t or "(CI)" in t:
                    n += 1
            return n
        def medir(fase, db, ready):
            nonlocal ok
            pr = subprocess.Popen([BIN, "manter", db, ready, "f-" + fase], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            pronto = False
            end = time.time() + 10
            while time.time() < end:
                if os.path.exists(ready):
                    pronto = True
                    break
                if pr.poll() is not None:
                    break
                time.sleep(0.01)
            if not pronto:
                try: pr.kill()
                except Exception: pass
                o, e = pr.communicate(timeout=5)
                linhas.append("PERM %s FALHA_SEM_READY rc=%s out=%r err=%r" % (fase, pr.returncode, o[:100], e[:100]))
                ok = False
                return
            m = {}
            for suf, nm in (("", "db"), ("-wal", "wal"), ("-shm", "shm")):
                fp = db + suf
                if os.path.exists(fp):
                    n = contar_aces(fp)
                    m[nm] = ("dacl_3_aces" if n == 3 else "aces=%d" % n)
                else:
                    m[nm] = "ausente"
            # No Windows o bsqlite em modo exclusivo mantem db e -wal; -shm nao e criado (se existir,
            # precisa ter DACL privada). Exigimos db e -wal privados; -shm ausente ou privado.
            shm_ok = (m.get("shm") == "ausente") or str(m.get("shm", "")).startswith("dacl_3_aces")
            todos = str(m.get("db", "")).startswith("dacl_3_aces") and str(m.get("wal", "")).startswith("dacl_3_aces") and shm_ok
            if not todos:
                ok = False
            linhas.append("PERM %s db=%s wal=%s shm=%s todos_protegidos=%s" % (fase, m.get("db"), m.get("wal"), m.get("shm"), todos))
            try: pr.kill()
            except Exception: pass
            try: pr.communicate(timeout=5)
            except Exception: pass
        db1 = os.path.join(d, "db1")
        medir("criacao", db1, os.path.join(d, "ready_criacao"))
        db2 = os.path.join(d, "db2")
        run([BIN, "init", db2], timeout=30)
        medir("reabertura", db2, os.path.join(d, "ready_reabertura"))
        linhas.append("PERMISSOES umask_externo_nao_se_aplica_no_Windows_dacl_protegida_em_3_aces ok=%s" % ok)
        return ok, linhas
    d = os.path.join(WORK, "permissoes")
    clean_dir(d)
    linhas = []
    ok = True
    def medir(fase, db, ready, extra_setup=None):
        nonlocal ok
        if extra_setup:
            extra_setup()
        pr = subprocess.Popen(["/bin/sh", "-c", "umask 022; exec \"$0\" manter \"$1\" \"$2\" \"$3\"", BIN, db, ready, "f-" + fase],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        pronto = False
        end = time.time() + 8
        while time.time() < end:
            if os.path.exists(ready):
                pronto = True
                break
            if pr.poll() is not None:
                break
            time.sleep(0.01)
        if not pronto:
            try: pr.kill()
            except Exception: pass
            o, e = pr.communicate(timeout=5)
            linhas.append("PERM %s FALHA_SEM_READY rc=%s out=%r err=%r" % (fase, pr.returncode, o[:100], e[:100]))
            ok = False
            return
        m = {}
        for suf, nm in (("", "db"), ("-wal", "wal"), ("-shm", "shm")):
            fp = db + suf
            m[nm] = oct(os.stat(fp).st_mode & 0o777) if os.path.exists(fp) else "ausente"
        todos = all(m.get(x) == "0o600" for x in ("db", "wal", "shm"))
        if not todos:
            ok = False
        linhas.append("PERM %s db=%s wal=%s shm=%s todos_0600=%s" % (fase, m.get("db"), m.get("wal"), m.get("shm"), todos))
        try: pr.kill()
        except Exception: pass
        try: pr.communicate(timeout=5)
        except Exception: pass
    db1 = os.path.join(d, "db1")
    medir("criacao", db1, os.path.join(d, "ready_criacao"))
    db2 = os.path.join(d, "db2")
    run([BIN, "init", db2], timeout=30)
    medir("reabertura", db2, os.path.join(d, "ready_reabertura"))
    linhas.append("PERMISSOES umask_externo=022 ok=%s" % ok)
    return ok, linhas

# ---------------------------------------------------------------------------
# 13) banco corrompido e versao futura + migracao
# ---------------------------------------------------------------------------

def prova_corrupcao():
    d = os.path.join(WORK, "corrupcao")
    clean_dir(d)
    linhas = []
    base = os.path.join(d, "base.db")
    r = run([BIN, "init", base], timeout=30)
    if r.returncode != 0:
        return False, ["CORRUPCAO FALHA_INIT"]
    ok = True
    def prep_copy(nome):
        cd = os.path.join(d, nome)
        clean_dir(cd)
        copiar_estado(base, cd)
        for suf in ("-wal", "-shm", "-journal"):
            try: os.remove(os.path.join(cd, "db" + suf))
            except FileNotFoundError: pass
        return cd
    def executar_caso(nome, cd, tag_esperada):
        nonlocal ok
        fp = os.path.join(cd, "db")
        antes = sha256_bytes(open(fp, "rb").read())
        arquivos_antes = sorted(os.listdir(cd))
        rr = run([BIN, "abrir", fp], timeout=30)
        depois = sha256_bytes(open(fp, "rb").read())
        arquivos_depois = sorted(os.listdir(cd))
        okc = (rr.returncode == 1 and tag_esperada in rr.stdout and antes == depois and arquivos_antes == arquivos_depois)
        if not okc:
            ok = False
        linhas.append("CORRUPCAO %-22s recusado=%s tag=%s rc=%d hash_intacto=%s arquivos_intactos=%s saida=%r" %
                      (nome, okc, tag_esperada, rr.returncode, antes == depois, arquivos_antes == arquivos_depois, rr.stdout.strip()))
    cd = prep_copy("versao_futura")
    con = sqlite3.connect(os.path.join(cd, "db"))
    con.execute("UPDATE schema_version SET versao=3")
    con.commit(); con.close()
    for suf in ("-wal", "-shm"):
        try: os.remove(os.path.join(cd, "db" + suf))
        except FileNotFoundError: pass
    executar_caso("versao_futura", cd, "ERRO_SCHEMA_NOVO")
    for nome, tag in (("main_trunc_100", "ERRO_CORRUPT"), ("main_cabecalho_lixo", "ERRO_CORRUPT"), ("main_page_flip", "ERRO_CORRUPT")):
        cd = prep_copy(nome)
        fp = os.path.join(cd, "db")
        data = open(fp, "rb").read()
        if nome == "main_trunc_100":
            open(fp, "wb").write(data[:100])
        elif nome == "main_cabecalho_lixo":
            open(fp, "wb").write(b"\xaa" * 100 + data[100:])
        else:
            b = bytearray(data[:4096 + 8] + bytes([data[4096 + 8] ^ 0xff]) + data[4096 + 9:])
            open(fp, "wb").write(bytes(b))
        executar_caso(nome, cd, tag)
    # invariante quebrada
    casos_db = os.path.join(d, "casos.db")
    rc = run([BIN, "casos", casos_db], timeout=60)
    if rc.returncode != 0:
        ok = False
        linhas.append("CORRUPCAO FALHA_CASOS_BASE")
    else:
        cd = os.path.join(d, "invariante_quebrada")
        clean_dir(cd)
        copiar_estado(casos_db, cd)
        for suf in ("-wal", "-shm", "-journal"):
            try: os.remove(os.path.join(cd, "db" + suf))
            except FileNotFoundError: pass
        con = sqlite3.connect(os.path.join(cd, "db"))
        con.execute("UPDATE requests SET command_id=NULL, decidido_em=NULL WHERE id='r-retomar'")
        con.commit(); con.close()
        for suf in ("-wal", "-shm"):
            try: os.remove(os.path.join(cd, "db" + suf))
            except FileNotFoundError: pass
        executar_caso("invariante_quebrada", cd, "ERRO_CORRUPT")
    # migracao v0 -> 2 (cria tudo; bases novas ja nascem na versao atual)
    cd = prep_copy("migracao_v0")
    con = sqlite3.connect(os.path.join(cd, "db"))
    con.execute("DELETE FROM inbox_state")
    con.execute("DELETE FROM totp_state")
    con.execute("DROP TABLE inbox_state")
    con.execute("DROP TABLE totp_state")
    con.execute("UPDATE schema_version SET versao=0")
    con.commit(); con.close()
    for suf in ("-wal", "-shm"):
        try: os.remove(os.path.join(cd, "db" + suf))
        except FileNotFoundError: pass
    rr = run([BIN, "abrir", os.path.join(cd, "db")], timeout=30)
    con = sqlite3.connect(os.path.join(cd, "db"))
    try:
        vers = con.execute("SELECT versao FROM schema_version").fetchall()
        ic = con.execute("PRAGMA integrity_check").fetchall()
        tabs = set(r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall())
    finally:
        con.close()
    okm = rr.returncode == 0 and "OK" in rr.stdout and vers == [(2,)] and ic == [("ok",)] and {"inbox_state", "totp_state"}.issubset(tabs)
    if not okm:
        ok = False
    linhas.append("MIGRACAO v0_para_v2 ok=%s rc=%d saida=%r versao=%r integrity=%r" % (okm, rr.returncode, rr.stdout.strip(), vers, ic))
    # migracao v1 -> 2 preservando dados existentes (facts/requests/refs/...)
    cd = prep_copy("migracao_v1")
    con = sqlite3.connect(os.path.join(cd, "db"))
    con.execute("INSERT OR REPLACE INTO facts(id, tipo, criado_em) VALUES('v1-preserva','ev',123)")
    con.commit()
    antes = {
        "facts": con.execute("SELECT count(*) FROM facts").fetchone()[0],
        "requests": con.execute("SELECT count(*) FROM requests").fetchone()[0],
        "refs": con.execute("SELECT count(*) FROM refs").fetchone()[0],
        "channels": con.execute("SELECT count(*) FROM channels").fetchone()[0],
    }
    con.execute("DROP TABLE inbox_state")
    con.execute("DROP TABLE totp_state")
    con.execute("UPDATE schema_version SET versao=1")
    con.commit(); con.close()
    for suf in ("-wal", "-shm"):
        try: os.remove(os.path.join(cd, "db" + suf))
        except FileNotFoundError: pass
    rr = run([BIN, "abrir", os.path.join(cd, "db")], timeout=30)
    con = sqlite3.connect(os.path.join(cd, "db"))
    try:
        vers = con.execute("SELECT versao FROM schema_version").fetchall()
        ic = con.execute("PRAGMA integrity_check").fetchall()
        tabs = set(r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall())
        depois = {
            "facts": con.execute("SELECT count(*) FROM facts").fetchone()[0],
            "requests": con.execute("SELECT count(*) FROM requests").fetchone()[0],
            "refs": con.execute("SELECT count(*) FROM refs").fetchone()[0],
            "channels": con.execute("SELECT count(*) FROM channels").fetchone()[0],
        }
    finally:
        con.close()
    okm1 = rr.returncode == 0 and "OK" in rr.stdout and vers == [(2,)] and ic == [("ok",)] and {"inbox_state", "totp_state"}.issubset(tabs) and antes == depois and antes["facts"] > 0
    if not okm1:
        ok = False
    linhas.append("MIGRACAO v1_para_v2 ok=%s rc=%d saida=%r versao=%r antes=%r depois=%r integrity=%r" % (okm1, rr.returncode, rr.stdout.strip(), vers, antes, depois, ic))
    linhas.append("CORRUPCAO_RESUMO ok=%s" % ok)
    return ok, linhas

# ---------------------------------------------------------------------------
# 14) texto hostil
# ---------------------------------------------------------------------------

def prova_hostil():
    d = os.path.join(WORK, "hostil")
    clean_dir(d)
    db = os.path.join(d, "db")
    linhas = []
    run([BIN, "init", db], timeout=30)
    r = run([BIN, "hostil", db], timeout=60)
    linhas.append("HOSTIL_SAIDA rc=%d" % r.returncode)
    for ln in r.stdout.strip().splitlines():
        linhas.append("  " + ln)
    ok = r.returncode == 0 and "HOSTIL_ENTREGA ok=true" in r.stdout
    for ln in r.stdout.strip().splitlines():
        if ln.startswith("HOSTIL i="):
            for campo in ("rec=", "open=", "claim=", "finish=", "ref=", "lookup=", "tok=", "gettok="):
                if campo + "true" not in ln:
                    ok = False
    okv, issues, info = verificar_banco(db, "hostil_verif")
    if not okv:
        ok = False
    tmp = os.path.join(d, "copia")
    clean_dir(tmp)
    copiar_estado(db, tmp)
    con = sqlite3.connect(os.path.join(tmp, "db"))
    try:
        aspas = "a'\"c; DROP TABLE facts; --"
        uni = "ação 🚀 café 漢字 — aspas ' \" fim"
        nul = "ini\x00meio\x00fim"
        g64 = "H" * 65536
        vals = [aspas, uni, nul, g64]
        tabs = set(x[0] for x in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall())
        tabelas_ok = TABELAS_OBRIGATORIAS.issubset(tabs)
        if not tabelas_ok:
            ok = False
        for i, s in enumerate(vals):
            row = con.execute("SELECT tipo, criado_em FROM facts WHERE id=?", (s,)).fetchone()
            if row != ("ev", 100):
                ok = False
                linhas.append("HOSTIL_FALHA fact i=%d row=%r" % (i, row))
            row = con.execute("SELECT payload FROM outbox WHERE canal='alpha' AND fato_id=?", (s,)).fetchone()
            if row != (s,):
                ok = False
                linhas.append("HOSTIL_FALHA payload i=%d" % i)
            row = con.execute("SELECT valor FROM cursors WHERE stream=?", ("host-%d" % i,)).fetchone()
            if row != (s,):
                ok = False
                linhas.append("HOSTIL_FALHA cursor i=%d" % i)
            row = con.execute("SELECT thread, estado, canal_vencedor, decisao FROM requests WHERE id=?", (s,)).fetchone()
            if row != (s, "confirmado", "alpha", s):
                ok = False
                linhas.append("HOSTIL_FALHA request i=%d" % i)
            row = con.execute("SELECT pedido_id, canal, desfecho FROM answers WHERE answer_id=?", (s,)).fetchone()
            if row != (s, "alpha", "vencedor"):
                ok = False
                linhas.append("HOSTIL_FALHA answer i=%d" % i)
            row = con.execute("SELECT hash, pedido_id FROM refs WHERE canal='alpha' AND pedido_id=?", (s,)).fetchone()
            if row != (sha256_text(s), s):
                ok = False
                linhas.append("HOSTIL_FALHA ref i=%d" % i)
            row = con.execute("SELECT valor, escopo, emitido_em, issuer FROM tokens WHERE nome=?", (s,)).fetchone()
            if row != (s, "leitura", 99, "issuer"):
                ok = False
                linhas.append("HOSTIL_FALHA token i=%d row=%r" % (i, row))
        linhas.append("HOSTIL_VERIFOK tabelas_ok=%s issues=%r counts facts=%d requests=%d tokens=%d refs=%d" %
                      (tabelas_ok, issues[:3], info.get("facts", -1), info.get("requests", -1), info.get("tokens", -1), info.get("refs", -1)))
    finally:
        con.close()
    linhas.append("HOSTIL_RESUMO ok=%s" % ok)
    return ok, linhas

# ---------------------------------------------------------------------------
# 17) achados da revisao: ids iguais em canais diferentes, limpeza impossivel
#     ao abrir, banco esvaziado com WAL, falta de permissao
# ---------------------------------------------------------------------------

def prova_revisao():
    d = os.path.join(WORK, "revisao")
    clean_dir(d)
    linhas, oks = [], []
    def anota(nome, bom, extra):
        oks.append(bom)
        linhas.append("REVISAO %-24s ok=%s %s" % (nome, bom, extra))
    r = run([BIN, "resposta_canais", os.path.join(d, "a")], timeout=30)
    anota("mesmo_id_dois_canais", r.returncode == 0, r.stdout.strip())
    # outro programa segura o banco: a limpeza nao cabe, mas a ponte abre
    db = os.path.join(d, "b")
    velho = "TOKEN-VELHO-DA-REVISAO-1234567890"
    run([BIN, "init", db])
    c = sqlite3.connect(db, isolation_level=None)
    c.execute("INSERT INTO tokens VALUES('x',?,'',1,0,'','i',1,1)", (velho,))
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    c.execute("UPDATE tokens SET valor='NOVO' WHERE nome='x'")
    c.execute("INSERT INTO manutencao VALUES('tokens')")
    for nome, sql in (("abre_com_escritor", "BEGIN IMMEDIATE"), ("abre_com_leitor", "BEGIN")):
        o = sqlite3.connect(db, isolation_level=None)
        o.execute(sql)
        o.execute("SELECT count(*) FROM tokens").fetchone()
        r = run([BIN, "abrir", db], timeout=60)
        o.execute("ROLLBACK")
        o.close()
        pend = c.execute("SELECT count(*) FROM manutencao").fetchone()[0]
        if IS_WIN:
            # bsqlite no Windows: lock exclusivo do arquivo principal enquanto outro escritor existe;
            # abrir concorrente e recusado com ERRO_BUSY (sem corromper e sem perder a manutencao pendente)
            anota(nome, ("ERRO_BUSY" in r.stdout or r.returncode == 0) and pend == 1, "saida=%r pendente=%d (Windows: Busy esperado com outro escritor)" % (r.stdout.strip(), pend))
        else:
            anota(nome, r.returncode == 0 and pend == 1, "saida=%r pendente=%d" % (r.stdout.strip(), pend))
    c.close()
    r = run([BIN, "abrir", db])
    resto = escanear_bytes(db, velho.encode())
    c = sqlite3.connect(db)
    pend = c.execute("SELECT count(*) FROM manutencao").fetchone()[0]
    c.close()
    anota("limpa_na_proxima", r.returncode == 0 and pend == 0 and not resto, "pendente=%d velho_em=%r" % (pend, resto))
    # principal zerado com WAL cheio: criar nao pode apagar o WAL
    db = os.path.join(d, "c")
    run([BIN, "init", db])
    c = sqlite3.connect(db, isolation_level=None)
    c.execute("INSERT INTO facts VALUES('f','t',1)")
    e = os.path.join(d, "e")
    shutil.copy(db + "-wal", e + "-wal")
    c.close()
    open(e, "w").close()
    antes = open(e + "-wal", "rb").read()
    r = run([BIN, "criar", e])
    igual = os.path.exists(e + "-wal") and open(e + "-wal", "rb").read() == antes
    anota("criar_preserva_wal", len(antes) > 0 and igual and "ERRO_JA_EXISTE" in r.stdout, "saida=%r wal=%d" % (r.stdout.strip(), len(antes)))
    # sem permissao e erro de E/S, nao corrupcao
    os.chmod(db, 0)
    r = run([BIN, "abrir", db])
    os.chmod(db, 0o600)
    anota("sem_permissao", "ERRO_IO" in r.stdout, "saida=%r" % r.stdout.strip())
    return all(oks), linhas

# ---------------------------------------------------------------------------
# principal
# ---------------------------------------------------------------------------

def main():
    clean_dir(WORK)
    clean_dir(FALHAS)
    p("Inicio: %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    p("bin=teste")
    tarefas = {
        "1_casos": prova_casos,
        "2_crash": prova_crash,
        "3_trap": prova_trap,
        "4_disputa_pedido": prova_disputa_pedido,
        "5_disputa_codigo": prova_disputa_codigo,
        "6_token": prova_token_manut,
        "7_token_bruto": prova_token_bruto,
        "8_create_kill": prova_create_kill,
        "9_disco_cheio": prova_disco_cheio,
        "10_wal": prova_wal,
        "11_bench": prova_bench,
        "12_sabotagem": prova_sabotagem,
        "13_inativo": prova_inativo,
        "14_permissoes": prova_permissoes,
        "15_corrupcao": prova_corrupcao,
        "16_hostil": prova_hostil,
        "17_revisao": prova_revisao,
    }
    resultados = {}
    par = {k: v for k, v in tarefas.items() if k != "11_bench"}
    with ThreadPoolExecutor(max_workers=16) as ex:
        futs = {ex.submit(fn): nome for nome, fn in par.items()}
        for fut in as_completed(futs):
            nome = futs[fut]
            try:
                ok, linhas = fut.result()
            except Exception as e:
                ok, linhas = False, ["%s EXCECAO %s: %s" % (nome, type(e).__name__, e)]
            resultados[nome] = (ok, linhas)
    # o benchmark roda sozinho para nao medir contencao das outras provas
    try:
        ok_b, linhas_b = prova_bench()
    except Exception as e:
        ok_b, linhas_b = False, ["11_bench EXCECAO %s: %s" % (type(e).__name__, e)]
    resultados["11_bench"] = (ok_b, linhas_b)
    todos_ok = True
    for nome in tarefas:
        ok, linhas = resultados.get(nome, (False, ["sem resultado"]))
        p("\n=== PROVA %s ok=%s ===" % (nome, ok))
        for l in linhas:
            p(l)
        if not ok:
            todos_ok = False
    p("\n=== RESUMO GERAL ok=%s tempo=%.1fs ===" % (todos_ok, time.time() - T0))
    if not todos_ok:
        p("FALHAS guardadas em falhas/")
    else:
        shutil.rmtree(WORK, ignore_errors=True)
        shutil.rmtree(FALHAS, ignore_errors=True)
    return 0 if todos_ok else 1

if __name__ == "__main__":
    sys.exit(main())
