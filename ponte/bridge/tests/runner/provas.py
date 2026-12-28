#!/usr/bin/env python3
"""Provas do modulo runner no Windows, macOS e Linux (Blood 0.0.23).

Conjunto unico para os tres sistemas: o que muda por SO esta marcado com
IS_WIN / IS_MAC / IS_LINUX e, onde nao se aplica, o check sai como PULADO.

- filho, neto e bisneto no grupo (POSIX) ou Job Object (Windows); prazo,
  cancelamento e (so Windows) morte forcada do runner;
- 100 execucoes com filho que cria neto imediatamente, zero sobra;
- 40 argumentos hostis conferidos byte a byte;
- recusa de .bat/.cmd e outras extensoes (so Windows);
- 500 execucoes com numero estavel de handles (so Windows).
Sobras conferidas por PID + hora de criacao, nunca por nome.

Uso: python3 provas.py <runner_prova> <pasta_de_trabalho>
"""
import ctypes
import json
import os
import shutil
import signal
import subprocess
import sys
import time

if len(sys.argv) < 3:
    print("uso: provas.py BIN WORK", flush=True)
    sys.exit(2)

BIN = os.path.abspath(sys.argv[1])
WORK = os.path.abspath(sys.argv[2])
PY = os.path.abspath(sys.executable)
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
SYSROOT = os.environ.get("SystemRoot") or r"C:\Windows"
HOSTNAME = os.path.join(SYSROOT, "System32", "hostname.exe") if IS_WIN else ""
ENV_ARGS = ["--env", "SystemRoot=" + SYSROOT] if IS_WIN else []
SISTEMA = "windows" if IS_WIN else ("macos" if IS_MAC else "linux")
PROGRAMA_INEXISTENTE = r"C:\nao\existe\programa-xyz.exe" if IS_WIN else "/nao/existe/programa-xyz"

# ---------------------------------------------------------------------------
# Hora de criacao + liveness por PID (Windows: FILETIME; Linux: /proc; macOS: ps)
# ---------------------------------------------------------------------------
if IS_WIN:
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    SYNCHRONIZE = 0x00100000
    PROCESS_TERMINATE = 0x0001
    WAIT_TIMEOUT = 0x102
    WAIT_OBJECT_0 = 0

    from ctypes import wintypes as _wt

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", _wt.DWORD), ("dwHighDateTime", _wt.DWORD)]

    _k32.OpenProcess.argtypes = [_wt.DWORD, _wt.BOOL, _wt.DWORD]
    _k32.OpenProcess.restype = _wt.HANDLE
    _k32.CloseHandle.argtypes = [_wt.HANDLE]
    _k32.CloseHandle.restype = _wt.BOOL
    _k32.GetProcessTimes.argtypes = [
        _wt.HANDLE,
        ctypes.POINTER(FILETIME),
        ctypes.POINTER(FILETIME),
        ctypes.POINTER(FILETIME),
        ctypes.POINTER(FILETIME),
    ]
    _k32.GetProcessTimes.restype = _wt.BOOL
    _k32.WaitForSingleObject.argtypes = [_wt.HANDLE, _wt.DWORD]
    _k32.WaitForSingleObject.restype = _wt.DWORD
    _k32.TerminateProcess.argtypes = [_wt.HANDLE, _wt.UINT]
    _k32.TerminateProcess.restype = _wt.BOOL

    def _abrir(pid, acesso):
        if not pid or int(pid) <= 0:
            return None
        h = _k32.OpenProcess(acesso, False, int(pid))
        return h if h else None


def creation_token(pid):
    """Token da hora de criacao do processo; None se o PID nao existe."""
    if not pid or int(pid) <= 0:
        return None
    pid = int(pid)
    if IS_WIN:
        h = _abrir(pid, PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE)
        if not h:
            return None
        try:
            c, e, k, u = FILETIME(), FILETIME(), FILETIME(), FILETIME()
            if not _k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
                return None
            return str((c.dwHighDateTime << 32) | c.dwLowDateTime)
        finally:
            _k32.CloseHandle(h)
    if IS_LINUX:
        try:
            with open(f"/proc/{pid}/stat", "r", encoding="ascii", errors="replace") as f:
                s = f.read()
            return "L" + s[s.rfind(")") + 2:].split()[19]
        except Exception:
            return None
    try:
        out = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "lstart="], capture_output=True, text=True).stdout.strip()
        return ("M" + "_".join(out.split())) if out else None
    except Exception:
        return None


def pid_alive(pid):
    if not pid or int(pid) <= 0:
        return False
    pid = int(pid)
    if IS_WIN:
        h = _abrir(pid, PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE)
        if not h:
            return False
        try:
            return _k32.WaitForSingleObject(h, 0) == WAIT_TIMEOUT
        finally:
            _k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def vivo_mesmo(pid, token):
    """Vivo E mesma hora de criacao. PID reciclado por outro processo conta como morto."""
    if not token:
        return False
    cur = creation_token(pid)
    if cur is None or str(cur) != str(token):
        return False
    return pid_alive(pid)


def matar_verificado(pid, token):
    """So para limpeza no fim: encerra o processo apenas se PID e criacao forem os registrados."""
    if not token or creation_token(pid) != str(token):
        return False
    pid = int(pid)
    if IS_WIN:
        h = _abrir(pid, PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE)
        if not h:
            return False
        try:
            c, e, k, u = FILETIME(), FILETIME(), FILETIME(), FILETIME()
            if not _k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
                return False
            if str((c.dwHighDateTime << 32) | c.dwLowDateTime) != str(token):
                return False
            if _k32.WaitForSingleObject(h, 0) == WAIT_OBJECT_0:
                return False
            return bool(_k32.TerminateProcess(h, 1))
        finally:
            _k32.CloseHandle(h)
    if not pid_alive(pid):
        return False
    try:
        os.kill(pid, signal.SIGKILL)
        return True
    except Exception:
        return False


REGISTRO = []  # (pid, token, rotulo) de todo processo criado pelas provas


def registrar(pid, token, rotulo):
    if pid and token:
        REGISTRO.append((int(pid), str(token), rotulo))


def esperar_mortos(entradas, limite=3.0):
    fim = time.time() + limite
    while True:
        vivas = [e for e in entradas if vivo_mesmo(e[0], e[1])]
        if not vivas or time.time() >= fim:
            return not vivas
        time.sleep(0.02)


# ---------------------------------------------------------------------------
# Programa de prova e utilitarios
# ---------------------------------------------------------------------------
class C:
    def __init__(self, nome):
        self.nome = nome
        self.ok = 0
        self.fal = 0
        self.pulados = 0

    def check(self, label, cond, detalhe=""):
        if cond:
            print(f"CHECK OK {self.nome}: {label}", flush=True)
            self.ok += 1
        else:
            print(f"CHECK FALHOU {self.nome}: {label}" + (f" | {detalhe}" if detalhe else ""), flush=True)
            self.fal += 1
        return bool(cond)

    def skip(self, label, motivo):
        print(f"CHECK PULADO {self.nome}: {label} | {motivo}", flush=True)
        self.pulados += 1

    def info(self, texto):
        print(f"INFO {self.nome}: {texto}", flush=True)

    def fim(self):
        print(f"RESUMO {self.nome} check_ok={self.ok} check_falhou={self.fal} check_pulado={self.pulados}", flush=True)
        if self.fal == 0:
            print(f"PARTE {self.nome} OK", flush=True)
            return 0
        print(f"PARTE {self.nome} FALHOU", flush=True)
        return 1


