#!/usr/bin/env python3
"""Utilidades das partes da prova do módulo token (sem imprimir segredos).

No Windows: t3iso-win.py roda via interpretador Python; CLIs de prova sao executaveis
nativos (cli_runner.exe + .cfg), nunca .sh/.bat/.cmd; grupos de processos viram Job
Objects; matar grupo = TerminateJobObject so na arvore criada pelo teste.
"""
import ctypes
import ctypes.wintypes as wt
import http.client
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time

WIN = os.name == "nt"
AQUI = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
CLI_RUNNER = os.environ.get("TOKEN_CLI_RUNNER", os.path.join(AQUI, "cli_runner.exe"))
LOCALAPPDATA = os.environ.get("LOCALAPPDATA", "")
T3_EXE = os.environ.get("T3_EXE", os.path.join(LOCALAPPDATA, "Programs", "t3code", "T3 Code (Nightly).exe"))
T3_SERVER = os.environ.get("T3_SERVER", os.path.join(LOCALAPPDATA, "Programs", "t3code", "resources", "server.asar", "apps", "server", "dist", "bin.mjs"))
BASH_EXE = os.environ.get("BASH_EXE", r"C:\Program Files\Git\bin\bash.exe")
GIT_BIN = os.environ.get("GIT_BIN", os.path.dirname(BASH_EXE))
GIT_USR_BIN = os.environ.get("GIT_USR_BIN", os.path.join(os.path.dirname(os.path.dirname(BASH_EXE)), "usr", "bin"))


def _win_path(p):
    p = str(p)
    m = re.match(r"^/([A-Za-z])/(.*)$", p)
    if m:
        return m.group(1).upper() + ":/" + m.group(2)
    return p.replace("\\", "/")


def t3iso_argv(t3iso, *args):
    """Monta o comando para chamar o t3iso: .py via Python em qualquer sistema; .sh no
    Windows via Git Bash; nos demais (macOS/Linux) executa direto, como o t3iso.sh."""
    t = str(t3iso)
    extra = [str(x) for x in args]
    if t.lower().endswith(".py"):
        return [PY, t] + extra
    if WIN and t.lower().endswith(".sh"):
        return [BASH_EXE, _win_path(t)] + extra
    return [t] + extra


def t3iso_bash(t3iso, base_dir):
    """Trecho de shell que chama o t3iso com a pasta base (.py via Python; .sh direto)."""
    t = str(t3iso)
    if t.lower().endswith(".py"):
        if WIN:
            return f"{shlex.quote(_win_path(PY))} {shlex.quote(_win_path(t))} {shlex.quote(_win_path(base_dir))}"
        return f"{shlex.quote(PY)} {shlex.quote(t)} {shlex.quote(str(base_dir))}"
    if WIN:
        return f"{shlex.quote(t)} {shlex.quote(str(base_dir))}"
    return f"{shlex.quote(t)} {shlex.quote(str(base_dir))}"


def shell_pid_self(path):
    """Trecho shell que grava o PID do proprio shell no arquivo (Windows: winpid real)."""
    if WIN:
        return f'cat /proc/$$/winpid > "{_win_path(path)}"'
    return f'echo $$ > "{path}"'


def shell_pid_last(path):
    """Trecho shell que grava o PID do ultimo processo em segundo plano (Windows: winpid real)."""
    if WIN:
        return f'cat /proc/$!/winpid > "{_win_path(path)}"'
    return f'echo $! > "{path}"'


def py_bash(script, *args):
    """Trecho de shell que roda um script Python com o interpretador atual."""
    partes = [shlex.quote(_win_path(PY)), shlex.quote(_win_path(script))]
    partes += [shlex.quote(_win_path(a)) for a in args]
    return " ".join(partes)


