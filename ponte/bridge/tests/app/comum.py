#!/usr/bin/env python3
"""Utilidades das provas da base (sem imprimir segredos).

Mesmo conjunto para macOS/Linux (POSIX) e Windows (Git Bash):
- POSIX: wrapper .sh, permissões por modo (0600/0700), kill -9 por grupo.
- Windows: wrappers nativos (cli_runner.exe + .cfg, ver tests/token/comum.py),
  permissões por DACL (SDDL via advapi32), kill por PID (TerminateProcess),
  grupos viram Job Objects.
"""
import ctypes
import http.client
import importlib.util
import json
import os
import re
import shlex
import signal
import socket
import sqlite3
import subprocess
import sys
import time

WIN = os.name == "nt"
PY = sys.executable
AQUI = os.path.dirname(os.path.abspath(__file__))


def _carregar_token_comum():
    caminho = os.path.normpath(os.path.join(AQUI, "..", "token", "comum.py"))
    spec = importlib.util.spec_from_file_location("ponte_token_comum", caminho)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tok = _carregar_token_comum() if WIN else None


class Contador:
    def __init__(self, nome):
        self.nome = nome
        self.ok = 0
        self.falhou = 0

    def check(self, label, cond, detalhe=""):
        if cond:
            print(f"CHECK OK {self.nome}: {label}", flush=True)
            self.ok += 1
        else:
            print(f"CHECK FALHOU {self.nome}: {label}" + (f" | {detalhe}" if detalhe else ""), flush=True)
            self.falhou += 1
        return bool(cond)

    def fim(self):
        print(f"RESUMO {self.nome} check_ok={self.ok} check_falhou={self.falhou}", flush=True)
        if self.falhou == 0:
            print(f"PARTE {self.nome} OK", flush=True)
            return 0
        print(f"PARTE {self.nome} FALHOU", flush=True)
        return 1


def texto(r):
    return (r.stdout or "") + (r.stderr or "")


def anunciar_list_failed(saida, rotulo=""):
    """Sempre que a ponte relatar falha ao listar órfãs, imprime a linha exata (com reason=)."""
    for line in (saida or "").splitlines():
        if line.startswith("ORPHANS status=list_failed"):
            print(f"ORFAS_LIST_FAILED rotulo={rotulo} linha={line}", flush=True)


def rodar(args, timeout=30, cwd=None, log_dir=None, rotulo=None):
    r = subprocess.run(
        args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, timeout=timeout, cwd=cwd,
    )
    s = texto(r)
    if log_dir:
        try:
            os.makedirs(log_dir, exist_ok=True)
            nome = rotulo or "cmd"
            with open(os.path.join(log_dir, f"{nome}.log"), "a", errors="replace") as f:
                f.write(f"CMD rc={r.returncode}\nSTDOUT:\n{r.stdout or ''}\nSTDERR:\n{r.stderr or ''}\n")
        except OSError:
            pass
    anunciar_list_failed(s, rotulo or "cmd")
    return r


def http_status(port, path="/mcp", method="POST", body=b"{}", timeout=1.0):
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        h = {"Content-Type": "application/json"} if body is not None else {}
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        st = r.status
        r.read()
        c.close()
        return st
    except (OSError, http.client.HTTPException):
        return None


def esperar_t3(port, timeout=30.0):
    fim = time.time() + timeout
    while time.time() < fim:
        if http_status(port) == 401:
            return True
        time.sleep(0.05)
    return False


# ---------------------------------------------------------------- DACL (Windows)

def _sddl(path):
    if not WIN:
        return ""
    from ctypes import wintypes as wt
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv.GetNamedSecurityInfoW.argtypes = [
        wt.LPCWSTR, wt.DWORD, wt.DWORD,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    adv.GetNamedSecurityInfoW.restype = wt.DWORD
    adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.POINTER(wt.LPWSTR), ctypes.c_void_p,
    ]
    adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wt.BOOL
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    sd = ctypes.c_void_p()
    rc = adv.GetNamedSecurityInfoW(str(path), 1, 5, None, None, None, None, ctypes.byref(sd))
    if rc != 0 or not sd.value:
        return ""
    try:
        out = wt.LPWSTR()
        if not adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(sd, 1, 5, ctypes.byref(out), None):
            return ""
        try:
            return out.value or ""
        finally:
            k32.LocalFree(out)
    finally:
        k32.LocalFree(sd)