def rodar(args, timeout=60, close_fds=True):
    r = subprocess.run(
        [BIN, "run"] + args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        close_fds=close_fds,
    )
    linhas = r.stdout.strip().splitlines()
    try:
        data = json.loads(linhas[-1])
    except Exception:
        data = {"_raw": r.stdout, "_err": r.stderr, "_rc": r.returncode}
    return data


def ler_linhas(caminho, limite=3.0):
    """Le linhas 'nivel pid token nome pai' (tolera escrita em andamento)."""
    fim = time.time() + limite
    while True:
        try:
            with open(caminho, "r", encoding="ascii") as f:
                txt = f.read()
            out = []
            ok = True
            for linha in txt.splitlines():
                partes = linha.split()
                if len(partes) != 5:
                    ok = False
                    break
                out.append(
                    {
                        "nivel": int(partes[0]),
                        "pid": int(partes[1]),
                        "token": partes[2],
                        "nome": partes[3],
                        "pai": int(partes[4]),
                    }
                )
            if ok and out:
                return out
        except Exception:
            pass
        if time.time() >= fim:
            return []
        time.sleep(0.01)


def ler_arvore(prefixo, qtd=3, limite=4.0):
    """Espera os arquivos prefixo.0..prefixo.(qtd-1); cada um traz uma linha do nivel."""
    fim = time.time() + limite
    while True:
        linhas = []
        for i in range(qtd):
            ls = ler_linhas(f"{prefixo}.{i}", limite=0.01)
            if len(ls) != 1:
                linhas = []
                break
            linhas.append(ls[0])
        if len(linhas) == qtd:
            return linhas
        if time.time() >= fim:
            return linhas if len(linhas) == qtd else []
        time.sleep(0.01)


def ler_pidfile(caminho, limite=3.0):
    """Le 'pid token' de um arquivo de PID (token sem espacos nos tres sistemas)."""
    fim = time.time() + limite
    while True:
        try:
            with open(caminho, "r", encoding="ascii") as f:
                partes = f.read().split()
            if len(partes) == 2:
                return int(partes[0]), partes[1]
        except Exception:
            pass
        if time.time() >= fim:
            return 0, ""
        time.sleep(0.01)


# ---------------------------------------------------------------------------
# Ajudantes em Python (so nas provas), gravados em disco; o trecho TOKEN e
# comum aos tres sistemas.
# ---------------------------------------------------------------------------
TOKEN_SNIPPET = r'''
import os, sys, subprocess, time

def _creation(pid):
    if os.name == "nt":
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        class FT(ctypes.Structure):
            _fields_ = [("lo", ctypes.c_ulong), ("hi", ctypes.c_ulong)]
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        k.OpenProcess.restype = ctypes.c_void_p
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        k.GetProcessTimes.argtypes = [ctypes.c_void_p, ctypes.POINTER(FT), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        h = k.GetCurrentProcess() if pid == 0 else k.OpenProcess(0x101000, 0, pid)
        if not h:
            return None
        try:
            c, e, kk, u = FT(), FT(), FT(), FT()
            if not k.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(kk), ctypes.byref(u)):
                return None
            return str((c.hi << 32) | c.lo)
        finally:
            if pid != 0:
                k.CloseHandle(h)
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/%d/stat" % (os.getpid() if pid == 0 else pid), "r") as f:
                s = f.read()
            return "L" + s[s.rfind(")") + 2:].split()[19]
        except Exception:
            return None
    try:
        out = subprocess.run(["/bin/ps", "-p", str(os.getpid() if pid == 0 else pid), "-o", "lstart="], capture_output=True, text=True).stdout.strip()
        return ("M" + "_".join(out.split())) if out else None
    except Exception:
        return None
'''

ARVORE_CODE = TOKEN_SNIPPET + r'''
out_prefix = sys.argv[1]
level = int(sys.argv[2])
max_level = int(sys.argv[3])
sleep_s = float(sys.argv[4])
pai = int(sys.argv[5]) if len(sys.argv) > 5 else 0

nome = ["filho", "neto", "bisneto"][level] if level < 3 else "n%d" % level
meu = _creation(0)
with open(out_prefix + "." + str(level), "w", encoding="ascii") as f:
    f.write("%d %d %s %s %d\n" % (level, os.getpid(), meu, nome, pai))
    f.flush()

if level < max_level:
    subprocess.Popen([sys.executable, os.path.abspath(__file__), out_prefix, str(level + 1), str(max_level), str(sleep_s), str(os.getpid())])
time.sleep(sleep_s)
'''

IMED_CODE = TOKEN_SNIPPET + r'''
out_path = sys.argv[1]
meu = _creation(0)
neto = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
t_neto = _creation(neto.pid)
with open(out_path, "w", encoding="ascii") as f:
    f.write("0 %d %s filho 0\n1 %d %s neto %d\n" % (os.getpid(), meu, neto.pid, t_neto, os.getpid()))
    f.flush()
# sai imediatamente, sem esperar o neto (que dorme 60 s)
'''

ECO_CODE = r'''
import sys
out = sys.argv[1]
data = bytearray()
for a in sys.argv[2:]:
    b = a.encode("utf-8", "surrogateescape")
    data += len(b).to_bytes(4, "big") + b
with open(out, "wb") as f:
    f.write(data)
'''

DORMIR_CODE = TOKEN_SNIPPET + r'''
pidfile = sys.argv[1]
seg = float(sys.argv[2])
with open(pidfile, "w", encoding="ascii") as f:
    f.write("%d %s\n" % (os.getpid(), _creation(0)))
    f.flush()
time.sleep(seg)
'''

IGNORA_CODE = TOKEN_SNIPPET + r'''
import signal
pidfile = sys.argv[1]
seg = float(sys.argv[2])
with open(pidfile, "w", encoding="ascii") as f:
    f.write("%d %s\n" % (os.getpid(), _creation(0)))
    f.flush()
signal.signal(signal.SIGTERM, signal.SIG_IGN)
time.sleep(seg)
'''

FECHA_CODE = TOKEN_SNIPPET + r'''
pidfile, modo = sys.argv[1], sys.argv[2]
with open(pidfile, "w", encoding="ascii") as f:
    f.write("%d %s\n" % (os.getpid(), _creation(0)))
    f.flush()
if os.name == "nt":
    import ctypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetStdHandle.argtypes = [ctypes.c_long]
    k.GetStdHandle.restype = ctypes.c_void_p
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    k.CloseHandle(k.GetStdHandle(-11))
else:
    os.close(1)
time.sleep(60 if modo == "vive" else 0.1)
'''