# ----------------------------------------------------------------- Job Objects
if WIN:
    _K = ctypes.WinDLL("kernel32", use_last_error=True)
    _SYNCHRONIZE = 0x00100000
    _PROCESS_TERMINATE = 0x0001
    _PROCESS_SET_QUOTA = 0x0100
    _WAIT_TIMEOUT = 0x102
    _WAIT_OBJECT_0 = 0

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _BASIC(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wt.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wt.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wt.DWORD),
            ("SchedulingClass", wt.DWORD),
        ]

    class _EXT(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BASIC),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    def _novo_job():
        h = _K.CreateJobObjectW(None, None)
        if not h:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW")
        info = _EXT()
        info.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
        if not _K.SetInformationJobObject(wt.HANDLE(h), 9, ctypes.byref(info), ctypes.sizeof(info)):
            e = ctypes.get_last_error()
            _K.CloseHandle(wt.HANDLE(h))
            raise OSError(e, "SetInformationJobObject")
        return h

    def _prender_job(hjob, pid):
        h = _K.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, wt.DWORD(pid))
        if not h:
            raise OSError(ctypes.get_last_error(), "OpenProcess")
        try:
            if not _K.AssignProcessToJobObject(wt.HANDLE(hjob), wt.HANDLE(h)):
                raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject")
        finally:
            _K.CloseHandle(wt.HANDLE(h))

    def _terminar_job(hjob):
        if hjob:
            _K.TerminateJobObject(wt.HANDLE(hjob), 9)

    def _fechar_job(hjob):
        if hjob:
            _K.CloseHandle(wt.HANDLE(hjob))


def abrir_processo(args, **kw):
    """Popen em grupo proprio (POSIX) ou Job Object proprio (Windows), para matar so a arvore."""
    if WIN:
        kw.pop("start_new_session", None)
        kw.pop("creationflags", None)
        p = subprocess.Popen(args, **kw)
        h = _novo_job()
        try:
            _prender_job(h, p.pid)
        except OSError:
            _fechar_job(h)
            p.kill()
            p.wait()
            raise
        p._job = h
        return p
    kw["start_new_session"] = True
    return subprocess.Popen(args, **kw)


def matar_grupo(p):
    """Equivalente a killpg(SIGKILL): so a arvore do processo criado pelo teste."""
    if p is None:
        return
    if WIN:
        h = getattr(p, "_job", None)
        if h:
            _terminar_job(h)
        try:
            p.kill()
        except OSError:
            pass
        return
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        pass


def fechar_grupo(p):
    """Fecha o Job Object depois que o processo terminou (nao mata ninguem)."""
    if WIN:
        h = getattr(p, "_job", None)
        if h:
            p._job = None
            _fechar_job(h)


