#!/usr/bin/env python3
"""Utilidades comuns das provas do módulo mcp (sem imprimir segredos).

Windows: t3iso-win.py via Python; agente ACP falso e um launcher nativo (cli_runner.exe)
com cfg apontando para o Electron em modo Node; parada do T3 pelo Job Object do t3iso-win.
"""
import ctypes
import ctypes.wintypes as wt
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

WIN = os.name == "nt"
AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ_MCP = os.path.dirname(AQUI)
AGENTE_MOCK = os.path.join(AQUI, "mock_acp_agent.js")
PY = sys.executable
CLI_RUNNER = os.environ.get("MCP_CLI_RUNNER", os.path.join(RAIZ_MCP, "cli_runner.exe"))
LOCALAPPDATA = os.environ.get("LOCALAPPDATA", "")
T3_EXE = os.environ.get("T3_EXE", os.path.join(LOCALAPPDATA, "Programs", "t3code", "T3 Code (Nightly).exe"))


def _win_path(p):
    return str(p).replace("\\", "/")


def t3iso_argv(t3iso, *args):
    t = str(t3iso)
    extra = [str(x) for x in args]
    # .py via Python em qualquer sistema (Windows e o contrato Linux do launcher);
    # .sh executa direto no macOS/Linux e via Git Bash no Windows.
    if t.lower().endswith(".py"):
        return [PY, t] + extra
    if WIN and t.lower().endswith(".sh"):
        return [os.environ.get("BASH_EXE", r"C:\Program Files\Git\bin\bash.exe"), _win_path(t)] + extra
    return [t] + extra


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


def rodar(args, timeout=30, cwd=None, env=None):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=timeout, cwd=cwd, env=env)


def texto(r):
    return (r.stdout or "") + (r.stderr or "")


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


def http_status(port, path="/mcp", body=b"{}", timeout=1.0):
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        c.request("POST", path, body=body, headers={"Content-Type": "application/json"})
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


def preparar_mock_acp(base_dir, t3_app, work):
    mock_dir = os.path.join(work, "mock")
    os.makedirs(mock_dir, exist_ok=True)
    if WIN:
        if not os.path.isfile(CLI_RUNNER):
            raise RuntimeError(f"cli_runner.exe ausente em {CLI_RUNNER}")
        wrapper = os.path.join(mock_dir, "wrapper.exe")
        shutil.copyfile(CLI_RUNNER, wrapper)
        cfg = os.path.join(mock_dir, "wrapper.cfg")
        with open(cfg, "w", encoding="utf-8", newline="\n") as f:
            f.write(f"prog={_win_path(T3_EXE)}\n")
            f.write(f"arg={_win_path(AGENTE_MOCK)}\n")
            f.write("env=ELECTRON_RUN_AS_NODE=1\n")
    elif sys.platform == "darwin":
        wrapper = os.path.join(mock_dir, "wrapper.sh")
        with open(wrapper, "w") as f:
            f.write("#!/bin/sh\n")
            f.write(f'APP="{t3_app}"\n')
            f.write('BIN=$(ls "$APP/MacOS" | head -n 1)\n')
            f.write(f'exec env ELECTRON_RUN_AS_NODE=1 "$APP/MacOS/$BIN" "{AGENTE_MOCK}"\n')
        os.chmod(wrapper, 0o755)
    else:
        # Linux (nao testado aqui): mesmo contrato do wrapper ACP; exige MCP_MOCK_LAUNCHER
        # (executavel Electron/Node que aceite ELECTRON_RUN_AS_NODE=1 e rode o agente mock).
        lanc = os.environ.get("MCP_MOCK_LAUNCHER", "").strip()
        if not lanc:
            raise RuntimeError("Linux: defina MCP_MOCK_LAUNCHER com o executavel Electron/Node do T3 para o agente ACP falso")
        wrapper = os.path.join(mock_dir, "wrapper.sh")
        with open(wrapper, "w") as f:
            f.write("#!/bin/sh\n")
            f.write(f'exec env ELECTRON_RUN_AS_NODE=1 "{lanc}" "{AGENTE_MOCK}"\n')
        os.chmod(wrapper, 0o755)
    ud = os.path.join(base_dir, "base", "userdata")
    os.makedirs(ud, exist_ok=True)
    settings = {
        "providerInstances": {
            "mockAcp": {
                "driver": "acpRegistry",
                "displayName": "Mock Ask",
                "enabled": True,
                "config": {"source": "local", "commandPath": wrapper, "commandArgs": [], "distribution": "auto"},
            }
        }
    }
    # Executavel ausente -> thread failed/provider_error sem evento, nos tres sistemas.
    settings["providerInstances"]["brokenAcp"] = {
        "driver": "acpRegistry",
        "displayName": "Broken Ask",
        "enabled": True,
        "config": {
            "source": "local",
            "commandPath": os.path.join(mock_dir, "nao-existe.exe"),
            "commandArgs": [],
            "distribution": "auto",
        },
    }
    with open(os.path.join(ud, "settings.json"), "w") as f:
        json.dump(settings, f)