def _dacl_txt(path):
    s = _sddl(path)
    di = s.find("D:")
    if di < 0:
        return "", ""
    cabeca = s[:di]
    dacl = s[di + 2:]
    si = dacl.find("S:")
    if si >= 0:
        dacl = dacl[:si]
    owner = ""
    if "O:" in cabeca:
        owner = cabeca.split("O:", 1)[1].split("G:", 1)[0]
    return owner, dacl


def dacl_aces(path):
    """Número de ACEs da DACL vista pelo Windows (SDDL); -1 se ilegível."""
    if not WIN:
        return -1
    _, dacl = _dacl_txt(path)
    return len(re.findall(r"\(([^()]*)\)", dacl))


def dacl_privada(path):
    """Windows: DACL só com allow para SYSTEM, Administrators e o dono/usuário atual."""
    if not WIN:
        return False
    owner, dacl = _dacl_txt(path)
    aces = re.findall(r"\(([^()]*)\)", dacl)
    if not owner or not aces:
        return False
    permitidos = {"S-1-5-18", "S-1-5-32-544", "SY", "BA", owner}
    for ace in aces:
        campos = ace.split(";")
        if len(campos) < 6 or campos[0] != "A":
            return False
        if campos[5] not in permitidos:
            return False
    return True


def arquivo_privado(path):
    """0600 no POSIX; DACL privada (3 ACEs restritas) no Windows."""
    if not os.path.exists(path):
        return False
    if WIN:
        return dacl_privada(path) and dacl_aces(path) == 3
    return (os.stat(path).st_mode & 0o777) == 0o600


def pasta_privada(path):
    """0700 no POSIX; DACL privada no Windows."""
    if not os.path.isdir(path):
        return False
    if WIN:
        return dacl_privada(path) and dacl_aces(path) == 3
    return (os.stat(path).st_mode & 0o777) == 0o700


def abrir_permissao(path, pasta=False):
    """Torna a permissão aberta (0644/0755 no POSIX; Everyone lê no Windows)."""
    if WIN:
        spec = "(OI)(CI)(RX)" if pasta else "(R)"
        r = subprocess.run(["icacls", path, "/grant", "*S-1-1-0:" + spec],
                           capture_output=True, text=True)
        return r.returncode == 0
    os.chmod(path, 0o755 if pasta else 0o644)
    return True


def restaurar_permissao(path, pasta=False):
    """Desfaz abrir_permissao."""
    if WIN:
        r = subprocess.run(["icacls", path, "/remove:g", "*S-1-1-0"],
                           capture_output=True, text=True)
        return r.returncode == 0
    os.chmod(path, 0o700 if pasta else 0o600)
    return True


def preparar_pasta_privada(path, base):
    """0700 no POSIX; pasta com DACL protegida via `app_teste prepare-dir` no Windows."""
    if WIN:
        pai = os.path.dirname(path)
        if pai:
            os.makedirs(pai, exist_ok=True)
        r = subprocess.run([base, "prepare-dir", path], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, timeout=30)
        if r.returncode != 0 or not r.stdout.startswith("OK:"):
            raise RuntimeError(f"prepare-dir falhou em {path}: rc={r.returncode} {r.stdout!r} {r.stderr!r}")
    else:
        os.makedirs(path, exist_ok=True)
        os.chmod(path, 0o700)


# ---------------------------------------------------------------- T3 isolado e CLI

def t3_cmd(t3iso, base_dir, *args):
    if WIN:
        return tok.t3iso_argv(t3iso, base_dir, *args)
    if str(t3iso).lower().endswith(".py"):
        return [sys.executable, str(t3iso), str(base_dir)] + list(args)
    return [t3iso, base_dir] + list(args)