FUGITIVO_CODE = TOKEN_SNIPPET + r'''
out_path = sys.argv[1]
if os.fork() == 0:
    os.setsid()
    with open(out_path, "w", encoding="ascii") as f:
        f.write("%d %s\n" % (os.getpid(), _creation(0)))
        f.flush()
    time.sleep(4)
    os._exit(0)
os.write(1, b"pronto\n")
# sai sem esperar o neto, que segura o cano de stdout por 4 s
'''

FUGITIVO_WIN_CODE = TOKEN_SNIPPET + r'''
out_path = sys.argv[1]
neto = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(4)"])
with open(out_path, "w", encoding="ascii") as f:
    f.write("%d %s %d\n" % (neto.pid, _creation(neto.pid), os.getpid()))
    f.flush()
os.write(1, b"pronto\n")
# sai sem esperar o neto, que segura o cano de stdout por 4 s
'''

BREAKAWAY_CODE = TOKEN_SNIPPET + r'''
pidfile = sys.argv[1]
import ctypes
k = ctypes.WinDLL("kernel32", use_last_error=True)
class SI(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_ulong), ("r", ctypes.c_byte * 100)]
class PI(ctypes.Structure):
    _fields_ = [("h", ctypes.c_void_p), ("t", ctypes.c_void_p), ("pid", ctypes.c_ulong), ("tid", ctypes.c_ulong)]
k.CreateProcessW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p]
k.ResumeThread.argtypes = [ctypes.c_void_p]
with open(pidfile, "w", encoding="ascii") as f:
    f.write("%d %s\n" % (os.getpid(), _creation(0)))
si = SI(); si.cb = ctypes.sizeof(SI); pi = PI()
cmd = '"%s" -c "import time; time.sleep(60)"' % sys.executable
ok = k.CreateProcessW(sys.executable, cmd, None, None, 0, 0x00000004 | 0x01000000, None, None, ctypes.byref(si), ctypes.byref(pi))
err = ctypes.get_last_error()
sys.stdout.buffer.write(("breakaway %d %d\n" % (1 if ok else 0, err)).encode("ascii"))
sys.stdout.buffer.flush()
if ok:
    with open(pidfile, "a", encoding="ascii") as f:
        f.write("%d %s\n" % (pi.pid, _creation(pi.pid)))
    k.ResumeThread(ctypes.c_void_p(pi.t))
    sys.stdout.buffer.write(("neto %d\n" % pi.pid).encode("ascii"))
    sys.stdout.buffer.flush()
time.sleep(60)
'''

# Ambiente recebido, nao o que o Python acrescenta ao iniciar (LC_CTYPE, PEP 538): no Linux
# vem do kernel; no macOS saem so os dois nomes que o proprio interpretador/sistema cria.
LE_ENV = (
    "import os,sys\n"
    "if sys.platform.startswith('linux'):\n"
    "    b=open('/proc/self/environ','rb').read()\n"
    "    e=[x.decode('utf-8') for x in b.split(b'\\0') if x]\n"
    "else:\n"
    "    fora={'LC_CTYPE','__CF_USER_TEXT_ENCODING'} if sys.platform=='darwin' else set()\n"
    "    e=[k+'='+v for k,v in os.environ.items() if k not in fora]\n"
)
ENV_CODE = LE_ENV + "open(sys.argv[1],'wb').write('|'.join(sorted(e)).encode('utf-8'))"
ENV_VAZIO_CODE = LE_ENV + "open(sys.argv[1],'wb').write(repr(sorted(e)).encode('utf-8'))"
# realpath: o Windows pode devolver a pasta em nome curto 8.3 (RUNNER~1)
CWD_CODE = "import os,sys; sys.stdout.buffer.write(os.path.realpath(os.getcwd()).encode('utf-8'))"
ECHO_STDIN_CODE = "import sys; d=sys.stdin.buffer.read(); sys.stdout.buffer.write(d)"
EXIT_CODE_PY = "import ctypes; ctypes.windll.kernel32.ExitProcess(%d)"
DOIS_LIMITES = (
    "import sys; sys.stdout.buffer.write(b'a'*250000); sys.stdout.buffer.flush(); "
    "sys.stderr.buffer.write(b'b'*250000); sys.stderr.buffer.flush()"
)
HERANCA_CODE = (
    "import ctypes,os\n"
    "k=ctypes.WinDLL('kernel32',use_last_error=True)\n"
    "k.GetFinalPathNameByHandleW.argtypes=[ctypes.c_void_p,ctypes.POINTER(ctypes.c_wchar),ctypes.c_ulong,ctypes.c_ulong]\n"
    "k.GetFinalPathNameByHandleW.restype=ctypes.c_ulong\n"
    "h=int(os.environ['PROVA_HANDLE'])\n"
    "buf=ctypes.create_unicode_buffer(1024)\n"
    "n=k.GetFinalPathNameByHandleW(ctypes.c_void_p(h),buf,1024,0)\n"
    "print(1 if (n>0 and os.path.basename(buf.value).lower()=='heranca.txt') else 0)\n"
)


def gravar(dir_, nome, conteudo):
    p = os.path.join(dir_, nome)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(conteudo)
    return p