def iniciar_t3(t3iso, base_dir, port, log_path):
    os.makedirs(base_dir, exist_ok=True)
    log = open(log_path, "w")
    cmd = t3iso_argv(t3iso, base_dir, "serve", "--host", "127.0.0.1", "--port", str(port), "--no-browser")
    kw = dict(stdout=log, stderr=subprocess.STDOUT)
    if WIN:
        kw["stdin"] = subprocess.DEVNULL
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen(cmd, **kw)
    p._log = log
    pidfile = base_dir.rstrip("/") + ".t3pid"
    try:
        with open(pidfile, "w") as f:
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
                # t3iso-win.py segura o Job Object KILL_ON_JOB_CLOSE da arvore do servidor.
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
    pidfile = getattr(p, "_pidfile", "")
    if pidfile:
        try:
            os.remove(pidfile)
        except OSError:
            pass


def _t3_popen_pidfile(p, base_dir):
    p._pidfile = base_dir.rstrip("/") + ".t3pid"
    return p


def iniciar_t3_com_pidfile(t3iso, base_dir, port, log_path):
    p = iniciar_t3(t3iso, base_dir, port, log_path)
    return _t3_popen_pidfile(p, base_dir)


def esperar_cli(t3iso, base_dir, timeout=15.0):
    fim = time.time() + timeout
    while time.time() < fim:
        r = rodar(t3iso_argv(t3iso, base_dir, "auth", "session", "list", "--json"), timeout=10)
        if r.returncode == 0:
            return True
        time.sleep(0.2)
    return False


def emitir_token(t3iso, base_dir, caminho, operar=False, label="prova-mcp"):
    escopos = ["--scope", "orchestration:read"]
    if operar:
        escopos += ["--scope", "orchestration:operate"]
    fim = time.time() + 15.0
    while time.time() < fim:
        r = rodar(t3iso_argv(t3iso, base_dir, "auth", "session", "issue", *escopos,
                             "--subject", "mcp-client", "--ttl", "2h", "--label", label, "--token-only"), timeout=15)
        tok = (r.stdout or "").strip()
        if r.returncode == 0 and tok:
            os.makedirs(os.path.dirname(caminho), exist_ok=True)
            fd = os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(tok + "\n")
            return caminho
        time.sleep(0.3)
    raise RuntimeError("falha ao emitir token no T3 isolado")


def adicionar_projeto(t3iso, base_dir, pasta):
    import re
    # A CLI pode rodar antes de o servidor recem-iniciado atender o RPC e cair na trava
    # local ("ServerAlreadyRunningError"); tenta de novo por ate 20 s (so leitura/criacao
    # do projeto no T3 isolado).
    fim = time.time() + 20.0
    ultimo = ""
    while time.time() < fim:
        r = rodar(t3iso_argv(t3iso, base_dir, "project", "add", pasta), timeout=20)
        if r.returncode == 0:
            m = re.search(r"Added project\s+(\S+)", r.stdout or "")
            return m.group(1) if m else (r.stdout or "").strip()
        ultimo = texto(r)[:200]
        time.sleep(0.3)
    raise RuntimeError("project add falhou: " + ultimo)