def esperar_cli(t3iso, base_dir, timeout=10.0):
    fim = time.time() + timeout
    while time.time() < fim:
        try:
            r = subprocess.run(t3_cmd(t3iso, base_dir, "auth", "session", "list", "--json"),
                               capture_output=True, text=True, timeout=10)
            if r.returncode == 0:
                json.loads(r.stdout)
                return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def iniciar_t3(t3iso, base_dir, port, log_path):
    os.makedirs(base_dir, exist_ok=True)
    log = open(log_path, "w")
    cmd = t3_cmd(t3iso, base_dir, "serve", "--host", "127.0.0.1", "--port", str(port), "--no-browser")
    if WIN:
        p = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    else:
        p = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    p._log = log
    p._pidfile = base_dir + ".t3pid"
    try:
        with open(p._pidfile, "w") as f:
            f.write(str(p.pid))
    except OSError:
        pass
    return p


def parar_t3(p):
    if p is None:
        return
    try:
        if p.poll() is None:
            if WIN:
                # t3iso-win.py segura o Job Object da árvore do T3; terminar o Python criado pelo teste fecha o Job.
                p.terminate()
                try:
                    p.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(timeout=2)
            else:
                os.killpg(p.pid, signal.SIGTERM)
                try:
                    p.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid, signal.SIGKILL)
                    p.wait(timeout=2)
    except (ProcessLookupError, PermissionError, subprocess.TimeoutExpired, OSError):
        try:
            p.kill()
            p.wait(timeout=2)
        except Exception:
            pass
    try:
        p._log.close()
    except Exception:
        pass
    try:
        os.remove(p._pidfile)
    except OSError:
        pass


def t3_env_exports():
    """Exporta no wrapper POSIX o contrato Linux do T3, que o ambiente minimo da ponte nao leva."""
    if WIN:
        return ""
    linhas = []
    for nome in ("T3CODE_APP_DIR", "T3CODE_LAUNCHER", "T3CODE_NODE",
                 "T3CODE_SERVER_ENTRY", "MCP_MOCK_LAUNCHER"):
        valor = os.environ.get(nome, "").strip()
        if valor:
            linhas.append(f"export {nome}={shlex.quote(valor)}")
    return ("\n".join(linhas) + "\n") if linhas else ""


def criar_wrapper(path, t3iso, base_dir, pause_marker=None, pause_flag_file=None):
    """Cria a CLI T3 isolada; opcionalmente pausa em `auth session revoke`. Devolve o caminho executável."""
    if WIN:
        raiz = path[:-4] if path.lower().endswith((".sh", ".exe")) else path
        # Sempre via t3iso-win.py (bash + cli_runner.exe): o ambiente do CLI (HOME,
        # T3CODE_HOME, LOCALAPPDATA, TEMP) fica igual ao do servidor T3 isolado, como
        # no wrapper POSIX que executa t3iso.sh. Nunca usa o T3 real.
        linhas = []
        if pause_marker is not None:
            flag = pause_flag_file if pause_flag_file is not None else os.path.join(os.path.dirname(path), "revoke-ativo")
            linhas += [
                'if [ "$1 $2 $3" = "auth session revoke" ] && [ -f %s ]; then' % shlex.quote(tok._win_path(flag)),
                "  %s" % tok.shell_pid_self(pause_marker),
                "  sleep 30",
                "fi",
            ]
        linhas.append('exec %s "$@"' % tok.t3iso_bash(t3iso, base_dir))
        return tok.criar_cli_script(raiz, "\n".join(linhas) + "\n")
    p = path if path.endswith(".sh") else path + ".sh"
    with open(p, "w") as f:
        f.write("#!/bin/sh\n")
        f.write(t3_env_exports())
        if pause_marker is not None:
            qm = shlex.quote(pause_marker)
            qf = shlex.quote(os.path.join(os.path.dirname(p), "revoke-ativo")) if pause_flag_file is None else shlex.quote(pause_flag_file)
            f.write('if [ "$1 $2 $3" = "auth session revoke" ] && [ -f %s ]; then\n' % qf)
            f.write('  printf "%%s\\n" "$$" > %s\n' % qm)
            f.write('  sleep 30\n')
            f.write('fi\n')
        if str(t3iso).lower().endswith(".py"):
            f.write('exec %s %s %s "$@"\n' % (shlex.quote(sys.executable), shlex.quote(str(t3iso)), shlex.quote(str(base_dir))))
        else:
            f.write('exec %s %s "$@"\n' % (shlex.quote(t3iso), shlex.quote(base_dir)))
    os.chmod(p, 0o755)
    return p