def main():
    os.makedirs(WORK, exist_ok=True)
    c = C("runner")
    base = os.path.join(WORK, "d")
    ajudantes = os.path.join(WORK, "ajudantes")
    for d in (base, ajudantes):
        os.makedirs(d, exist_ok=True)
    arvore_py = gravar(ajudantes, "arvore.py", ARVORE_CODE)
    imed_py = gravar(ajudantes, "imed.py", IMED_CODE)
    eco_py = gravar(ajudantes, "eco.py", ECO_CODE)
    dormir_py = gravar(ajudantes, "dormir.py", DORMIR_CODE)
    fecha_py = gravar(ajudantes, "fecha.py", FECHA_CODE)
    ignora_py = gravar(ajudantes, "ignora.py", IGNORA_CODE)
    fugitivo_py = gravar(ajudantes, "fugitivo.py", FUGITIVO_CODE if not IS_WIN else FUGITIVO_WIN_CODE)
    breakaway_py = gravar(ajudantes, "breakaway.py", BREAKAWAY_CODE)

    num = {}

    # ------------------------------------------------------------------
    # 1. prazo com filho + neto + bisneto (grupo no POSIX, Job no Windows)
    # ------------------------------------------------------------------
    prefixo = os.path.join(base, "arvore_timeout")
    t0 = time.time()
    r = rodar(
        ["--program", PY, "--timeout-ms", "1000", "--max-output", "200000"] + ENV_ARGS + ["--",
         arvore_py, prefixo, "0", "2", "60"],
        timeout=30,
    )
    dt = time.time() - t0
    dt_netos = dt
    c.check("netos.timeout", r.get("timed_out") is True and r.get("ok") is False, str(r))
    c.check("netos.erro", "timeout" in (r.get("error") or ""), str(r))
    c.check("netos.elapsed", 0.85 <= dt <= 2.6, f"dt={dt:.2f}")
    arv = ler_arvore(prefixo, 3, limite=0.5)
    for a in arv:
        registrar(a["pid"], a["token"], "timeout:" + a["nome"])
    ok_pids = (
        len(arv) == 3
        and [a["nome"] for a in arv] == ["filho", "neto", "bisneto"]
        and len({a["pid"] for a in arv}) == 3
        and all(a["token"] for a in arv)
        and arv[1]["pai"] == arv[0]["pid"]
        and arv[2]["pai"] == arv[1]["pid"]
    )
    c.check("netos.pids", ok_pids, str(arv))
    mortos = len(arv) == 3 and esperar_mortos([(a["pid"], a["token"]) for a in arv], 2.5)
    c.check("netos.mortos", mortos, str([(a["pid"], vivo_mesmo(a["pid"], a["token"])) for a in arv]))

    # ------------------------------------------------------------------
    # 2. saida de 50 MB em stdout
    # ------------------------------------------------------------------
    t0 = time.time()
    r = rodar(
        ["--program", PY, "--timeout-ms", "20000", "--max-output", "200000"] + ENV_ARGS + ["--",
         "-c", "import sys; sys.stdout.buffer.write(b'x'*(50*1024*1024))"],
        timeout=40,
    )
    dt = time.time() - t0
    dt_big = dt
    c.check("50mb.ok", r.get("ok") is True and r.get("exit_code") == 0, str(r))
    c.check("50mb.limite", r.get("stdout_len") == 200000 and r.get("truncated") is True, str(r))
    c.check("50mb.tempo", dt < 10.0, f"dt={dt:.2f}")

    # 2b. 50 MB em stderr
    r = rodar(
        ["--program", PY, "--timeout-ms", "20000", "--max-output", "200000"] + ENV_ARGS + ["--",
         "-c", "import sys; sys.stderr.buffer.write(b'y'*(50*1024*1024))"],
        timeout=40,
    )
    c.check("50mb.stderr", r.get("ok") is True and r.get("stderr_len") == 200000 and r.get("truncated") is True, str(r))

    # ------------------------------------------------------------------
    # 3. ignora aviso gentil
    #    POSIX (macOS/Linux): SIGTERM ignorado, 3 s de carencia, SIGKILL -> -9
    #    Windows: sem aviso confiavel; encerra direto no prazo -> 0xC0000009
    # ------------------------------------------------------------------
    pf = os.path.join(base, "ign.pid")
    t0 = time.time()
    if IS_WIN:
        r = rodar(
            ["--program", PY, "--timeout-ms", "500", "--grace-ms", "3000", "--max-output", "200000"] + ENV_ARGS + ["--",
             dormir_py, pf, "60"],
            timeout=15,
        )
    else:
        r = rodar(
            ["--program", PY, "--timeout-ms", "500", "--grace-ms", "3000", "--max-output", "200000"] + ENV_ARGS + ["--",
             ignora_py, pf, "60"],
            timeout=15,
        )
    dt = time.time() - t0
    dt_ign = dt
    c.check("ignora.timeout", r.get("timed_out") is True and r.get("ok") is False, str(r))
    if IS_WIN:
        c.check("ignora.exit", r.get("exit_code") == 3221225481, str(r))  # 0xC0000009
        c.check("ignora.graca", 0.40 <= dt <= 2.0, f"dt={dt:.2f}")
    else:
        c.check("ignora.exit", r.get("exit_code") == -9, str(r))
        c.check("ignora.graca", 3.4 <= dt <= 5.2, f"dt={dt:.2f}")
    ipid, itoken = ler_pidfile(pf)
    registrar(ipid, itoken, "ignora")
    c.check("ignora.morto", ipid > 0 and esperar_mortos([(ipid, itoken)], 2.0), f"pid={ipid} vivo={vivo_mesmo(ipid, itoken)}")

    # ------------------------------------------------------------------
    # 4. fecha stdout e continua vivo -> timeout, sem travar
    # ------------------------------------------------------------------
    pf = os.path.join(base, "co.pid")
    t0 = time.time()
    r = rodar(
        ["--program", PY, "--timeout-ms", "500", "--max-output", "200000"] + ENV_ARGS + ["--",
         fecha_py, pf, "vive"],
        timeout=10,
    )
    dt = time.time() - t0
    dt_co = dt
    c.check("fecha_stdout.timeout", r.get("timed_out") is True and dt < 3.0, f"dt={dt:.2f} {r}")
    cpid, ctoken = ler_pidfile(pf)
    registrar(cpid, ctoken, "fecha_stdout")
    c.check("fecha_stdout.morto", cpid > 0 and esperar_mortos([(cpid, ctoken)], 2.0), f"pid={cpid}")

    # 4b. fecha stdout e sai 0 depois de 100 ms -> ok e espera o processo
    pf = os.path.join(base, "cs.pid")
    t0 = time.time()
    r = rodar(
        ["--program", PY, "--timeout-ms", "3000", "--max-output", "200000"] + ENV_ARGS + ["--",
         fecha_py, pf, "sai"],
        timeout=10,
    )
    dt = time.time() - t0
    cpid, ctoken = ler_pidfile(pf)
    registrar(cpid, ctoken, "fecha_sai")
    c.check("fecha_sai.ok", r.get("ok") is True and r.get("exit_code") == 0 and dt >= 0.08, f"dt={dt:.2f} {r}")

    # ------------------------------------------------------------------
    # 5. processo nao le stdin de 1 MB -> nao trava, timeout
    # ------------------------------------------------------------------
    in1m = os.path.join(base, "in1m.bin")
    with open(in1m, "wb") as f:
        f.write(b"a" * (1024 * 1024))
    pf = os.path.join(base, "nr.pid")
    t0 = time.time()
    r = rodar(
        ["--program", PY, "--timeout-ms", "500", "--stdin", in1m, "--max-output", "200000"] + ENV_ARGS + ["--",
         dormir_py, pf, "60"],
        timeout=10,
    )
    dt = time.time() - t0
    dt_nr = dt
    c.check("nao_le.stdin", r.get("timed_out") is True and dt < 3.0, f"dt={dt:.2f} {r}")
    npid, ntoken = ler_pidfile(pf)
    registrar(npid, ntoken, "nao_le")
    c.check("nao_le.morto", npid > 0 and esperar_mortos([(npid, ntoken)], 2.0), f"pid={npid}")

    # 5b. le 1 MB de stdin e devolve 1 MB (limite 200 kB por stream, drenado sem deadlock)
    t0 = time.time()
    r = rodar(
        ["--program", PY, "--timeout-ms", "5000", "--stdin", in1m, "--max-output", "200000"] + ENV_ARGS + ["--",
         "-c", ECHO_STDIN_CODE],
        timeout=15,
    )
    dt = time.time() - t0
    dt_cat = dt
    c.check(
        "cat.stdin",
        r.get("ok") is True and r.get("exit_code") == 0 and r.get("stdout_len") == 200000 and r.get("truncated") is True,
        f"dt={dt:.2f} {r}",
    )

    # ------------------------------------------------------------------
    # 6. inexistente
    # ------------------------------------------------------------------
    r = rodar(["--program", PROGRAMA_INEXISTENTE, "--timeout-ms", "1000", "--max-output", "200000"] + ENV_ARGS, timeout=10)
    c.check("inexistente", r.get("ok") is False and r.get("exit_code") is None and str(r.get("failure", "")).startswith("spawn:"), str(r))

    # 7. sem permissao: POSIX arquivo 0600 sem bit de execucao; Windows arquivo .exe que nao e PE valido
    if IS_WIN:
        sem_exec = os.path.join(base, "sem_exec.exe")
        with open(sem_exec, "w", encoding="utf-8") as f:
            f.write("isto nao e um executavel PE\n")
        r = rodar(["--program", sem_exec, "--timeout-ms", "1000", "--max-output", "200000"] + ENV_ARGS, timeout=10)
    else:
        sem_exec = os.path.join(base, "sem_exec.sh")
        with open(sem_exec, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\necho oi\n")
        os.chmod(sem_exec, 0o600)
        r = rodar(["--program", sem_exec, "--timeout-ms", "1000", "--max-output", "200000"] + ENV_ARGS, timeout=10)
    c.check("sem_permissao", r.get("ok") is False and r.get("exit_code") is None and str(r.get("failure", "")).startswith("spawn:"), str(r))

    # ------------------------------------------------------------------
    # 7b. neto que segura o stdout depois que o lider sai nao prende a resposta
    #     POSIX: neto foge do grupo com setsid e vive 4 s (so a espera curta)
    #     Windows: nao ha fuga (Job Object); o neto e morto ao fechar o Job
    # ------------------------------------------------------------------
    pf = os.path.join(base, "fuga.pid")
    r = rodar(
        ["--program", PY, "--timeout-ms", "20000", "--grace-ms", "500", "--max-output", "200000"] + ENV_ARGS + ["--",
         fugitivo_py, pf],
        timeout=30,
    )
    if IS_WIN:
        time.sleep(0.05)
        fpid, ftoken = 0, ""
        if os.path.exists(pf):
            partes = open(pf, "r", encoding="ascii").read().split()
            if len(partes) == 3:
                fpid, ftoken = int(partes[0]), partes[1]
                registrar(fpid, ftoken, "fugitivo_neto")
        f_ok = (
            r.get("ok") is True and r.get("exit_code") == 0 and r.get("stdout_head") == "pronto\n"
            and r.get("elapsed_ms", 99999) < 2000 and fpid > 0 and esperar_mortos([(fpid, ftoken)], 2.5)
        )
        detalhe = str(r) + f" neto={fpid} vivo={vivo_mesmo(fpid, ftoken)}"
    else:
        fpid, ftoken = ler_pidfile(pf, limite=2.0)
        registrar(fpid, ftoken, "fugitivo_neto")
        # o fugitivo dorme 4 s e sai sozinho (como o sleep(4) da prova original)
        esperar_mortos([(fpid, ftoken)], 6.0)
        f_ok = (
            r.get("ok") is True and r.get("exit_code") == 0 and r.get("stdout_head") == "pronto\n"
            and r.get("elapsed_ms", 99999) < 2000 and fpid > 0
        )
        detalhe = str(r) + f" fugitivo={fpid}"
    c.check("neto_fugitivo_nao_prende", f_ok, detalhe)

    # ------------------------------------------------------------------
    # 7c. (so Windows) tentativa de fuga do Job Object com CREATE_BREAKAWAY_FROM_JOB
    # ------------------------------------------------------------------
    if IS_WIN:
        pf = os.path.join(base, "breakaway.pid")
        r = rodar(
            ["--program", PY, "--timeout-ms", "900", "--max-output", "20000"] + ENV_ARGS + ["--",
             breakaway_py, pf],
            timeout=15,
        )
        linhas_b = []
        if os.path.exists(pf):
            for linha in open(pf, "r", encoding="ascii").read().splitlines():
                ps = linha.split()
                if len(ps) == 2:
                    linhas_b.append((int(ps[0]), ps[1]))
        for bpid, btoken in linhas_b:
            registrar(bpid, btoken, "breakaway")
        c.check(
            "job.sem_fuga",
            r.get("timed_out") is True and r.get("stdout_head") == "breakaway 0 5\n" and len(linhas_b) == 1
            and esperar_mortos(linhas_b[:1], 2.0),
            str(r) + f" linhas={linhas_b}",
        )
    else:
        c.skip("job.sem_fuga", "so Windows (Job Object); POSIX nao tem fuga por CREATE_BREAKAWAY_FROM_JOB")

    # ------------------------------------------------------------------
    # 8. cancelamento: filho + neto + bisneto encerrados pelo escopo cancelado
    # ------------------------------------------------------------------
    prefixo = os.path.join(base, "arvore_cancela")
    p = subprocess.Popen(
        [BIN, "run", "--program", PY, "--timeout-ms", "30000", "--cancel-after-ms", "6000",
         "--max-output", "200000"] + ENV_ARGS + ["--", arvore_py, prefixo, "0", "2", "60"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
    )
    # 6 s dao folga para a arvore de 3 processos nascer mesmo com a maquina ocupada
    t0 = time.time()
    arv = ler_arvore(prefixo, 3, limite=5.5)
    for a in arv:
        registrar(a["pid"], a["token"], "cancela:" + a["nome"])
    vivos_antes = sum(1 for a in arv if vivo_mesmo(a["pid"], a["token"]))
    saida, err = p.communicate(timeout=20)
    dt = time.time() - t0
    try:
        rc = json.loads(saida.strip().splitlines()[-1])
    except Exception:
        rc = {"_raw": saida, "_err": err}
    dt_cancela = dt
    c.check("cancela.cancelled", rc.get("cancelled") is True and rc.get("ok") is False and rc.get("failure") == "cancelled", str(rc))
    c.check("cancela.erro", rc.get("error") == "cancelled", str(rc))
    c.check("cancela.elapsed", 5.8 <= dt <= 8.7 and len(arv) == 3 and vivos_antes == 3, f"dt={dt:.2f} arv={len(arv)} vivos_antes={vivos_antes}")
    c.check(
        "cancela.mortos",
        len(arv) == 3 and esperar_mortos([(a["pid"], a["token"]) for a in arv], 2.5),
        str([(a["pid"], a["nome"], vivo_mesmo(a["pid"], a["token"])) for a in arv]),
    )

    # ------------------------------------------------------------------
    # 9. (so Windows) morte forcada do runner: KILL_ON_JOB_CLOSE encerra a arvore
    # ------------------------------------------------------------------
    if IS_WIN:
        prefixo = os.path.join(base, "arvore_morte")
        p = subprocess.Popen(
            [BIN, "run", "--program", PY, "--timeout-ms", "60000", "--max-output", "200000"] + ENV_ARGS + ["--",
             arvore_py, prefixo, "0", "2", "60"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
        )
        arv = ler_arvore(prefixo, 3, limite=6.0)
        for a in arv:
            registrar(a["pid"], a["token"], "morte:" + a["nome"])
        vivos_antes = sum(1 for a in arv if vivo_mesmo(a["pid"], a["token"]))
        c.check("morte.vivos", p.poll() is None and len(arv) == 3 and vivos_antes == 3, f"poll={p.poll()} arv={len(arv)} vivos={vivos_antes}")
        # Mata so o processo runner que esta prova criou (Popen.kill -> TerminateProcess).
        p.kill()
        p.communicate(timeout=10)
        c.check("morte.runner", p.poll() is not None and p.returncode != 0, f"rc={p.returncode}")
        c.check(
            "morte.mortos",
            len(arv) == 3 and esperar_mortos([(a["pid"], a["token"]) for a in arv], 5.0),
            str([(a["pid"], a["nome"], vivo_mesmo(a["pid"], a["token"])) for a in arv]),
        )
    else:
        c.skip("morte.vivos", "so Windows: Job Object KILL_ON_JOB_CLOSE; POSIX nao encerra arvore se o runner morre")
        c.skip("morte.runner", "so Windows: Job Object KILL_ON_JOB_CLOSE")
        c.skip("morte.mortos", "so Windows: Job Object KILL_ON_JOB_CLOSE")

    # ------------------------------------------------------------------
    # 10. 100 execucoes com filho que cria neto imediatamente, zero sobra
    # ------------------------------------------------------------------
    imed_dir = os.path.join(base, "imed100")
    os.makedirs(imed_dir, exist_ok=True)
    t0 = time.time()
    ok100 = 0
    entradas100 = []
    for k in range(100):
        arq = os.path.join(imed_dir, f"{k}.txt")
        r = rodar(
            ["--program", PY, "--timeout-ms", "8000", "--max-output", "20000"] + ENV_ARGS + ["--", imed_py, arq],
            timeout=20,
        )
        if r.get("ok") is True and r.get("exit_code") == 0:
            ok100 += 1
        for a in ler_linhas(arq, limite=2.0):
            entradas100.append(a)
            registrar(a["pid"], a["token"], f"imed100[{k}]:{a['nome']}")
    dt_imed = time.time() - t0
    c.check("imed100.contagem", len(entradas100) == 200 and all(a["token"] for a in entradas100), f"linhas={len(entradas100)}")
    c.check("imed100.ok", ok100 == 100, f"ok={ok100}")
    vivas100 = [(a["pid"], a["nome"]) for a in entradas100 if vivo_mesmo(a["pid"], a["token"])]
    if vivas100:
        esperar_mortos([(a["pid"], a["token"]) for a in entradas100], 3.0)
        vivas100 = [(a["pid"], a["nome"]) for a in entradas100 if vivo_mesmo(a["pid"], a["token"])]
    c.check("imed100.sobras", len(vivas100) == 0, f"vivas={vivas100[:6]} de {len(entradas100)}")

    # ------------------------------------------------------------------
    # 11. 40 argumentos hostis conferidos byte a byte
    # ------------------------------------------------------------------
    args_hostis = [
        "", " ", "simples", "com espaço", "  dois  espaços  ", 'com "aspas"', '"', '""',
        "barra\\final\\", "barra\\\\dupla\\final\\\\", "\\", "\\\\",
        'antes\\"depois', '\\"', '"aspas" e \\barra\\final\\',
        "tab\taqui", "quebra\nlinha", "retorno\r\nlinha",
        "ação ção €", "emoji 🚀🧪👨‍👩‍👧‍👦", "日本語 中文 한국어", "Ω≈ç√∫˜µ≤≥÷",
        "a" * 1000, "\\" * 50 + '"' + "\\" * 50,
        "& calc", "| more", "> arquivo", "< entrada", "^ escape",
        "%PATH%", "!VAR!", "$(nao_executa)", "`nao_executa`", "--flag", "-c", "/C echo",
        "a=b;c=d", "'aspas simples'", "arg=com=iguais", "\u00a0espaço\u2003fino",
    ]
    saida_args = os.path.join(base, "args.bin")
    r = rodar(
        ["--program", PY, "--timeout-ms", "5000", "--max-output", "200000"] + ENV_ARGS + ["--",
         eco_py, saida_args] + args_hostis,
        timeout=15,
    )
    c.check("args.ok", r.get("ok") is True and r.get("exit_code") == 0, str(r))
    esperado = bytearray()
    for a in args_hostis:
        b = a.encode("utf-8", "surrogatepass")
        esperado += len(b).to_bytes(4, "big") + b
    obtido = open(saida_args, "rb").read() if os.path.exists(saida_args) else b""
    c.check("args.bytes", len(args_hostis) == 40 and obtido == bytes(esperado), f"recebido={len(obtido)} esperado={len(esperado)}")
    r = rodar(["--program", PY, "--timeout-ms", "1000", "--arg-nul"] + ENV_ARGS, timeout=10)
    c.check("args.nul", r.get("ok") is False and r.get("exit_code") is None and str(r.get("failure", "")).startswith("spawn:"), str(r))

    # ------------------------------------------------------------------
    # 12. recusas de caminho/extensao
    # ------------------------------------------------------------------
    # relativo: recusado nos tres sistemas
    r = rodar(["--program", "nao_absoluto.exe", "--timeout-ms", "1000"] + ENV_ARGS, timeout=10)
    c.check("recusa.relativo", r.get("ok") is False and r.get("exit_code") is None and str(r.get("failure", "")).startswith("spawn:"), str(r))

    if IS_WIN:
        def script_bat(caminho, marker):
            os.makedirs(os.path.dirname(caminho), exist_ok=True)
            with open(caminho, "w", encoding="ascii", newline="\r\n") as f:
                f.write("@echo off\r\necho EXECUTOU> \"%s\"\r\n" % marker)

        bat_marker = os.path.join(base, "bat_executou.txt")
        cmd_marker = os.path.join(base, "cmd_executou.txt")
        espaco_dir = os.path.join(base, "dir com espaço")
        os.makedirs(espaco_dir, exist_ok=True)
        bat = os.path.join(base, "malicioso.bat")
        cmd = os.path.join(base, "malicioso.cmd")
        bat_esp = os.path.join(espaco_dir, "meu script.bat")
        script_bat(bat, bat_marker)
        script_bat(cmd, cmd_marker)
        script_bat(bat_esp, bat_marker)
        r_bat = rodar(["--program", bat, "--timeout-ms", "3000"] + ENV_ARGS + ["--", "&", "echo", "oi"], timeout=10)
        c.check("recusa.bat", r_bat.get("ok") is False and r_bat.get("exit_code") is None and str(r_bat.get("failure", "")).startswith("spawn:") and not os.path.exists(bat_marker), str(r_bat))
        r_cmd = rodar(["--program", cmd, "--timeout-ms", "3000"] + ENV_ARGS + ["--", "/c", "echo", "oi"], timeout=10)
        c.check("recusa.cmd", r_cmd.get("ok") is False and r_cmd.get("exit_code") is None and str(r_cmd.get("failure", "")).startswith("spawn:") and not os.path.exists(cmd_marker), str(r_cmd))
        extras = [
            os.path.join(base, "malicioso.BAT"),
            bat + ".",
            bat + " ",
            cmd + "::$DATA",
            bat_esp,
            os.path.join(base, "malicioso.vbs"),
            os.path.join(base, "malicioso.ps1"),
            os.path.join(base, "malicioso.js"),
            os.path.join(base, "malicioso.wsf"),
            os.path.join(base, "sem_extensao"),
        ]
        for e in extras:
            if not os.path.exists(e) and "::" not in e and not e.endswith(".") and not e.endswith(" "):
                with open(e, "w", encoding="ascii") as f:
                    f.write("nao deveria executar\n")
        dir_exe = os.path.join(base, "pasta.exe")
        os.makedirs(dir_exe, exist_ok=True)
        extras.append(dir_exe)
        falhas_extras = []
        for e in extras:
            rr = rodar(["--program", e, "--timeout-ms", "2000"] + ENV_ARGS + ["--", "x"], timeout=10)
            if not (rr.get("ok") is False and rr.get("exit_code") is None and str(rr.get("failure", "")).startswith("spawn:")):
                falhas_extras.append((e, rr))
        c.check("recusa.extras", len(falhas_extras) == 0 and not os.path.exists(bat_marker) and not os.path.exists(cmd_marker), str(falhas_extras[:3]))

        caminhos = [
            r"\\localhost\C$\Windows\System32\hostname.exe",
            r"\\?\C:\Windows\System32\hostname.exe",
            "C:hostname.exe",
            "hostname.exe",
            r"\Windows\System32\hostname.exe",
        ]
        falhas_cam = []
        for cam in caminhos:
            rr = rodar(["--program", cam, "--timeout-ms", "1000"] + ENV_ARGS, timeout=10)
            if not (rr.get("ok") is False and rr.get("exit_code") is None and str(rr.get("failure", "")).startswith("spawn:") and "absolute" in str(rr.get("failure", ""))):
                falhas_cam.append((cam, rr))
        c.check("recusa.caminhos", len(falhas_cam) == 0, str(falhas_cam[:2]))
    else:
        for label, motivo in (
            ("recusa.bat", "so Windows: .bat/.cmd via cmd.exe"),
            ("recusa.cmd", "so Windows: .bat/.cmd via cmd.exe"),
            ("recusa.extras", "so Windows: extensoes/ADS/atalhos do Windows"),
            ("recusa.caminhos", "so Windows: UNC, C:x, \\raiz"),
        ):
            c.skip(label, motivo)

    # NUL em programa/ambiente e ambiente malformado (os tres sistemas)
    falhas_nul = []
    rp = rodar(["--program", PY, "--program-nul", "--timeout-ms", "1000"], timeout=10)
    if not (rp.get("failure", "").startswith("spawn:") and rp.get("exit_code") is None):
        falhas_nul.append(("program-nul", rp))
    re_ = rodar(["--program", PY, "--env-nul", "--timeout-ms", "1000"], timeout=10)
    if not (re_.get("failure", "").startswith("spawn:") and re_.get("exit_code") is None):
        falhas_nul.append(("env-nul", re_))
    for env_mal in ("SEMIGUAL", "=valor", ""):
        rm = rodar(["--program", PY, "--timeout-ms", "1000", "--env", env_mal], timeout=10)
        if not (rm.get("failure", "").startswith("spawn:") and rm.get("exit_code") is None):
            falhas_nul.append((f"env[{env_mal!r}]", rm))
    c.check("hostis.nul", len(falhas_nul) == 0, str(falhas_nul[:3]))

    if IS_WIN:
        # comando maior que o limite de 32.767 unidades UTF-16 do CreateProcessW: Spawn, sem crash
        rg = rodar(["--program", PY, "--arg-gigante", "--timeout-ms", "1000"] + ENV_ARGS, timeout=10)
        c.check("hostis.gigante", rg.get("ok") is False and rg.get("exit_code") is None and str(rg.get("failure", "")).startswith("spawn:"), str(rg))
    else:
        c.skip("hostis.gigante", "so Windows: limite de 32.767 unidades UTF-16 do CreateProcessW")

    # ------------------------------------------------------------------
    # 13. (so Windows) 500 execucoes com numero estavel de handles
    # ------------------------------------------------------------------
    if IS_WIN:
        tiny = os.path.join(base, "tiny.bin")
        with open(tiny, "wb") as g:
            g.write(b"oi\n")
        t0 = time.time()
        r = rodar(
            ["--program", HOSTNAME, "--timeout-ms", "5000", "--stdin", tiny, "--repeat", "500", "--max-output", "20000"],
            timeout=120,
        )
        dt_handles = time.time() - t0
        c.check("handles.ok", r.get("repeat_ok") == 500 and r.get("repeat_fail") == 0, str(r))
        c.check(
            "handles.estavel",
            r.get("handles_before", 0) > 0 and r.get("handles_before") == r.get("handles_after"),
            f"antes={r.get('handles_before')} depois={r.get('handles_after')} dt={dt_handles:.1f}s",
        )
    else:
        dt_handles = 0.0
        c.skip("handles.ok", "so Windows: contagem de handles (GetProcessHandleCount)")
        c.skip("handles.estavel", "so Windows: contagem de handles (GetProcessHandleCount)")

    # ------------------------------------------------------------------
    # 14. extras: codigo u32 bruto e handles herdados (Windows); ambiente,
    #     cwd e limite por stream (os tres)
    # ------------------------------------------------------------------
    if IS_WIN:
        falhas_u32 = []
        for code in (0xC0000005, 0x0100, 259, 0xFFFFFFFF, 7):
            ru = rodar(["--program", PY, "--timeout-ms", "5000", "--max-output", "1000"] + ENV_ARGS + ["--",
                        "-c", EXIT_CODE_PY % code], timeout=15)
            if not (ru.get("ok") is True and ru.get("exit_code") == code and ru.get("failure") == "none"):
                falhas_u32.append((hex(code), ru.get("exit_code"), ru.get("failure")))
        c.check("exit.u32", len(falhas_u32) == 0, str(falhas_u32))

        prog_dir = os.path.join(base, "dir com espaço ç")
        os.makedirs(prog_dir, exist_ok=True)
        prog_copia = os.path.join(prog_dir, "meu programa.exe")
        shutil.copyfile(HOSTNAME, prog_copia)
        r1 = rodar(["--program", SYSROOT.replace("\\", "/") + "/System32/hostname.exe", "--timeout-ms", "5000"] + ENV_ARGS, timeout=15)
        r2 = rodar(["--program", prog_copia, "--timeout-ms", "5000"] + ENV_ARGS, timeout=15)
        c.check(
            "programa.formas",
            r1.get("ok") is True and r1.get("exit_code") == 0 and r2.get("ok") is True and r2.get("exit_code") == 0
            and r1.get("stdout_len", 0) > 0 and r1.get("stdout_head") == r2.get("stdout_head"),
            f"r1={r1} r2={r2}",
        )
    else:
        c.skip("exit.u32", "so Windows: codigo de saida e DWORD u32; POSIX tem 8 bits/sinal")
        c.skip("programa.formas", "so Windows: C:/ e copia de hostname.exe")

    env_out = os.path.join(base, "env_out.bin")
    r = rodar(
        ["--program", PY, "--timeout-ms", "5000", "--env", "SystemRoot=" + SYSROOT,
         "--env", "PROVA_A=um", "--env", "PROVA_B=dois com espaço", "--env", "PROVA_C=com=iguais",
         "--env", "PROVA_U=ação 🚀", "--env", "PROVA_VAZIO=", "--", "-c", ENV_CODE, env_out],
        timeout=15,
    )
    # No Windows o Python maiusculiza as chaves de os.environ; no POSIX preserva.
    chave_sys = "SYSTEMROOT" if IS_WIN else "SystemRoot"
    esperado_env = (
        f"PROVA_A=um|PROVA_B=dois com espaço|PROVA_C=com=iguais|PROVA_U=ação 🚀|PROVA_VAZIO=|{chave_sys}={SYSROOT}"
    ).encode("utf-8")
    obtido_env = open(env_out, "rb").read() if os.path.exists(env_out) else b"?"
    c.check("env.exato", r.get("ok") is True and r.get("exit_code") == 0 and obtido_env == esperado_env, f"{r} obtido={obtido_env!r} esperado={esperado_env!r}")
    env_vazio_out = os.path.join(base, "env_vazio.bin")
    r = rodar(["--program", PY, "--timeout-ms", "5000", "--", "-c", ENV_VAZIO_CODE, env_vazio_out], timeout=15)
    obtido_vazio = open(env_vazio_out, "rb").read() if os.path.exists(env_vazio_out) else b"?"
    c.check("env.vazio", r.get("ok") is True and r.get("exit_code") == 0 and obtido_vazio == b"[]", f"{r} obtido={obtido_vazio!r}")

    cwd_dir = os.path.join(base, "cwd com espaço ç")
    os.makedirs(cwd_dir, exist_ok=True)
    r = rodar(["--program", PY, "--timeout-ms", "5000", "--cwd", cwd_dir] + ENV_ARGS + ["--", "-c", CWD_CODE], timeout=15)
    cwd_real = os.path.realpath(cwd_dir)
    c.check("cwd.ok", r.get("ok") is True and r.get("exit_code") == 0 and r.get("stdout_len") == len(cwd_real.encode("utf-8")), str(r) + f" cwd={cwd_real}")

    if IS_WIN:
        # heranca: handle extra herdavel no runner nao pode chegar ao filho
        caminho_h = os.path.join(base, "heranca.txt")
        fd = os.open(caminho_h, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_BINARY, 0o600)
        try:
            import msvcrt
            os_h = msvcrt.get_osfhandle(fd)
            os.set_handle_inheritable(os_h, True)
            # Controle: um filho direto com close_fds=False ENXERGA o handle (prova que a sonda funciona).
            ctrl = subprocess.run(
                [PY, "-c", HERANCA_CODE],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                env=dict(os.environ, PROVA_HANDLE=str(os_h)), close_fds=False,
            )
            r = rodar(
                ["--program", PY, "--timeout-ms", "5000", "--env", "SystemRoot=" + SYSROOT,
                 "--env", f"PROVA_HANDLE={os_h}", "--", "-c", HERANCA_CODE],
                timeout=15, close_fds=False,
            )
        finally:
            os.close(fd)
        conteudo_h = open(caminho_h, "rb").read() if os.path.exists(caminho_h) else b"?"
        c.check(
            "heranca.sem_vazamento",
            ctrl.stdout.strip() == "1" and r.get("ok") is True and r.get("exit_code") == 0
            and (r.get("stdout_head") or "").strip() == "0" and conteudo_h == b"",
            f"controle={ctrl.stdout!r}/{ctrl.stderr[:120]!r} r={r} conteudo={conteudo_h!r}",
        )
    else:
        c.skip("heranca.sem_vazamento", "so Windows: lista de handles herdaveis do CreateProcessW")

    r = rodar(["--program", PY, "--timeout-ms", "10000", "--max-output", "200000"] + ENV_ARGS + ["--", "-c", DOIS_LIMITES], timeout=20)
    c.check(
        "limite.por_stream",
        r.get("ok") is True and r.get("exit_code") == 0 and r.get("stdout_len") == 200000 and r.get("stderr_len") == 200000
        and r.get("truncated") is True and r.get("stdout_head") == "a" * 64,
        str(r),
    )

    # ------------------------------------------------------------------
    # 15. nenhum processo das provas sobrou (PID + hora de criacao)
    # ------------------------------------------------------------------
    time.sleep(0.2)
    vivas = [(pid, rot) for pid, token, rot in REGISTRO if vivo_mesmo(pid, token)]
    c.check("sem_processos", len(vivas) == 0 and len(REGISTRO) > 0, f"vivas={vivas[:8]} registrados={len(REGISTRO)}")
    c.info(
        f"sistema={SISTEMA} limite=200000B saida_testada=50MB netos_timeout_ms={dt_netos*1000:.0f} big_ms={dt_big*1000:.0f} "
        f"ignora_ms={dt_ign*1000:.0f} fecha_stdout_ms={dt_co*1000:.0f} nao_le_ms={dt_nr*1000:.0f} "
        f"cat_ms={dt_cat*1000:.0f} cancela_ms={dt_cancela*1000:.0f} imed100_ms={dt_imed*1000:.0f} "
        f"handles500_ms={dt_handles*1000:.0f} registrados={len(REGISTRO)}"
    )
    rc = c.fim()
    print("RESULTADO GERAL: " + ("TODOS OS CHECKS PASSARAM" if rc == 0 else "HA FALHAS"), flush=True)
    return rc


if __name__ == "__main__":
    codigo = 1
    try:
        codigo = main()
    finally:
        # Limpeza: so processos que ESTA prova criou e cujo PID + hora de criacao batem.
        restantes = [(pid, token, rot) for pid, token, rot in REGISTRO if vivo_mesmo(pid, token)]
        for pid, token, rot in restantes:
            if matar_verificado(pid, token):
                print(f"LIMPEZA runner: encerrado pid={pid} ({rot})", flush=True)
        sys.exit(codigo)