def mcp_call(base, token, method, params, name=None, timeout=15):
    p = dict(params)
    p["_meta"] = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientCapabilities": {"extensions": {"io.modelcontextprotocol/events": {}}},
        "io.modelcontextprotocol/clientInfo": {"name": "prova-setup", "version": "1"},
    }
    h = {
        "accept": "application/json, text/event-stream",
        "content-type": "application/json",
        "authorization": "Bearer " + token,
        "mcp-method": method,
        "mcp-protocol-version": "2026-07-28",
    }
    n = name if name is not None else params.get("name")
    if n:
        h["mcp-name"] = n
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": p}).encode()
    req = urllib.request.Request(base + "/mcp", body, h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            st = r.status
    except urllib.error.HTTPError as e:
        raw = e.read()
        st = e.code
    try:
        return st, json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return st, raw.decode("utf-8", "replace")


def esperar_modelo(base, op_token, instance, model, timeout=15.0):
    fim = time.time() + timeout
    while time.time() < fim:
        st, j = mcp_call(base, op_token, "tools/call", {
            "name": "orchestrator_capabilities", "arguments": {}}, name="orchestrator_capabilities")
        sc = ((j or {}).get("result") or {}).get("structuredContent") or {}
        for p in sc.get("providers", []) or []:
            if p.get("providerInstanceId") == instance and any(
                    m.get("id") == model for m in (p.get("models") or [])):
                return True
        time.sleep(0.25)
    return False


def lancar_thread(base, op_token, project_id, title, instance="mockAcp", model="mock-model"):
    if instance == "mockAcp":
        esperar_modelo(base, op_token, instance, model)
    st, j = mcp_call(base, op_token, "tools/call", {
        "name": "t3_thread_launch",
        "arguments": {
            "projectId": project_id,
            "title": title,
            "message": "pedido de teste",
            "modelSelection": {"instanceId": instance, "model": model},
            "runtimeMode": "approval-required",
        },
    }, name="t3_thread_launch")
    if st != 200 or not isinstance(j, dict):
        raise RuntimeError(f"launch status={st}")
    res = j.get("result", {})
    sc = res.get("structuredContent", {})
    if res.get("isError"):
        det = ""
        try:
            det = res.get("content", [{}])[0].get("text", "")[:300]
        except Exception:
            pass
        raise RuntimeError("launch tool error: " + det)
    return sc.get("threadId", "")


def lancar_thread_retry(base, op_token, project_id, title, instance="mockAcp", model="mock-model", timeout=12.0):
    fim = time.time() + timeout
    ultimo = ""
    while time.time() < fim:
        try:
            tid = lancar_thread(base, op_token, project_id, title, instance, model)
            if tid:
                return tid
        except Exception as e:
            ultimo = str(e)
        time.sleep(0.3)
    raise RuntimeError("launch retry falhou: " + ultimo)


def ler_arquivo(path):
    try:
        with open(path, "r", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def esperar_texto(path, trecho, timeout=10.0):
    fim = time.time() + timeout
    while time.time() < fim:
        if trecho in ler_arquivo(path):
            return True
        time.sleep(0.05)
    return False


def esperar_contagem(path, trecho, n, timeout=10.0):
    fim = time.time() + timeout
    while time.time() < fim:
        if ler_arquivo(path).count(trecho) >= n:
            return True
        time.sleep(0.05)
    return False


def p50_p95(valores):
    if not valores:
        return (0.0, 0.0)
    v = sorted(valores)
    p50 = v[len(v) // 2] if len(v) % 2 else (v[len(v) // 2 - 1] + v[len(v) // 2]) / 2.0
    idx = int(0.95 * (len(v) - 1))
    return p50, v[idx]


def iso_para_ms(s):
    from datetime import datetime
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() * 1000.0


# ---------------------------------------------------------------- Windows: memoria/CPU/pausa
if WIN:
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll", use_last_error=True)

    class _PMC(ctypes.Structure):
        _fields_ = [
            ("cb", wt.DWORD),
            ("PageFaultCount", wt.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    _k32.K32GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(_PMC), wt.DWORD]
    _k32.K32GetProcessMemoryInfo.restype = wt.BOOL

    def rss_kb_pid(pid):
        """Working set do processo em KB (substitui ps -o rss= no Windows)."""
        h = _k32.OpenProcess(0x0400 | 0x0010, False, wt.DWORD(pid))  # QUERY_INFORMATION | VM_READ
        if not h:
            return 0
        try:
            pmc = _PMC()
            pmc.cb = ctypes.sizeof(_PMC)
            if not _k32.K32GetProcessMemoryInfo(wt.HANDLE(h), ctypes.byref(pmc), pmc.cb):
                return 0
            return int(pmc.WorkingSetSize // 1024)
        finally:
            _k32.CloseHandle(wt.HANDLE(h))

    def cpu_s_pid(pid):
        """Tempo de CPU (usuario+kernel) do processo em segundos (substitui ps -o time=)."""
        h = _k32.OpenProcess(0x1000, False, wt.DWORD(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            c, e, kt, ut = wt.FILETIME(), wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
            if not _k32.GetProcessTimes(wt.HANDLE(h), ctypes.byref(c), ctypes.byref(e), ctypes.byref(kt), ctypes.byref(ut)):
                return None
            def ft(f):
                return (f.dwHighDateTime << 32) | f.dwLowDateTime
            return (ft(kt) + ft(ut)) / 1e7  # unidades de 100 ns
        finally:
            _k32.CloseHandle(wt.HANDLE(h))

    def suspender_processo(p):
        h = _k32.OpenProcess(0x0800, False, wt.DWORD(p.pid))  # PROCESS_SUSPEND_RESUME
        if not h:
            raise OSError("OpenProcess para suspender")
        try:
            _ntdll.NtSuspendProcess(wt.HANDLE(h))
        finally:
            _k32.CloseHandle(wt.HANDLE(h))

    def continuar_processo(p):
        h = _k32.OpenProcess(0x0800, False, wt.DWORD(p.pid))
        if not h:
            raise OSError("OpenProcess para continuar")
        try:
            _ntdll.NtResumeProcess(wt.HANDLE(h))
        finally:
            _k32.CloseHandle(wt.HANDLE(h))
else:
    def rss_kb_pid(pid):
        r = rodar(["ps", "-o", "rss=", "-p", str(pid)], timeout=3)
        try:
            return int(r.stdout.strip())
        except Exception:
            return 0

    def cpu_s_pid(pid):
        r = rodar(["ps", "-o", "time=", "-p", str(pid)], timeout=3)
        txt = (r.stdout or "").strip()
        if not txt:
            return None
        partes = txt.split(":")
        try:
            if len(partes) == 2:
                return int(partes[0]) * 60 + float(partes[1])
            if len(partes) == 3:
                return int(partes[0]) * 3600 + int(partes[1]) * 60 + float(partes[2])
        except ValueError:
            return None
        return None

    def suspender_processo(p):
        p.send_signal(signal.SIGSTOP)

    def continuar_processo(p):
        p.send_signal(signal.SIGCONT)