def criar_falha_cli(base_path):
    """CLI que sempre sai 1. Devolve o caminho executável nativo (Windows) ou .sh (POSIX)."""
    if WIN:
        raiz = base_path[:-4] if base_path.lower().endswith((".sh", ".exe")) else base_path
        return tok.criar_cli_script(raiz, "exit 1\n")
    path = base_path if base_path.endswith(".sh") else base_path + ".sh"
    with open(path, "w") as f:
        f.write("#!/bin/sh\nexit 1\n")
    os.chmod(path, 0o755)
    return path


def criar_config(root, port, cli_path):
    cfg = {
        "version": 2,
        "installation": {"name": "ponte-blood", "locale": "pt-BR"},
        "t3": {"address": f"http://127.0.0.1:{port}"},
        "channels": [],
        "paths": {"t3_cli": cli_path},
        "intervals": {"reconcile_s": 60},
        "limits": {
            "mailbox_request_bytes": 524288,
            "mailbox_output_bytes": 200000,
            "webhook_body_bytes": 1048576,
            "request_timeout_s": 600,
        },
    }
    p = os.path.join(root, "config.json")
    with open(p, "w") as f:
        json.dump(cfg, f)
    os.chmod(p, 0o600)
    return p


def preparar_raiz(base_dir, parent, port, cli_path=None, base=None):
    os.makedirs(parent, exist_ok=True)
    root = os.path.join(parent, "raiz")
    if WIN:
        if base is None:
            raise RuntimeError("preparar_raiz no Windows precisa de base=")
        preparar_pasta_privada(root, base)
    else:
        os.makedirs(root, exist_ok=True)
        os.chmod(root, 0o700)
    if cli_path is None:
        cli_path = criar_falha_cli(os.path.join(parent, "cli"))
    criar_config(root, port, cli_path)
    return root, cli_path


def args_base(root, home, t3_home, tmp, nome, prazo=5000, timeout=15000, extra=()):
    return [root, "--home", home, "--t3-home", t3_home, "--tmp", tmp,
            "--name", nome, "--prazo-ms", str(prazo), "--timeout-ms", str(timeout)] + list(extra)


def _esperar_linha(log_path, prefixo, timeout=15.0):
    fim = time.time() + timeout
    while time.time() < fim:
        try:
            with open(log_path, "r", errors="replace") as f:
                for line in f:
                    if line.startswith(prefixo):
                        return line.strip()
        except OSError:
            pass
        time.sleep(0.05)
    return ""


def executar_com_aprovacao(base, args_base_cmd, log_path, aprovar, t3iso, base_dir,
                           base_url, timeout=60):
    log = open(log_path, "w")
    if WIN:
        p = tok.abrir_processo([base] + list(args_base_cmd), stdout=log, stderr=subprocess.STDOUT)
    else:
        p = subprocess.Popen([base] + list(args_base_cmd), stdout=log, stderr=subprocess.STDOUT,
                             start_new_session=True)
    try:
        linha = _esperar_linha(log_path, "AUTH_URL ", timeout=15.0)
        if not linha:
            try:
                if WIN:
                    tok.matar_grupo(p)
                    tok.fechar_grupo(p)
                else:
                    os.killpg(p.pid, signal.SIGKILL)
                p.wait(timeout=3)
            except Exception:
                pass
            log.close()
            return 1, "SEM_AUTH_URL", 1, ""
        url = linha.split(" ", 1)[1]
        ap = subprocess.run(
            [PY, aprovar, "--t3iso", t3iso, "--base-dir", base_dir,
             "--base", base_url, "--authorize-url", url],
            capture_output=True, text=True, timeout=30,
        )
        try:
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if WIN:
                tok.matar_grupo(p)
            else:
                os.killpg(p.pid, signal.SIGKILL)
            p.wait()
            rc = 124
        if WIN:
            tok.fechar_grupo(p)
        log.close()
        with open(log_path, "r", errors="replace") as f:
            saida = f.read()
        anunciar_list_failed(saida, os.path.basename(log_path))
        return rc, saida, ap.returncode, texto(ap)
    except Exception:
        try:
            if WIN:
                tok.matar_grupo(p)
                tok.fechar_grupo(p)
            else:
                os.killpg(p.pid, signal.SIGKILL)
            p.wait()
        except Exception:
            pass
        log.close()
        raise


