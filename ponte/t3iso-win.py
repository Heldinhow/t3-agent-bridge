#!/usr/bin/env python3
"""T3 isolado: t3iso-win.py <pasta-base-absoluta> <argumentos da CLI t3>.

Equivalente do t3iso.sh do Mac com o mesmo contrato nos tres sistemas:
- Windows (testado): HOME, USERPROFILE, APPDATA, LOCALAPPDATA, TEMP, TMP e T3CODE_HOME
  dentro da pasta base; ambiente montado do zero so com o minimo do Windows; recusa base
  igual ou dentro do ~/.t3 do usuario real; o servidor sobe em loopback, porta livre de
  49200 a 49399, dentro de um Job Object com KILL_ON_JOB_CLOSE: quando este processo
  termina (ou e encerrado pelo PID criado pelo teste), a arvore inteira e encerrada.
- macOS/Linux (POSIX; Linux nao testado aqui): mesmo layout base/{home,base,proj,tmp},
  ambiente limpo (HOME, TMPDIR, T3CODE_HOME, PATH=/usr/bin:/bin, LANG=C, XDG_*), recusa
  ~/.t3 do usuario real, loopback e porta 49200-49399. O filho fica no MESMO grupo de
  processos deste Python (que o teste inicia como lider de sessao); o teste encerra a
  arvore com killpg, como no t3iso.sh. SIGTERM/SIGINT recebidos so por este processo sao
  repassados ao filho.
  Aplicativo: macOS usa /Applications/T3 Code (Nightly).app/Contents (ou T3CODE_APP_DIR);
  Linux exige T3CODE_APP_DIR (pasta com o executavel e resources/server.asar ou
  resources/app.asar) ou T3CODE_NODE (binario node) + T3CODE_SERVER_ENTRY; o executavel
  e achado entre t3code, t3-code, t3, T3 Code (Nightly), T3 Code, ou T3CODE_LAUNCHER.
"""
import json
import os
import re
import select
import signal
import socket
import subprocess
import sys

PORTA_MIN = 49200
PORTA_MAX = 49399
WIN = os.name == "nt"