def pid_vivo(pid):
    if not pid or pid <= 0:
        return False
    if WIN:
        h = _K.OpenProcess(_SYNCHRONIZE | _PROCESS_TERMINATE, False, wt.DWORD(pid))
        if not h:
            return False
        try:
            return _K.WaitForSingleObject(wt.HANDLE(h), 0) == _WAIT_TIMEOUT
        finally:
            _K.CloseHandle(wt.HANDLE(h))
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def criacao_processo(pid):
    """Instante de criacao do processo (epoch) no Windows; None se indisponivel/POSIX."""
    if not WIN or not pid or pid <= 0:
        return None
    h = _K.OpenProcess(0x1000, False, wt.DWORD(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        c, e, kt, ut = wt.FILETIME(), wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
        if not _K.GetProcessTimes(wt.HANDLE(h), ctypes.byref(c), ctypes.byref(e), ctypes.byref(kt), ctypes.byref(ut)):
            return None
        ft = (c.dwHighDateTime << 32) | c.dwLowDateTime
        return ft / 1e7 - 11644473600.0  # FILETIME (100 ns desde 1601) -> epoch Unix
    finally:
        _K.CloseHandle(wt.HANDLE(h))


def pid_vivo_arquivo(path, folga_s=3.0):
    """Le o PID gravado no arquivo pelo script de teste e diz se AINDA e o mesmo processo.

    No Windows o PID pode ser reciclado por outro processo criado depois; se o processo
    atual foi criado mais de folga_s apos o arquivo ser gravado, nao e o nosso: conta
    como morto. Devolve (vivo, pid).
    """
    try:
        pid = int(open(path).read().strip())
    except Exception:
        return True, 0
    if not pid_vivo(pid):
        return False, pid
    try:
        nasc = criacao_processo(pid)
        if nasc is not None and os.path.exists(path):
            limite = os.path.getmtime(path) + folga_s
            if nasc > limite:
                return False, pid
    except OSError:
        pass
    return True, pid


def matar_pid(pid):
    """TerminateProcess so no PID informado (nunca por nome)."""
    if not pid or pid <= 0:
        return
    if WIN:
        h = _K.OpenProcess(_PROCESS_TERMINATE, False, wt.DWORD(pid))
        if h:
            try:
                _K.TerminateProcess(wt.HANDLE(h), 9)
            finally:
                _K.CloseHandle(wt.HANDLE(h))
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def enviar_sinal(pid, sig):
    if WIN:
        matar_pid(pid)
    else:
        try:
            os.kill(pid, sig)
        except OSError:
            pass


def pausar_processo(p):
    if WIN:
        raise RuntimeError("SIGSTOP nao existe no Windows")
    p.send_signal(signal.SIGSTOP)


def continuar_processo(p):
    if WIN:
        raise RuntimeError("SIGCONT nao existe no Windows")
    p.send_signal(signal.SIGCONT)


# ----------------------------------------------------------------- subprocessos
def _registrar_subprocesso(args, r):
    """Guarda stdout/stderr/argv literais de todo subprocesso para a varredura final."""
    destino = os.environ.get("TOKEN_PROVA_SUBLOG", "")
    if not destino:
        return
    try:
        with open(destino, "a", errors="replace") as f:
            f.write("CMD rc=" + str(r.returncode) + " argv=" + repr(list(args)) + "\n")
            f.write("STDOUT:\n" + (r.stdout or "") + "\nSTDERR:\n" + (r.stderr or "") + "\n")
    except OSError:
        pass


def rodar(args, timeout=30, cwd=None, env=None):
    r = subprocess.run(
        args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, timeout=timeout, cwd=cwd, env=env,
    )
    _registrar_subprocesso(args, r)
    return r


def texto(r):
    return (r.stdout or "") + (r.stderr or "")


class Contador:
    def __init__(self, nome):
        self.nome = nome
        self.ok = 0
        self.falhou = 0

    def check(self, label, cond, detalhe=""):
        if cond:
            print(f"CHECK OK: {label}", flush=True)
            self.ok += 1
        else:
            print(f"CHECK FALHOU: {label}" + (f" | {detalhe}" if detalhe else ""), flush=True)
            self.falhou += 1
        return bool(cond)

    def fim(self):
        print(f"RESUMO {self.nome} check_ok={self.ok} check_falhou={self.falhou}", flush=True)
        return 0 if self.falhou == 0 else 1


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


def esperar_cli(t3iso, base_dir, timeout=10.0):
    fim = time.time() + timeout
    while time.time() < fim:
        try:
            r = rodar(t3iso_argv(t3iso, base_dir, "auth", "session", "list", "--json"), timeout=10)
            if r.returncode == 0:
                json.loads(r.stdout)
                return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def porta_livre(port):
    s = socket.socket()
    s.settimeout(0.2)
    try:
        s.connect(("127.0.0.1", port))
        return False
    except OSError:
        return True
    finally:
        s.close()


def esperar_porta_livre(port, timeout=5.0):
    fim = time.time() + timeout
    while time.time() < fim:
        if porta_livre(port):
            return True
        time.sleep(0.05)
    return False


def iniciar_t3(t3iso, base_dir, port, log_path):
    os.makedirs(base_dir, exist_ok=True)
    log = open(log_path, "w")
    cmd = t3iso_argv(t3iso, base_dir, "serve", "--host", "127.0.0.1", "--port", str(port), "--no-browser")
    kw = dict(stdout=log, stderr=subprocess.STDOUT)
    if not WIN:
        kw["start_new_session"] = True
    if WIN:
        kw["stdin"] = subprocess.DEVNULL
    p = subprocess.Popen(cmd, **kw)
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
                # t3iso-win.py segura o Job Object com KILL_ON_JOB_CLOSE da arvore do servidor:
                # terminar o processo Python criado pelo teste fecha o Job e derruba so a arvore dele.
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


def _gravar_cfg(cfg_path, prog, args_prefix=(), envs=()):
    linhas = [f"prog={_win_path(prog)}"]
    for a in args_prefix:
        linhas.append(f"arg={a}")
    for e in envs:
        linhas.append(f"env={e}")
    with open(cfg_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(linhas) + "\n")


def _instalar_runner(base):
    exe = base + ".exe"
    cfg = base + ".cfg"
    if not os.path.isfile(CLI_RUNNER):
        raise RuntimeError(f"cli_runner.exe ausente em {CLI_RUNNER}; compile cli_runner.main antes")
    shutil.copyfile(CLI_RUNNER, exe)
    return exe, cfg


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


def criar_wrapper(base, t3iso, base_dir):
    """Cria a CLI real (wrapper). Devolve o caminho executavel a passar em --cli."""
    raiz = str(base)
    if raiz.lower().endswith((".sh", ".exe")):
        raiz = raiz[:-4]
    if WIN:
        exe, cfg = _instalar_runner(raiz)
        _gravar_cfg(cfg, T3_EXE, [T3_SERVER], ["ELECTRON_RUN_AS_NODE=1"])
        return exe
    path = raiz + ".sh"
    with open(path, "w") as f:
        f.write("#!/bin/sh\n")
        f.write(t3_env_exports())
        f.write(f'exec {t3iso_bash(t3iso, base_dir)} "$@"\n')
    os.chmod(path, 0o755)
    return path


def criar_cli_script(base, conteudo, shell_cmds=True, extra_env=()):
    """Cria executavel de prova com o script shell dado. Devolve o caminho executavel."""
    raiz = str(base)
    if raiz.lower().endswith((".sh", ".exe")):
        raiz = raiz[:-4]
    sh_path = raiz + ".sh"
    corpo = conteudo if conteudo.startswith("#!") else "#!/bin/sh\n" + conteudo
    with open(sh_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(corpo)
    os.chmod(sh_path, 0o755)
    if WIN:
        exe, cfg = _instalar_runner(raiz)
        envs = []
        if shell_cmds:
            envs.append(f"PATH={_win_path(GIT_USR_BIN)};{_win_path(GIT_BIN)};C:\\Windows\\System32;C:\\Windows")
        envs += list(extra_env)
        _gravar_cfg(cfg, BASH_EXE, [_win_path(sh_path)], envs)
        return exe
    return sh_path


def rodar_prova(prova, args, timeout=30):
    return rodar([prova] + list(args), timeout=timeout)


def _esperar_linha(log_path, prefixo, timeout=10.0):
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


def executar_com_aprovacao(prova, args_base, log_path, aprovar, t3iso, base_dir,
                           base_url, extra_aprovar=(), timeout=30):
    """Sobe o comando Blood que imprime AUTH_URL, aprova no T3 isolado e espera acabar."""
    log = open(log_path, "w")
    p = abrir_processo([prova] + list(args_base), stdout=log, stderr=subprocess.STDOUT)
    try:
        linha = _esperar_linha(log_path, "AUTH_URL ", timeout=10.0)
        if not linha:
            matar_grupo(p)
            p.wait()
            fechar_grupo(p)
            log.close()
            return 1, "SEM_AUTH_URL", 1, ""
        url = linha.split(" ", 1)[1]
        ap = rodar(
            [PY, aprovar, "--t3iso", t3iso, "--base-dir", base_dir,
             "--base", base_url, "--authorize-url", url] + list(extra_aprovar),
            timeout=30,
        )
        try:
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            matar_grupo(p)
            p.wait()
            rc = 124
        fechar_grupo(p)
        log.close()
        with open(log_path, "r", errors="replace") as f:
            saida = f.read()
        return rc, saida, ap.returncode, texto(ap)
    except Exception:
        try:
            matar_grupo(p)
            p.wait()
            fechar_grupo(p)
        except Exception:
            pass
        log.close()
        raise


def verificar_arquivo(prova, path, timeout=20):
    r = rodar_prova(prova, ["verify-file", "--arquivo", path], timeout=timeout)
    for line in (r.stdout or "").splitlines():
        if line.startswith("VERIFY ") and "resultado=" in line:
            return line.split("resultado=", 1)[1].strip(), texto(r)
    return "ERRO", texto(r)


def verificar_ws_arquivo(prova, path, timeout=20):
    r = rodar_prova(prova, ["verify-ws-file", "--arquivo", path], timeout=timeout)
    for line in (r.stdout or "").splitlines():
        if line.startswith("VERIFY_WS ") and "resultado=" in line:
            return line.split("resultado=", 1)[1].strip(), texto(r)
    return "ERRO", texto(r)


def ler_ws_arquivo(prova, path, timeout=20):
    r = rodar_prova(prova, ["ler-ws-file", "--arquivo", path], timeout=timeout)
    ok = r.returncode == 0 and "resultado=ok" in (r.stdout or "")
    return ok, texto(r)


def mostrar_arquivo(prova, path, timeout=10):
    r = rodar_prova(prova, ["mostrar-file", "--arquivo", path], timeout=timeout)
    return r.returncode == 0, texto(r)


def sessoes(prova, cfg_args, timeout=20):
    r = rodar_prova(prova, ["sessions"] + list(cfg_args), timeout=timeout)
    ids = []
    for line in (r.stdout or "").splitlines():
        if line.startswith("SESSAO id="):
            ids.append(line.split("=", 1)[1].strip())
    return ids, texto(r)


def ler_json(path):
    with open(path, "r") as f:
        return json.load(f)


def segredo_arquivo(path):
    return ler_json(path)["segredo"]


def sessao_arquivo(path):
    return ler_json(path).get("sessao")


def imprimir_sessoes(rotulo, prova, cfg_args):
    ids, saida = sessoes(prova, cfg_args)
    print(f"SESSOES {rotulo} n={len(ids)}", flush=True)
    for i in sorted(ids):
        print(f"SESSAO {rotulo} id={i}", flush=True)
    return ids


def revogar_sessao_real(t3iso, base_dir, sid):
    for _ in range(5):
        r = rodar(t3iso_argv(t3iso, base_dir, "auth", "session", "revoke", sid), timeout=15)
        if r.returncode == 0:
            break
        time.sleep(0.2)


def limpar_extras(prova, t3iso, base_dir, cfg_args, arm_dir, nome):
    """Revoga sessões do nome configurado que não são a do arquivo salvo (limpeza opcional)."""
    path = os.path.join(arm_dir, f"armazem-{nome}.json")
    salva = sessao_arquivo(path)
    ids, _ = sessoes(prova, cfg_args)
    for sid in ids:
        if sid != salva:
            revogar_sessao_real(t3iso, base_dir, sid)
    # espera sumir da lista
    for _ in range(10):
        ids2, _ = sessoes(prova, cfg_args)
        if len(ids2) == 1 and ids2[0] == salva:
            return True
        time.sleep(0.1)
    return False


def claims_de_token(token):
    import base64
    try:
        p = token.split(".")[0]
        d = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def anexar_segredo(arm_dir, token):
    os.makedirs(arm_dir, exist_ok=True)
    p = os.path.join(arm_dir, "inventario.txt")
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, (token.strip() + "\n").encode())
    finally:
        os.close(fd)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def criar_registro_simples(path, token, issuer, nome="t3-operate"):
    import time
    cl = claims_de_token(token)
    now_ms = int(time.time() * 1000)
    reg = {
        "nome": nome,
        "segredo": token.strip(),
        "escopo": "orchestration:read orchestration:operate" if nome == "t3-operate" else "orchestration:read",
        "emitido_em": int(cl.get("iat", now_ms - 1000)),
        "expira_em": int(cl.get("exp", now_ms + 90 * 86400 * 1000)),
        "sessao": cl.get("sid") if isinstance(cl.get("sid"), str) else None,
        "issuer": issuer,
    }
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps(reg).encode())
    finally:
        os.close(fd)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    return cl.get("sid")


def sessoes_label(t3iso, base_dir, label):
    r = rodar(t3iso_argv(t3iso, base_dir, "auth", "session", "list", "--json"), timeout=15)
    if r.returncode != 0:
        return None
    try:
        rows = json.loads(r.stdout)
    except Exception:
        return None
    ids = []
    for row in rows:
        if row.get("subject") == label and (row.get("client") or {}).get("label") == label:
            ids.append(row.get("sessionId"))
    return sorted(x for x in ids if isinstance(x, str))


def emitir_token_cli(t3iso, base_dir, label, subject, ttl="90d"):
    # O stdout desta CLI e o segredo: nao passa pelo log de subprocessos.
    a = t3iso_argv(t3iso, base_dir, "auth", "session", "issue",
                   "--scope", "orchestration:read", "--scope", "orchestration:operate",
                   "--ttl", ttl, "--label", label, "--subject", subject, "--token-only")
    for _ in range(5):
        r = subprocess.run(a, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True, timeout=30)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
        time.sleep(0.2)
    return ""