def sessao_arquivo_db(db_path):
    os.umask(0o077)
    con = sqlite3.connect(db_path)
    try:
        rows = dict(con.execute("SELECT nome, sessao_id FROM tokens").fetchall())
        return rows
    finally:
        con.close()


def tokens_db(db_path):
    os.umask(0o077)
    con = sqlite3.connect(db_path)
    try:
        return {n: (v, s, e, i) for (n, v, s, e, i) in
                con.execute("SELECT nome, valor, escopo, expira_em, issuer FROM tokens").fetchall()}
    finally:
        con.close()


def inventariar(work, db_path, prefixo="inv"):
    """Grava valores de token em arquivo 0600 fora da saída, para a varredura final."""
    vals = []
    try:
        os.umask(0o077)
        con = sqlite3.connect(db_path)
        for (v,) in con.execute("SELECT valor FROM tokens").fetchall():
            if v:
                vals.append(v)
        con.close()
    except Exception:
        pass
    if vals:
        p = os.path.join(work, f"inv-{prefixo}-segredos.txt")
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, ("\n".join(vals) + "\n").encode())
        finally:
            os.close(fd)
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
    return len(vals)


def sessoes_ativas(t3iso, base_dir, nome):
    r = subprocess.run(t3_cmd(t3iso, base_dir, "auth", "session", "list", "--json"),
                       capture_output=True, text=True, timeout=15)
    if r.returncode != 0:
        return None
    try:
        linhas = json.loads(r.stdout)
    except Exception:
        return None
    ids = []
    for row in linhas:
        if row.get("subject") != nome:
            continue
        cli = row.get("client") or {}
        if cli.get("label") != nome:
            continue
        sid = row.get("sessionId")
        if sid:
            ids.append(sid)
    return ids


def revogar_sessao(t3iso, base_dir, sid):
    for _ in range(5):
        r = subprocess.run(t3_cmd(t3iso, base_dir, "auth", "session", "revoke", sid),
                           capture_output=True, text=True, timeout=15)
        if r.returncode == 0:
            return True
        time.sleep(0.1)
    return False


def emitir_sessao_extra(t3iso, base_dir, nome):
    """Emite sessão extra com o mesmo nome; descarta o segredo sem imprimir."""
    r = subprocess.run(
        t3_cmd(t3iso, base_dir, "auth", "session", "issue",
               "--scope", "orchestration:read", "--scope", "orchestration:operate",
               "--ttl", "90d", "--label", nome, "--subject", nome, "--token-only"),
        capture_output=True, text=True, timeout=15,
    )
    if r.returncode != 0 or not r.stdout.strip():
        return False
    return True


def expirar_tokens_db(db_path, valor_exp=1):
    os.umask(0o077)
    con = sqlite3.connect(db_path)
    try:
        con.execute("UPDATE tokens SET expira_em = ?", (valor_exp,))
        con.commit()
    finally:
        con.close()
    os.chmod(db_path, 0o600)


def parse_orphans(saida):
    status = None
    ids = []
    for line in saida.splitlines():
        if line.startswith("ORPHANS "):
            if "status=listed" in line:
                status = "listed"
            elif "status=list_failed" in line:
                status = "list_failed"
            elif "status=no_saved_record" in line:
                status = "no_saved_record"
        elif line.startswith("ORPHAN id="):
            ids.append(line.split("=", 1)[1].strip())
    return status, ids


def parse_tokens(saida):
    res = {}
    for line in saida.splitlines():
        if line.startswith("TOKENS "):
            for part in line.split()[1:]:
                if "=" in part:
                    k, v = part.split("=", 1)
                    res[k] = v
    return res