def _perfil_do_token():
    """Perfil do usuario dono do processo, pelo token (nao pelas variaveis de ambiente)."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    env = ctypes.WinDLL("userenv", use_last_error=True)
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    env.GetUserProfileDirectoryW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    tok = wintypes.HANDLE()
    if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(tok)):
        raise OSError("token do processo inacessivel")
    try:
        n = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(n.value)
        if not env.GetUserProfileDirectoryW(tok, buf, ctypes.byref(n)):
            raise OSError("pasta do usuario real desconhecida")
        return buf.value
    finally:
        k32.CloseHandle(tok)


# A prova chama este lancador com HOME/USERPROFILE/LOCALAPPDATA ja isolados; a pasta real
# precisa vir do sistema, senao a recusa do ~/.t3 real olharia para a pasta errada.
if WIN:
    HOME_REAL = _perfil_do_token()
else:
    import pwd
    HOME_REAL = pwd.getpwuid(os.getuid()).pw_dir
EXE = ""
SERVER = ""
EH_NODE_DIRETO = False


def resolver_app():
    """Descobre executavel e entrypoint do servidor T3 conforme o sistema."""
    global EXE, SERVER, EH_NODE_DIRETO
    if WIN:
        app = os.environ.get("T3CODE_APP_DIR") or os.path.join(HOME_REAL, "AppData", "Local", "Programs", "t3code")
        EXE = os.path.join(app, "T3 Code (Nightly).exe")
        SERVER = os.path.join(app, "resources", "server.asar", "apps", "server", "dist", "bin.mjs")
        return
    if sys.platform == "darwin":
        app = os.environ.get("T3CODE_APP_DIR", "/Applications/T3 Code (Nightly).app/Contents")
        macos = os.path.join(app, "MacOS")
        if os.path.isdir(macos):
            candidatos = sorted(os.listdir(macos))
            EXE = os.path.join(macos, "T3 Code (Nightly)" if "T3 Code (Nightly)" in candidatos else (candidatos[0] if candidatos else "T3 Code (Nightly)"))
        else:
            EXE = os.path.join(macos, "T3 Code (Nightly)")
        SERVER = os.path.join(app, "Resources", "app.asar", "apps", "server", "dist", "bin.mjs")
        return
    # Linux: contrato explicito por ambiente (nao ha caminho padrao confiavel).
    node = os.environ.get("T3CODE_NODE", "").strip()
    entry = os.environ.get("T3CODE_SERVER_ENTRY", "").strip()
    app = os.environ.get("T3CODE_APP_DIR", "").strip()
    if node:
        EH_NODE_DIRETO = True
        EXE = node
        if entry:
            SERVER = entry
        elif app:
            for rel in (("resources", "server.asar", "apps", "server", "dist", "bin.mjs"),
                        ("resources", "app.asar", "apps", "server", "dist", "bin.mjs")):
                cand = os.path.join(app, *rel)
                if os.path.exists(cand):
                    SERVER = cand
                    break
        return
    if not app:
        return
    lanc = os.environ.get("T3CODE_LAUNCHER", "").strip()
    if lanc:
        EXE = lanc
    else:
        for nome in ("t3code", "t3-code", "t3", "T3 Code (Nightly)", "T3 Code"):
            cand = os.path.join(app, nome)
            if os.path.isfile(cand):
                EXE = cand
                break
    for rel in (("resources", "server.asar", "apps", "server", "dist", "bin.mjs"),
                ("resources", "app.asar", "apps", "server", "dist", "bin.mjs")):
        cand = os.path.join(app, *rel)
        if os.path.exists(cand):
            SERVER = cand
            break


def normalizar_base(bruta):
    p = bruta.strip()
    if WIN:
        m = re.match(r"^/([A-Za-z])/(.*)$", p)
        if m:
            p = m.group(1).upper() + ":/" + m.group(2)
        if not (len(p) >= 3 and p[1] == ":" and p[2] in "/\\" and p[0].isalpha()):
            raise ValueError("pasta base deve ser absoluta do Windows (ex.: C:/... )")
    else:
        if not p.startswith("/"):
            raise ValueError("pasta base deve ser absoluta (ex.: /tmp/...)")
    absoluto = os.path.abspath(p)
    real = os.path.realpath(absoluto)
    return absoluto, real


def conferir_proibida(real_abs, real_base):
    if not os.path.isabs(HOME_REAL) or HOME_REAL == "/":
        raise ValueError("recusado: pasta do usuario real desconhecida")
    proibidas = [os.path.join(HOME_REAL, ".t3")]
    for proib in proibidas:
        proib_real = os.path.normcase(os.path.realpath(proib))
        for x in (os.path.normcase(real_abs), os.path.normcase(real_base)):
            if x == proib_real or x.startswith(proib_real + os.sep):
                raise ValueError("recusado: base igual ou dentro de %s" % proib)


# O servidor T3 completa o PATH com o do usuario real (no Windows, lido do registro), entao
# limpar o PATH nao impede que ele ache codex, claude etc. e use logins reais. Por isso todo
# provedor real e desligado nas configuracoes da base e as pastas de login apontam para ela.
PROVEDORES_REAIS = ("antigravity", "claudeAgent", "codex", "cursor", "fx", "githubCopilot",
                    "grok", "kiro", "muse", "opencode", "pi")


def desligar_provedores_reais(base):
    pasta = os.path.join(base, "base", "userdata")
    os.makedirs(pasta, exist_ok=True)
    arq = os.path.join(pasta, "settings.json")
    cfg = {}
    if os.path.exists(arq):
        with open(arq, encoding="utf-8") as f:
            cfg = json.load(f)
    inst = cfg.setdefault("providerInstances", {})
    for nome, dados in inst.items():
        if dados.get("driver") != "acpRegistry":
            dados["enabled"] = False
    for nome in PROVEDORES_REAIS:
        inst[nome] = {"driver": nome, "enabled": False}
    novo = arq + ".novo"
    with open(novo, "w", encoding="utf-8") as f:
        json.dump(cfg, f)
    os.replace(novo, arq)


def montar_env(base):
    home = os.path.join(base, "home")
    tmp = os.path.join(base, "tmp")
    for d in (home, tmp, os.path.join(base, "base"), os.path.join(base, "proj")):
        os.makedirs(d, exist_ok=True)
    if not WIN:
        for d in (os.path.join(home, ".config"), os.path.join(home, ".local", "share"), os.path.join(tmp, "cache")):
            os.makedirs(d, exist_ok=True)
    if WIN:
        appdata = os.path.join(home, "AppData", "Roaming")
        local = os.path.join(home, "AppData", "Local")
        for d in (appdata, local):
            os.makedirs(d, exist_ok=True)
        drive, resto = os.path.splitdrive(home)
        env = {
            "SystemRoot": r"C:\Windows",
            "windir": r"C:\Windows",
            "SystemDrive": "C:",
            "OS": "Windows_NT",
            "ComSpec": r"C:\Windows\System32\cmd.exe",
            "PATHEXT": ".COM;.EXE;.BAT;.CMD",
            "PATH": r"C:\Windows\System32;C:\Windows",
            "HOME": home,
            "USERPROFILE": home,
            "HOMEDRIVE": drive,
            "HOMEPATH": resto or "\\",
            "APPDATA": appdata,
            "LOCALAPPDATA": local,
            "TEMP": tmp,
            "TMP": tmp,
            "T3CODE_HOME": os.path.join(base, "base"),
            "CODEX_HOME": os.path.join(home, ".codex"),
            "CLAUDE_CONFIG_DIR": os.path.join(home, ".claude"),
            "T3CODE_NO_BROWSER": "1",
            "T3CODE_TELEMETRY_ENABLED": "off",
            "T3CODE_OTEL_SDK_DISABLED": "true",
            "DO_NOT_TRACK": "1",
            "ELECTRON_RUN_AS_NODE": "1",
            "USERNAME": "prova",
            "USERDOMAIN": "PROVA",
            "COMPUTERNAME": "PROVA",
            "XDG_CACHE_HOME": os.path.join(tmp, "cache"),
        }
        return env
    env = {
        "HOME": home,
        "USER": "prova",
        "LOGNAME": "prova",
        "PATH": "/usr/bin:/bin",
        "TMPDIR": tmp,
        "TMP": tmp,
        "TEMP": tmp,
        "LANG": "C",
        "LC_ALL": "C",
        "T3CODE_HOME": os.path.join(base, "base"),
        "CODEX_HOME": os.path.join(home, ".codex"),
        "CLAUDE_CONFIG_DIR": os.path.join(home, ".claude"),
        "T3CODE_NO_BROWSER": "1",
        "T3CODE_TELEMETRY_ENABLED": "off",
        "T3CODE_OTEL_SDK_DISABLED": "true",
        "DO_NOT_TRACK": "1",
        "XDG_CACHE_HOME": os.path.join(tmp, "cache"),
        "XDG_CONFIG_HOME": os.path.join(home, ".config"),
        "XDG_DATA_HOME": os.path.join(home, ".local", "share"),
    }
    if not EH_NODE_DIRETO:
        env["ELECTRON_RUN_AS_NODE"] = "1"
    return env


# ---------------------------------------------------------------- Job Object (Windows)
if WIN:
    import ctypes
    import ctypes.wintypes as wt

    KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    JobObjectExtendedLimitInformation = 9
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    PROCESS_SET_QUOTA = 0x0100
    PROCESS_TERMINATE = 0x0001

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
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

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    def criar_job():
        h = KERNEL32.CreateJobObjectW(None, None)
        if not h:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW")
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = KERNEL32.SetInformationJobObject(wt.HANDLE(h), JobObjectExtendedLimitInformation,
                                              ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            err = ctypes.get_last_error()
            KERNEL32.CloseHandle(wt.HANDLE(h))
            raise OSError(err, "SetInformationJobObject")
        return h

    def atribuir_ao_job(hjob, pid):
        h = KERNEL32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, wt.DWORD(pid))
        if not h:
            raise OSError(ctypes.get_last_error(), "OpenProcess")
        try:
            if not KERNEL32.AssignProcessToJobObject(wt.HANDLE(hjob), wt.HANDLE(h)):
                raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject")
        finally:
            KERNEL32.CloseHandle(wt.HANDLE(h))

    def fechar_job(hjob):
        if hjob:
            KERNEL32.CloseHandle(wt.HANDLE(hjob))


# ---------------------------------------------------------------- rede
def porta_livre(port):
    # Listener vivo aceita a conexao; TIME_WAIT nao completa nem recusa (timeout curto) e
    # conta como livre, como o lsof -sTCP:LISTEN.
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setblocking(False)
        rc = s.connect_ex(("127.0.0.1", port))
        if rc == 0:
            return False
        if rc not in (10035, 115):  # WSAEWOULDBLOCK / EINPROGRESS
            return True
        _, w, _ = select.select([], [s], [], 0.25)
        if not w:
            return True
        return s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) != 0
    except OSError:
        return True
    finally:
        s.close()


def escolher_porta_livre():
    for port in range(PORTA_MIN, PORTA_MAX + 1):
        if porta_livre(port):
            return port
    raise ValueError("nenhuma porta livre entre %d e %d" % (PORTA_MIN, PORTA_MAX))


def eh_loopback(host):
    return host in ("127.0.0.1", "localhost", "::1", "[::1]")


def preparar_serve(args):
    """Valida host/porta do serve e devolve os argumentos ajustados."""
    novo = []
    i = 0
    host = None
    porta = None
    while i < len(args):
        a = args[i]
        if a == "--host" and i + 1 < len(args):
            host = args[i + 1]
            novo += [a, "127.0.0.1" if eh_loopback(host) else host]
            i += 2
            continue
        if a.startswith("--host="):
            host = a.split("=", 1)[1]
            if not eh_loopback(host):
                raise ValueError("host deve ser loopback (127.0.0.1, localhost ou ::1)")
            novo += ["--host", "127.0.0.1"]
            i += 1
            continue
        if a == "--port" and i + 1 < len(args):
            try:
                porta = int(args[i + 1])
            except ValueError:
                raise ValueError("porta invalida")
            novo += [a, str(porta)]
            i += 2
            continue
        if a.startswith("--port="):
            try:
                porta = int(a.split("=", 1)[1])
            except ValueError:
                raise ValueError("porta invalida")
            novo += ["--port", str(porta)]
            i += 1
            continue
        novo.append(a)
        i += 1
    if host is not None and not eh_loopback(host):
        raise ValueError("host deve ser loopback (127.0.0.1, localhost ou ::1)")
    if "--host" not in novo and not any(x.startswith("--host=") for x in novo):
        novo += ["--host", "127.0.0.1"]
    if porta is None:
        porta = escolher_porta_livre()
        novo += ["--port", str(porta)]
    if porta < PORTA_MIN or porta > PORTA_MAX:
        raise ValueError("porta fora da faixa isolada %d-%d" % (PORTA_MIN, PORTA_MAX))
    if not porta_livre(porta):
        raise ValueError("porta %d ocupada" % porta)
    if "--no-browser" not in novo:
        novo.append("--no-browser")
    return novo


def rodar(argv, env):
    if not EXE or not os.path.isfile(EXE):
        sys.stderr.write("aplicativo T3 instalado nao encontrado: %s\n" % (EXE or "caminho nao resolvido"))
        return 3
    if not SERVER or (WIN and not os.path.isfile(EXE)):
        sys.stderr.write("entrypoint do servidor T3 nao encontrado: %s\n" % (SERVER or "nao resolvido"))
        return 3
    if WIN:
        hjob = criar_job()
        try:
            p = subprocess.Popen([EXE, SERVER] + argv, env=env, stdin=subprocess.DEVNULL)
            try:
                atribuir_ao_job(hjob, p.pid)
            except OSError as e:
                p.kill()
                p.wait()
                sys.stderr.write("falha ao prender a arvore no Job Object: %s\n" % e)
                return 4
            return p.wait()
        finally:
            fechar_job(hjob)
    # POSIX (macOS/Linux): mesmo grupo de processos deste Python; killpg do teste alcanca a arvore.
    if not os.path.isfile(SERVER) and not SERVER:
        sys.stderr.write("entrypoint do servidor T3 nao encontrado: %s\n" % SERVER)
        return 3
    p = subprocess.Popen([EXE, SERVER] + argv, env=env, stdin=subprocess.DEVNULL)

    def repassar(signum, _frame):
        try:
            p.terminate()
        except OSError:
            pass

    try:
        signal.signal(signal.SIGTERM, repassar)
        signal.signal(signal.SIGINT, repassar)
    except (ValueError, OSError):
        pass
    while True:
        try:
            rc = p.wait()
            break
        except KeyboardInterrupt:
            repassar(signal.SIGINT, None)
    return rc


def main(argv):
    if len(argv) < 2:
        sys.stderr.write("uso: t3iso-win.py <pasta-base> <argumentos da CLI t3>\n")
        return 2
    try:
        base_abs, base_real = normalizar_base(argv[0])
        conferir_proibida(base_abs, base_real)
    except ValueError as e:
        sys.stderr.write(str(e) + "\n")
        return 2
    resolver_app()
    env = montar_env(base_abs)
    args = list(argv[1:])
    if args and args[0] in ("serve", "start"):
        try:
            args = [args[0]] + preparar_serve(args[1:])
        except ValueError as e:
            sys.stderr.write("recusado: %s\n" % e)
            return 2
        try:
            desligar_provedores_reais(base_abs)
        except (OSError, ValueError, AttributeError) as e:
            sys.stderr.write("recusado: nao consegui desligar os provedores reais: %s\n" % e)
            return 2
    return rodar(args, env)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
