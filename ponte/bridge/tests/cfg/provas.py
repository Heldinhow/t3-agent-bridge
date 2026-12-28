#!/usr/bin/env python3
# Provas do modulo cfg (secure_fs + config) para macOS, Linux e Windows.
# Cada parte roda em processo proprio: provas.py <1..7> <tmp>
import copy
import json
import os
import random
import re
import select
import shutil
import stat
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
BIN = os.path.join(ROOT, "cfgprovar.exe" if IS_WIN else "cfgprovar")
SEGREDO = "SEGREDO-PLANTADO-9f3a7c"


def run(args, timeout=30, text=True):
    return subprocess.run([BIN] + args, capture_output=True, text=text, timeout=timeout)


def sh(args, timeout=30):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def need(cond, msg):
    if not cond:
        raise AssertionError(msg)



def readline_timeout(stream, timeout):
    """Le uma linha sem select (pipes do Windows nao sao suportados por select)."""
    box = {"line": ""}
    def rd():
        try:
            box["line"] = stream.readline()
        except Exception:
            box["line"] = ""
    t = threading.Thread(target=rd, daemon=True)
    t.start()
    t.join(timeout)
    return box["line"].strip()


def parse_refusal(out):
    m = re.search(r"REFUSED code=(\S+) msg=(.*)", out)
    return (m.group(1), m.group(2)) if m else (None, out.strip())


# ---------------------------------------------------------------- sistema de arquivos

def write_file(path, data, mode=0o600):
    if isinstance(data, str):
        data = data.encode()
    if IS_WIN:
        with open(path, "wb") as f:
            f.write(data)
        return
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    os.chmod(path, mode)


def prep_dir(path):
    """Cria pasta 0700 (POSIX) ou pasta com DACL protegida (Windows)."""
    if IS_WIN:
        r = run(["prepare-dir", path])
        need(r.returncode == 0 and r.stdout.startswith("OK:"), f"prepare-dir {path}: rc={r.returncode} {r.stdout!r} {r.stderr!r}")
    else:
        os.makedirs(path, exist_ok=True)
        os.chmod(path, 0o700)


def make_junction(link, target):
    """Junction NTFS (nao exige privilegio de symlink)."""
    need(IS_WIN, "junction so no Windows")
    linkw = link.replace("/", "\\")
    targetw = target.replace("/", "\\")
    r = subprocess.run(["cmd", "/c", "mklink", "/J", linkw, targetw], capture_output=True, text=True)
    need(r.returncode == 0, f"mklink /J {link}: {r.stdout} {r.stderr}")


def pid_alive(pid):
    if IS_WIN:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong(0)
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def kill_pid(pid):
    if IS_WIN:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(1, False, int(pid))  # PROCESS_TERMINATE
        if h:
            k32.TerminateProcess(h, 1)
            k32.CloseHandle(h)
        return
    try:
        os.kill(pid, 9)
    except OSError:
        pass


# ---------------------------------------------------------------- ACL por sistema

WIN_SUBJECTS = [("S-1-1-0", "Everyone"), ("S-1-5-32-545", "Users"), ("S-1-5-11", "Authenticated Users")]


def icacls(*args):
    r = subprocess.run(["icacls"] + list(args), capture_output=True, text=True)
    return r


def win_grant(path, sid, perm="R", inherit=False):
    spec = ("(OI)(CI)(" + perm + ")") if inherit else ("(" + perm + ")")
    r = icacls(path, "/grant", "*" + sid + ":" + spec)
    need(r.returncode == 0, f"icacls /grant {sid} em {path}: {r.stdout} {r.stderr}")


def win_deny(path, sid, perm="W"):
    r = icacls(path, "/deny", "*" + sid + ":(" + perm + ")")
    need(r.returncode == 0, f"icacls /deny {sid} em {path}: {r.stdout} {r.stderr}")


def win_remove(path, sid):
    icacls(path, "/remove:g", "*" + sid)
    icacls(path, "/remove:d", "*" + sid)


def win_ace_count(path):
    r = icacls(path)
    n = 0
    for line in r.stdout.splitlines():
        s = line.strip()
        if s.startswith("Processados") or "processados" in s.lower() or s.startswith("Successfully"):
            continue
        if re.search(r"\([A-Z]+\)", s) or "(OI)" in s or "(CI)" in s:
            n += 1
    return n


def win_has_traces(path):
    r = icacls(path)
    low = r.stdout.lower()
    return ("todos" in low) or ("everyone" in low) or ("usu" in low and "rios" in low) or ("authenticated" in low) or ("autenticad" in low)


def win_cleanup(path, sids):
    for sid in sids:
        win_remove(path, sid)


def mac_chmod(args):
    r = subprocess.run(["/bin/chmod"] + args, capture_output=True, text=True)
    need(r.returncode == 0, f"chmod {' '.join(args)} falhou: {r.stderr}")


def mac_add_acl(path, spec):
    mac_chmod(["+a", spec, path])


def mac_clear_acl(path):
    if os.path.lexists(path):
        mac_chmod(["-N", path])


def mac_acl_text(path):
    r = subprocess.run(["/bin/ls", "-lde", path], capture_output=True, text=True)
    need(r.returncode == 0, f"ls -lde {path}: {r.stderr}")
    return r.stdout


def mac_has_acl(text):
    return " allow " in text or " deny " in text


def linux_setfacl(args):
    r = subprocess.run(["setfacl"] + args, capture_output=True, text=True)
    return r


def linux_acl_open_user(path, user="nobody"):
    r = linux_setfacl(["-m", "u:" + user + ":r--", path])
    need(r.returncode == 0, f"setfacl u:{user}:r-- {path}: {r.stderr}")


def linux_acl_clear(path):
    linux_setfacl(["-b", path])
    linux_setfacl(["-k", path])


def linux_acl_text(path):
    r = subprocess.run(["getfacl", "-p", path], capture_output=True, text=True)
    return r.stdout


def linux_has_extended_acl(text):
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#") or s.startswith("user::") or s.startswith("group::") or s.startswith("other::") or s.startswith("mask::"):
            continue
        if s.startswith("user:") or s.startswith("group:"):
            return True
    return False


def linux_acl_available():
    return shutil.which("setfacl") is not None and shutil.which("getfacl") is not None


def acl_allow_read_third(path, inherit=False):
    """Concede leitura a terceiro (Everyone/outros) segundo o SO."""
    if IS_WIN:
        win_grant(path, "S-1-1-0", "R", inherit)
    elif IS_MAC:
        mac_add_acl(path, "everyone allow read" + (",file_inherit,directory_inherit" if inherit else ""))
    else:
        need(linux_acl_available(), "setfacl ausente")
        if inherit:
            r = linux_setfacl(["-d", "-m", "u:nobody:r--", path])
            need(r.returncode == 0, f"setfacl -d: {r.stderr}")
        else:
            linux_acl_open_user(path)


def acl_clear_third(path):
    if IS_WIN:
        win_remove(path, "S-1-1-0")
    elif IS_MAC:
        mac_clear_acl(path)
    else:
        if linux_acl_available():
            linux_acl_clear(path)


# ---------------------------------------------------------------- parte 1
def part1(tmp):
    base = os.path.join(tmp, "p1")
    prep_dir(base)
    root = os.path.join(base, "root")
    prep_dir(root)
    good = os.path.join(root, "good.txt")
    write_file(good, "ok")
    la = os.path.join(root, "link_a.txt")
    lb = os.path.join(root, "link_b.txt")
    write_file(la, "hard")
    os.link(la, lb)
    pasta_no_lugar = os.path.join(root, "pasta_no_lugar")
    prep_dir(pasta_no_lugar)
    sub_ok = os.path.join(root, "subok")
    prep_dir(sub_ok)
    write_file(os.path.join(sub_ok, "nested.txt"), "aninhado")
    outside = os.path.join(base, "outside")
    prep_dir(outside)
    write_file(os.path.join(outside, "segredo.txt"), "fora")
    write_file(os.path.join(root, "grande.txt"), "0123456789")
    write_file(os.path.join(root, "binario.txt"), b"\xff\xfe\x00abc")
    root_arquivo = os.path.join(base, "root_arquivo")
    write_file(root_arquivo, "nao e pasta")
    write_file(os.path.join(root, "regdir"), "arquivo no lugar de pasta")
    sub_fria = os.path.join(root, "sub_fria")
    write_file(os.path.join(root, "existe.txt"), "arquivo que ocupa o nome da subpasta")

    recusas = 0

    def check_file(path, esperado, rotulo):
        nonlocal recusas
        r = run(["check-file", path])
        need(r.returncode != 101, f"{rotulo}: trap 101: {r.stdout} {r.stderr}")
        need(r.returncode == 0, f"{rotulo}: exit {r.returncode}")
        if esperado == "OK":
            need(r.stdout.startswith("OK"), f"{rotulo}: esperado OK, veio {r.stdout!r}")
        else:
            code, msg = parse_refusal(r.stdout)
            need(code == esperado, f"{rotulo}: esperado {esperado}, veio {code} ({r.stdout.strip()})")
            recusas += 1
        return r.stdout.strip()

    def read(rootp, rel, mx, esperado, rotulo):
        nonlocal recusas
        r = run(["read", rootp, rel, str(mx)])
        need(r.returncode != 101, f"{rotulo}: trap 101: {r.stdout} {r.stderr}")
        need(r.returncode == 0, f"{rotulo}: exit {r.returncode}")
        if esperado == "OK":
            need(r.stdout.startswith("OK:"), f"{rotulo}: esperado OK, veio {r.stdout!r}")
        else:
            code, msg = parse_refusal(r.stdout)
            need(code == esperado, f"{rotulo}: esperado {esperado}, veio {code} ({r.stdout.strip()})")
            recusas += 1
        return r.stdout.strip()

    if IS_WIN:
        check_file(good, "OK", "arquivo bom")
        check_file(la, "hardlink", "hardlink")
        # dono diferente do usuario: hosts do Windows tem dono SYSTEM (nlink 1)
        sysbin = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "win.ini")
        hosts_out = check_file(sysbin, "unsafe_owner", "win.ini dono SYSTEM")
        need("unsafe_owner" in hosts_out, "hosts deveria acusar dono")
        # dispositivo e fluxo alternativo
        for nm, rot in (("CON", "CON"), ("NUL", "NUL"), ("CON.txt", "CON.txt"), ("aux", "aux"), ("COM1", "COM1"), ("NUL.json", "NUL.json"), ("CONIN$", "CONIN$"), ("conout$", "conout$")):
            read(root, nm, 100, "invalid_path", "dispositivo " + rot)
        read(root, "good.txt:fluxo", 100, "invalid_path", "fluxo alternativo")
        read(root, "good.txt::$DATA", 100, "invalid_path", "fluxo alternativo $DATA")
        read("\\\\server\\share", "x", 100, "invalid_path", "UNC")
        read("//server/share", "x", 100, "invalid_path", "UNC barras")
        read("\\\\?\\" + root, "good.txt", 100, "invalid_path", "prefixo verbatim")
        read("root", "good.txt", 100, "invalid_path", "caminho relativo")
        read(root, "..\\fora.txt", 100, "invalid_path", ".. no relativo")
        read(root, "subok/../good.txt", 100, "invalid_path", ".. no meio")
        read(root, "subok\\", 100, "invalid_path", "barra final")
        read(root, "subok//x", 100, "invalid_path", "componente vazio")
        read(root, "good.txt.", 100, "invalid_path", "ponto final no nome")
        check_file(os.path.join(root, "pasta_no_lugar"), "not_regular", "pasta no lugar de arquivo")
        read(root, "pasta_no_lugar", 100, "not_regular", "read pasta")
        read(root, "link_a.txt", 100, "hardlink", "read hardlink")
        read(root, "link_b.txt", 100, "hardlink", "read hardlink")
        read(root, "nao_existe.txt", 100, "missing", "read ausente")
        read(root, "grande.txt", 4, "too_large", "read grande demais")
        read(root, "binario.txt", 100, "invalid_utf8", "read utf8 invalido")
        read(root, "regdir/file", 100, "not_dir", "read arquivo no lugar de pasta-pai")
        read(root_arquivo, "x", 100, "not_dir", "read raiz que e arquivo")
        # junction como componente do caminho relativo
        junc = os.path.join(root, "linkdir")
        make_junction(junc, outside)
        read(root, "linkdir/segredo.txt", 100, "symlink", "read pasta-pai junction")
        rj = run(["write", root, "linkdir/novo.txt", "x"])
        need(rj.returncode == 0 and "symlink" in rj.stdout, f"write via junction: {rj.stdout}")
        recusas += 1
        rj2 = run(["prepare-dir", junc])
        need(rj2.returncode == 0 and "symlink" in rj2.stdout, f"prepare-dir junction: {rj2.stdout}")
        recusas += 1
        os.rmdir(junc) if os.path.isdir(junc) and not os.path.islink(junc) else None
        subprocess.run(["cmd", "/c", "rmdir", junc.replace("/", "\\")], capture_output=True)
        root_junc = os.path.join(base, "root_junc")
        make_junction(root_junc, root)
        read(root_junc, "good.txt", 100, "symlink", "read raiz junction")
        rsj = run(["start", root_junc])
        need(rsj.returncode == 0 and "symlink" in rsj.stdout, f"start raiz junction: {rsj.stdout}")
        recusas += 1
        subprocess.run(["cmd", "/c", "rmdir", root_junc.replace("/", "\\")], capture_output=True)
    else:
        sym = os.path.join(root, "sym.txt")
        os.symlink(good, sym)
        for nome, modo in (("m0644", 0o644), ("m0640", 0o640), ("m0604", 0o604)):
            write_file(os.path.join(root, nome), "x", modo)
        fifo = os.path.join(root, "tubo")
        os.mkfifo(fifo, 0o600)
        os.chmod(fifo, 0o600)
        root_link = os.path.join(base, "root_link")
        os.symlink(root, root_link)
        linkdir = os.path.join(root, "linkdir")
        os.symlink(outside, linkdir)
        check_file(good, "OK", "arquivo bom")
        check_file(sym, "symlink", "symlink")
        check_file(la, "hardlink", "hardlink")
        for nome in ("m0644", "m0640", "m0604"):
            check_file(os.path.join(root, nome), "unsafe_mode", nome)
        check_file(os.path.join(root, "m0640"), "unsafe_mode", "m0640")
        check_file(os.path.join(root, "m0604"), "unsafe_mode", "m0604")
        check_file(pasta_no_lugar, "not_regular", "pasta no lugar de arquivo")
        check_file(fifo, "not_regular", "FIFO")
        etc_dir = "/private/etc" if IS_MAC else "/etc"
        hosts_path = os.path.join(etc_dir, "hosts")
        hosts_out = check_file(hosts_path, "unsafe_owner", f"{hosts_path} dono root")
        need("unsafe_owner" in hosts_out, "hosts deveria acusar dono")
        read(root, "good.txt", 100, "OK", "read bom")
        read(root, "sym.txt", 100, "symlink", "read symlink")
        read(root, "link_a.txt", 100, "hardlink", "read hardlink")
        read(root, "m0644", 100, "unsafe_mode", "read modo")
        read(root, "pasta_no_lugar", 100, "not_regular", "read pasta")
        read(root, "tubo", 100, "not_regular", "read fifo")
        read(root, "linkdir/segredo.txt", 100, "symlink", "read pasta-pai symlink")
        read(root, "nao_existe.txt", 100, "missing", "read ausente")
        read(root, "grande.txt", 4, "too_large", "read grande demais")
        read(root, "binario.txt", 100, "invalid_utf8", "read utf8 invalido")
        read(root, "regdir/file", 100, "not_dir", "read arquivo no lugar de pasta-pai")
        read(root_arquivo, "x", 100, "not_dir", "read raiz que e arquivo")
        read(root_link, "good.txt", 100, "symlink", "read raiz symlink")
        read(etc_dir, "hosts", 100, "unsafe_owner", f"read pasta {etc_dir} dono root")
        rs_file = run(["start", root_arquivo])
        need(rs_file.returncode == 0 and "not_dir" in rs_file.stdout, f"start root arquivo: {rs_file.stdout}")
        recusas += 1
        read(root, "x/y", 100, "missing", "read subpasta inexistente")
    rn = run(["read", root, "subok/nested.txt", "100"])
    need(rn.returncode == 0 and rn.stdout.startswith("OK:aninhado"), f"read aninhado: {rn.stdout}")

    # raiz com permissao frouxa: recusa sem corrigir
    if IS_WIN:
        root_bad = os.path.join(base, "root_bad")
        prep_dir(root_bad)
        write_file(os.path.join(root_bad, "inside.txt"), "x")
        win_grant(root_bad, "S-1-1-0", "R")
        need(win_ace_count(root_bad) >= 4, "ACE Everyone nao apareceu na raiz")
        rs = run(["start", root_bad])
        need(rs.returncode == 0 and "unsafe_acl" in rs.stdout, f"start root ACL aberta: {rs.stdout}")
        need(win_ace_count(root_bad) >= 4, "start corrigiu a DACL da raiz em silencio")
        read(root_bad, "inside.txt", 100, "unsafe_acl", "read raiz com Everyone")
        wb = run(["write", root_bad, "novo.txt", "x"])
        need(wb.returncode == 0 and "unsafe_acl" in wb.stdout, f"write raiz com Everyone: {wb.stdout}")
        recusas += 2
        # subpasta com Everyone
        sub_bad = os.path.join(root, "subbad")
        prep_dir(sub_bad)
        write_file(os.path.join(sub_bad, "file.txt"), "y")
        win_grant(sub_bad, "S-1-1-0", "R")
        read(root, "subbad/file.txt", 100, "unsafe_acl", "read subpasta com Everyone")
        wb2 = run(["write", root, "subbad/novo.txt", "x"])
        need(wb2.returncode == 0 and "unsafe_acl" in wb2.stdout, f"write subpasta com Everyone: {wb2.stdout}")
        recusas += 2
        # No Windows o hosts do sistema tem dono Administrators (aceito pela regra) e DACL com Users:
        # e recusado, mas por unsafe_acl. O caso de dono diferente do usuario e provado com win.ini acima.
    else:
        root_bad = os.path.join(base, "root_bad")
        os.makedirs(root_bad, exist_ok=True)
        os.chmod(root_bad, 0o755)
        write_file(os.path.join(root_bad, "inside.txt"), "x", 0o600)
        sub_bad = os.path.join(root, "sub0755")
        os.makedirs(sub_bad, exist_ok=True)
        os.chmod(sub_bad, 0o700)
        write_file(os.path.join(sub_bad, "file.txt"), "x", 0o600)
        os.chmod(sub_bad, 0o755)
        read(root_bad, "inside.txt", 100, "unsafe_mode", "read raiz 0755")
        need((os.stat(root_bad).st_mode & 0o777) == 0o755, "root_bad foi corrigido em silencio")
        read(root, "sub0755/file.txt", 100, "unsafe_mode", "read pasta-pai 0755")
        need((os.stat(sub_bad).st_mode & 0o777) == 0o755, "sub0755 foi corrigido em silencio")
        rs = run(["start", root_bad])
        need(rs.returncode == 0 and "unsafe_mode" in rs.stdout, f"start root 0755: {rs.stdout}")
        need((os.stat(root_bad).st_mode & 0o777) == 0o755, "start corrigiu root 0755")
        recusas += 1

    # pasta nova nasce privada
    nova = os.path.join(base, "nova_root")
    rn2 = run(["start", nova])
    need(rn2.returncode == 0 and "START_OK" in rn2.stdout, f"start root nova: {rn2.stdout} {rn2.stderr}")
    if IS_WIN:
        need(run(["check-file", os.path.join(nova, ".lock")]).stdout.startswith("OK"), "lock novo nao ficou privado")
        # 3 ACEs (usuario, SYSTEM, Administrators) na raiz e no .lock
        cnt_root = win_ace_count(nova)
        cnt_lock = win_ace_count(os.path.join(nova, ".lock"))
        need(cnt_root == 3, f"raiz nova deveria ter 3 ACEs, tem {cnt_root}")
        need(cnt_lock == 3, f"lock novo deveria ter 3 ACEs, tem {cnt_lock}")
        need(not win_has_traces(nova) and not win_has_traces(os.path.join(nova, ".lock")), "DACL com SID extra")
    else:
        need((os.stat(nova).st_mode & 0o777) == 0o700, "root nova nao nasceu 0700")
        lockst = os.stat(os.path.join(nova, ".lock"))
        need((lockst.st_mode & 0o777) == 0o600, "lock nao nasceu 0600")

    # check_db_files
    dbdir = os.path.join(base, "db")
    prep_dir(dbdir)
    db = os.path.join(dbdir, "ponte.sqlite")
    for sufixo in ("", "-wal", "-shm", "-journal"):
        write_file(db + sufixo, "x")
    rdb = run(["check-db", db])
    need(rdb.returncode == 0 and rdb.stdout.startswith("OK"), f"db bom: {rdb.stdout}")
    if IS_WIN:
        win_grant(db + "-wal", "S-1-1-0", "R")
        rdb = run(["check-db", db])
        code, _ = parse_refusal(rdb.stdout)
        need(code == "unsafe_acl", f"db wal ACL: {rdb.stdout}")
        recusas += 1
        win_remove(db + "-wal", "S-1-1-0")
        # -shm pasta no lugar de arquivo comum
        os.unlink(db + "-shm")
        prep_dir(db + "-shm")
        rdb = run(["check-db", db])
        code, _ = parse_refusal(rdb.stdout)
        need(code == "not_regular", f"db shm pasta: {rdb.stdout}")
        recusas += 1
        os.rmdir(db + "-shm")
        write_file(db + "-shm", "x")
        # -journal hardlink
        os.unlink(db + "-journal")
        write_file(db + "-journal", "x")
        os.link(db + "-journal", db + "-journal.hard")
        rdb = run(["check-db", db])
        code, _ = parse_refusal(rdb.stdout)
        need(code == "hardlink", f"db journal hardlink: {rdb.stdout}")
        recusas += 1
        os.unlink(db + "-journal.hard")
        # -wal junction (reparse)
        os.unlink(db + "-wal")
        make_junction(db + "-wal", outside)
        rdb = run(["check-db", db])
        code, _ = parse_refusal(rdb.stdout)
        need(code == "symlink", f"db wal junction: {rdb.stdout}")
        recusas += 1
        subprocess.run(["cmd", "/c", "rmdir", (db + "-wal").replace("/", "\\")], capture_output=True)
        write_file(db + "-wal", "x")
        # db principal junction
        os.unlink(db)
        make_junction(db, outside)
        rdb = run(["check-db", db])
        code, _ = parse_refusal(rdb.stdout)
        need(code == "symlink", f"db junction: {rdb.stdout}")
        recusas += 1
        subprocess.run(["cmd", "/c", "rmdir", db.replace("/", "\\")], capture_output=True)
        write_file(db, "x")
    else:
        os.chmod(db + "-wal", 0o644)
        rdb = run(["check-db", db])
        code, _ = parse_refusal(rdb.stdout)
        need(code == "unsafe_mode", f"db wal modo: {rdb.stdout}")
        recusas += 1
        os.chmod(db + "-wal", 0o600)
        os.unlink(db + "-shm")
        os.symlink(os.path.join(dbdir, "alvo"), db + "-shm")
        rdb = run(["check-db", db])
        code, _ = parse_refusal(rdb.stdout)
        need(code == "symlink", f"db shm symlink: {rdb.stdout}")
        recusas += 1
        os.unlink(db + "-shm")
        write_file(db + "-shm", "x", 0o600)
        os.unlink(db + "-journal")
        os.mkfifo(db + "-journal", 0o600)
        os.chmod(db + "-journal", 0o600)
        rdb = run(["check-db", db])
        code, _ = parse_refusal(rdb.stdout)
        need(code == "not_regular", f"db journal fifo: {rdb.stdout}")
        recusas += 1
        os.unlink(db + "-journal")
        write_file(db + "-journal", "x", 0o600)
    # db hardlink (todos)
    dbl = db + ".hard"
    os.link(db, dbl)
    rdb = run(["check-db", db])
    code, _ = parse_refusal(rdb.stdout)
    need(code == "hardlink", f"db hardlink: {rdb.stdout}")
    recusas += 1
    os.unlink(dbl)
    # auxiliares ausentes sao aceitos
    for suf in ("-wal", "-shm", "-journal"):
        if os.path.isdir(db + suf):
            os.rmdir(db + suf)
        elif os.path.lexists(db + suf):
            os.unlink(db + suf)
    rdb = run(["check-db", db])
    need(rdb.stdout.startswith("OK"), f"db sem auxiliares: {rdb.stdout}")
    rdb = run(["check-db", os.path.join(dbdir, "nao.sqlite")])
    code, _ = parse_refusal(rdb.stdout)
    need(code == "missing", f"db ausente: {rdb.stdout}")
    recusas += 1

    # comparacao de metadados (lstat e fstat) com o Python em >= 20 caminhos
    mdir = os.path.join(base, "meta")
    prep_dir(mdir)
    paths = []
    for i in range(14):
        p = os.path.join(mdir, f"f{i:02d}.txt")
        write_file(p, "x" * (i + 1))
        paths.append(p)
    for i in range(3):
        d = os.path.join(mdir, f"d{i}")
        prep_dir(d)
        paths.append(d)
    paths.extend([good, la, lb, os.path.join(root, "existe.txt"), pasta_no_lugar, "/etc/hosts" if not IS_WIN else os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "win.ini")])
    need(len(paths) >= 20, "menos de 20 arquivos para metadados")
    rm = run(["meta"] + paths, timeout=20)
    need(rm.returncode != 101, f"meta trap: {rm.stderr}")
    need(rm.returncode == 0, f"meta exit {rm.returncode}: {rm.stderr}")
    linhas = {}
    for line in rm.stdout.splitlines():
        parts = line.split("\t")
        need(parts[0] == "META", f"meta falhou: {line}")
        need(len(parts) == 6, f"linha meta invalida: {line}")
        linhas[parts[1]] = (int(parts[2]), int(parts[3]), int(parts[4]), parts[5])
    need(len(linhas) == len(paths), f"meta contagem {len(linhas)} != {len(paths)}")
    comparados = 0
    for p in paths:
        st = os.lstat(p)
        fuid, fmode, fnlink, fkind = linhas[p]
        need(fnlink == st.st_nlink, f"nlink {fnlink} != {st.st_nlink} em {p}")
        if IS_WIN:
            esperado_kind = "dir" if stat.S_ISDIR(st.st_mode) else ("symlink" if stat.S_ISLNK(st.st_mode) else "file")
            need(fkind == esperado_kind, f"kind {fkind} != {esperado_kind} em {p}")
        else:
            need(fuid == st.st_uid, f"uid {fuid} != {st.st_uid} em {p}")
            need((fmode & 0o7777) == (st.st_mode & 0o7777), f"modo {fmode} != {oct(st.st_mode & 0o7777)} em {p}")
            if stat.S_ISFIFO(st.st_mode):
                need(fkind in ("fifo", "other"), f"kind fifo inesperado {fkind}")
            elif stat.S_ISLNK(st.st_mode):
                need(fkind == "symlink", f"kind symlink inesperado {fkind}")
        comparados += 1
    need(comparados >= 20, "comparacoes < 20")
    fd_paths = [os.path.join(mdir, f"f{i:02d}.txt") for i in range(14)] + [os.path.join(mdir, f"d{i}") for i in range(3)]
    if not IS_WIN:
        fd_paths += [os.path.join(root, "m0644"), os.path.join(root, "m0640"), os.path.join(root, "m0604"), good]
    else:
        fd_paths += [good, la, lb, os.path.join(root, "existe.txt"), os.path.join(root, "grande.txt"), os.path.join(root, "binario.txt")]
    need(len(fd_paths) >= 20, "menos de 20 para fstat")
    rf = run(["meta-fd"] + fd_paths, timeout=20)
    need(rf.returncode != 101 and rf.returncode == 0, f"meta-fd: rc={rf.returncode} {rf.stdout} {rf.stderr}")
    flinhas = {}
    for line in rf.stdout.splitlines():
        parts = line.split("\t")
        need(parts[0] == "META_FD" and len(parts) == 6, f"linha meta-fd invalida: {line}")
        flinhas[parts[1]] = (int(parts[2]), int(parts[3]), int(parts[4]), parts[5])
    need(len(flinhas) == len(fd_paths), f"meta-fd contagem {len(flinhas)} != {len(fd_paths)}")
    fcomparados = 0
    for p in fd_paths:
        st = os.stat(p)
        fuid, fmode, fnlink, fkind = flinhas[p]
        need(fnlink == st.st_nlink, f"nlink fstat {fnlink} != {st.st_nlink} em {p}")
        if not IS_WIN:
            need(fuid == st.st_uid, f"uid fstat != stat em {p}")
            need((fmode & 0o7777) == (st.st_mode & 0o7777), f"modo fstat != stat em {p}")
        fcomparados += 1
    need(fcomparados >= 20, "comparacoes fstat < 20")
    print(f"PARTE1 recusas={recusas} meta_lstat_conferidos={comparados} meta_fstat_conferidos={fcomparados} hardlink_recusado=sim pasta_no_lugar_recusada=sim dono_sistema=unsafe_owner")
    print("PARTE 1 OK")


# ---------------------------------------------------------------- parte 2
def part2(tmp):
    base = os.path.join(tmp, "p2")
    prep_dir(base)
    root = os.path.join(base, "root")
    prep_dir(root)
    safe = "CONTEUDO-SEGURO-123"
    forbidden = "ALVO-NAO-PODE-VAZAR-999"
    target = os.path.join(root, "segredo.txt")
    write_file(target, safe)
    fora = os.path.join(base, "fora")
    prep_dir(fora)
    alvo = os.path.join(fora, "alvo.txt")
    write_file(alvo, forbidden)

    stop = threading.Event()
    swaps = [0]
    link_tmp = os.path.join(root, ".swap-link")
    file_tmp = os.path.join(root, ".swap-file")

    def swapper():
        while not stop.is_set():
            try:
                if IS_WIN:
                    # Windows sem privilegio de symlink: troca por hardlink para fora/alvo.txt
                    if os.path.lexists(link_tmp):
                        os.unlink(link_tmp)
                    os.link(alvo, link_tmp)
                    os.replace(link_tmp, target)
                else:
                    if os.path.lexists(link_tmp):
                        os.unlink(link_tmp)
                    os.symlink(alvo, link_tmp)
                    os.replace(link_tmp, target)
                fd = os.open(file_tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                os.write(fd, safe.encode())
                os.close(fd)
                os.replace(file_tmp, target)
                swaps[0] += 1
            except OSError:
                pass

    t = threading.Thread(target=swapper, daemon=True)
    t.start()
    deadline = time.time() + 2.0
    while swaps[0] < 10 and time.time() < deadline:
        time.sleep(0.001)
    need(swaps[0] > 0, "swapper nao trocou nenhuma vez")
    r = run(["read-loop", root, "segredo.txt", "2000", safe, forbidden], timeout=60)
    stop.set()
    t.join(timeout=2.0)
    for p in (link_tmp, file_tmp):
        try:
            os.unlink(p)
        except OSError:
            pass
    need(r.returncode != 101, f"read-loop trap 101: {r.stderr}")
    need(r.returncode == 0, f"read-loop exit {r.returncode}: {r.stderr}")
    m = re.search(r"READ_LOOP total=(\d+) ok=(\d+) refused=(\d+) bad=(\d+) other=(\d+)", r.stdout)
    need(m is not None, f"saida read-loop: {r.stdout!r}")
    total, ok, refused, bad, other = map(int, m.groups())
    need(total == 2000, f"total {total}")
    need(bad == 0, f"leu alvo do link {bad} vezes")
    need(other == 0, f"conteudo inesperado {other}")
    need(ok + refused == 2000, f"ok+refused={ok + refused}")
    print(f"PARTE2 leituras={total} ok={ok} recusadas={refused} alvo_vazado={bad} trocas={swaps[0]} modo={'hardlink' if IS_WIN else 'symlink'}")
    print("PARTE 2 OK")


# ---------------------------------------------------------------- parte 3
def part3(tmp):
    base = os.path.join(tmp, "p3")
    prep_dir(base)
    root = os.path.join(base, "root")
    prep_dir(root)
    target = os.path.join(root, "atomico.bin")
    size = 131072
    A = b"A" * size
    B = b"B" * size
    write_file(target, A)
    rng = random.Random(30303)
    rounds = 200
    inteiros = 0
    alterados = 0
    prev = A
    for i in range(rounds):
        p = subprocess.Popen([BIN, "write-loop", root, "atomico.bin", str(size), "100000000"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            line = readline_timeout(p.stdout, 10.0)
            need(line != "", f"rodada {i}: filho nao iniciou")
            need(line == "START", f"rodada {i}: linha inicial {line!r}")
            time.sleep(rng.uniform(0.001, 0.012))
            p.kill()  # TerminateProcess no Windows, SIGKILL nos demais
            p.wait(timeout=5)
        finally:
            try:
                p.stdout.close()
            except Exception:
                pass
        data = open(target, "rb").read()
        need(data == A or data == B, f"rodada {i}: conteudo parcial/misturado len={len(data)}")
        inteiros += 1
        if data != prev:
            alterados += 1
        prev = data
    temps_antes = len([n for n in os.listdir(root) if n.startswith(".ponte-tmp-")])
    rs = run(["start", root], timeout=30)
    need(rs.returncode == 0 and "START_OK" in rs.stdout, f"start depois dos kills: {rs.stdout} {rs.stderr}")
    temps_depois = len([n for n in os.listdir(root) if n.startswith(".ponte-tmp-")])
    need(temps_depois == 0, f"temporarios acumulados: {temps_depois}")
    data = open(target, "rb").read()
    need(data == A or data == B, "alvo final nao inteiro")
    need(temps_antes > 0, "nenhum temporario deixado; kills talvez cedo demais")
    print(f"PARTE3 rodadas={rounds} inteiros={inteiros} alterados={alterados} temporarios_antes={temps_antes} temporarios_depois={temps_depois}")
    print("PARTE 3 OK")


# ---------------------------------------------------------------- parte 4
def part4(tmp):
    base = os.path.join(tmp, "p4")
    prep_dir(base)
    race_dir = os.path.join(base, "races")
    prep_dir(race_dir)
    rounds = 1000
    long_holds = 100

    def one_round(i):
        root = os.path.join(race_dir, f"r{i:04d}")
        prep_dir(root)
        hold = 400 if (i % 10 == 0) else 150
        go_path = os.path.join(race_dir, f"go{i:04d}")
        procs = [subprocess.Popen([BIN, "lock-race-go", root, str(hold), go_path],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for _ in range(5)]
        for p in procs:
            line = readline_timeout(p.stdout, 30.0)
            need(line != "", f"corrida {i}: processo nao anunciou READY")
            need(line == "READY", f"corrida {i}: linha inicial {line!r}")
        write_file(go_path, "")
        # o vencedor segura a trava ate os cinco terem respondido WON ou LOCKED
        primeiras = [readline_timeout(p.stdout, 25.0) for p in procs]
        write_file(go_path + ".fim", "")
        outs = []
        for p, primeira in zip(procs, primeiras):
            out_rest, err = p.communicate(timeout=20)
            out_rest = primeira + "\n" + out_rest
            need(p.returncode != 101, f"corrida {i}: trap {err}")
            need(p.returncode == 0, f"corrida {i}: exit {p.returncode} {err}")
            outs.append(out_rest)
        wons = [re.search(r"WON pid=(\d+)", o) for o in outs]
        wons = [m for m in wons if m]
        locked = [o for o in outs if "LOCKED code=already_locked" in o]
        need(len(wons) == 1, f"corrida {i}: vencedores {len(wons)} (saidas={outs})")
        need(len(locked) == 4, f"corrida {i}: perdedores already_locked {len(locked)} (saidas={outs})")
        wpid = wons[0].group(1)
        for o in locked:
            need(f"PID {wpid}" in o, f"corrida {i}: perdedor sem PID {wpid}: {o!r}")
        lockp = os.path.join(root, ".lock")
        need(os.path.exists(lockp), f"corrida {i}: lock apagado")
        conteudo = open(lockp, "r").read().strip()
        need(conteudo == wpid, f"corrida {i}: lock alterado ({conteudo!r} != {wpid})")
        for g in (go_path, go_path + ".fim"):
            try:
                os.unlink(g)
            except OSError:
                pass
        shutil.rmtree(root, ignore_errors=True)
        return hold == 400

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=24) as ex:
        results = list(ex.map(one_round, range(rounds)))
    vitorias = len(results)
    longas = sum(1 for x in results if x)
    need(vitorias == rounds, f"corridas {vitorias}")
    need(longas == long_holds, f"posse 400ms {longas} != {long_holds}")

    # morte violenta do dono libera a trava (SO fecha os handles)
    root = os.path.join(base, "root_lock")
    prep_dir(root)
    liberacoes = 0
    for i in range(3):
        p = subprocess.Popen([BIN, "lock-hold", root, "20"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        line = readline_timeout(p.stdout, 20.0)
        need(line.startswith("READY pid="), f"hold nao pronto: {line!r}")
        ppid = int(line.split("pid=")[1])
        p.kill()
        p.wait(timeout=5)
        p.stdout.close()
        need(os.path.exists(os.path.join(root, ".lock")), "kill apagou lock")
        conteudo = open(os.path.join(root, ".lock"), "r").read().strip()
        need(conteudo == str(ppid), f"lock mudou apos kill: {conteudo!r} != {ppid}")
        rt = run(["lock-try", root])
        need(rt.returncode == 0 and "WON" in rt.stdout, f"apos kill nao libertou: {rt.stdout}")
        liberacoes += 1
    # duas instancias: segunda recebe already_locked com o PID da primeira
    p = subprocess.Popen([BIN, "lock-hold", root, "20"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    line = readline_timeout(p.stdout, 20.0)
    need(line.startswith("READY pid="), f"hold nao pronto: {line!r}")
    ppid = int(line.split("pid=")[1])
    rt = run(["lock-try", root])
    need(rt.returncode == 0 and "already_locked" in rt.stdout and f"PID {ppid}" in rt.stdout, f"segunda instancia: {rt.stdout}")
    p.kill(); p.wait(timeout=5); p.stdout.close()

    # filho nao herda a trava (handle nao herdavel)
    p = subprocess.Popen([BIN, "lock-spawn-child", root, "15"],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    linha1 = readline_timeout(p.stdout, 20.0)
    linha2 = readline_timeout(p.stdout, 20.0)
    m1 = re.match(r"READY pid=(\d+)", linha1)
    m2 = re.match(r"CHILD pid=(\d+)", linha2)
    need(m1 is not None and m2 is not None, f"lock-spawn-child saida: {linha1!r} {linha2!r}")
    cpid = int(m2.group(1))
    need(pid_alive(cpid), f"filho {cpid} nao esta vivo")
    p.kill()
    p.wait(timeout=5)
    try:
        p.stdout.close()
    except Exception:
        pass
    time.sleep(0.05)
    need(pid_alive(cpid), "filho morreu junto com o pai")
    rt = run(["lock-try", root])
    need(rt.returncode == 0 and "WON" in rt.stdout, f"filho herdou trava: {rt.stdout}")
    kill_pid(cpid)
    deadline = time.time() + 3.0
    while time.time() < deadline and pid_alive(cpid):
        time.sleep(0.02)

    removida = os.path.join(base, "raiz_removida")
    prep_dir(removida)
    os.rmdir(removida)
    rm1 = run(["lock-try", removida])
    need(rm1.returncode == 0 and "LOCKED code=missing" in rm1.stdout, f"raiz removida: {rm1.stdout}")
    rmiss = run(["lock-try", os.path.join(base, "nunca_existiu")])
    need(rmiss.returncode == 0 and "LOCKED code=missing" in rmiss.stdout, f"raiz inexistente: {rmiss.stdout}")

    print(f"PARTE4 corridas={rounds} vencedores={vitorias} already_locked=4000 com_400ms={longas} pastas_novas={rounds} kills_liberaram={liberacoes} filho_vivo_apos_pai=sim trava_liberada_com_filho=sim pasta_removida=missing")
    print("PARTE 4 OK")


# ---------------------------------------------------------------- parte 5
def base_config(secret_path=True):
    path = f"/hook/{SEGREDO}" if secret_path else "/hook/caminho"
    return {
        "version": 2,
        "installation": {"name": "ponte-blood", "locale": "pt-BR"},
        "t3": {"address": "http://127.0.0.1:3773"},
        "channels": [
            {
                "id": "alpha",
                "enabled": True,
                "level": "important",
                "authenticator": True,
                "output": {
                    "adapter": "webhook",
                    "url": f"https://example.invalid{path}",
                    "auth": "bearer",
                    "format": "canonical",
                },
                "input": {"adapter": "command_folder", "path": "/var/tmp/commands"},
            },
            {
                "id": "beta",
                "level": "requests",
                "output": {
                    "adapter": "webhook",
                    "url": "https://example.invalid/b",
                    "auth": "standard-webhooks",
                    "format": "canonical",
                },
                "input": {"adapter": "http_inbox", "url": "https://example.invalid/inbox", "max_poll_s": 30},
            },
            {
                "id": "gamma",
                "enabled": False,
                "output": {
                    "adapter": "webhook",
                    "url": f"https://example.invalid/gamma/{SEGREDO}",
                },
            },
        ],
        "paths": {"t3_cli": "/usr/local/bin/t3"},
        "intervals": {"reconcile_s": 60},
        "limits": {
            "command_request_bytes": 524288,
            "command_output_bytes": 200000,
            "webhook_body_bytes": 1048576,
            "request_timeout_s": 600,
        },
    }


def minimal_config():
    return {
        "version": 2,
        "t3": {"address": "http://127.0.0.1:3773"},
        "channels": [],
        "paths": {"t3_cli": "/usr/local/bin/t3"},
    }


def part5(tmp):
    base = os.path.join(tmp, "p5")
    prep_dir(base)
    root = os.path.join(base, "root")
    prep_dir(root)
    cfg_path = os.path.join(root, "config.json")

    def put(data, mode=0o600):
        if os.path.lexists(cfg_path):
            if os.path.islink(cfg_path) or os.path.isfile(cfg_path):
                os.unlink(cfg_path)
        if isinstance(data, dict):
            data = json.dumps(data, ensure_ascii=False)
        write_file(cfg_path, data, mode)

    def load_ok(data):
        put(data)
        r = run(["config-load", root])
        need(r.returncode == 0 and r.stdout.strip() == "OK", f"config valida: {r.stdout!r} {r.stderr!r}")
        d = run(["config-display", root])
        need(d.returncode == 0 and SEGREDO not in d.stdout, f"display vazou segredo: {d.stdout!r}")
        return json.loads(d.stdout)

    def mutate(fn):
        c = base_config()
        fn(c)
        return c

    valid = base_config()
    put(valid)
    rv = run(["config-load", root])
    need(rv.returncode == 0 and rv.stdout.strip() == "OK", f"config valida: {rv.stdout!r} {rv.stderr!r}")
    rd = run(["config-display", root])
    need(rd.returncode == 0 and SEGREDO not in rd.stdout, f"display vazou segredo: {rd.stdout!r}")
    disp = json.loads(rd.stdout)
    need(disp["version"] == 2, "version exibida errada")
    need(disp["installation"] == {"name": "ponte-blood", "locale": "pt-BR"}, f"installation: {disp['installation']}")
    need(disp["t3"] == {"address": "http://127.0.0.1:3773"}, f"t3: {disp['t3']}")
    need([c["id"] for c in disp["channels"]] == ["alpha", "beta", "gamma"], f"ordem canais: {[c['id'] for c in disp['channels']]}")
    al, be, ga = disp["channels"]
    need(al["enabled"] is True and al["level"] == "important" and al["authenticator"] is True, f"alpha: {al}")
    need(al["output"] == {"adapter": "webhook", "url": "https://example.invalid/<oculto>", "auth": "bearer", "format": "canonical"}, f"alpha.output: {al['output']}")
    need(al["input"] == {"adapter": "command_folder", "path": "/var/tmp/commands"}, f"alpha.input: {al['input']}")
    need(be["enabled"] is True and be["level"] == "requests" and be["authenticator"] is True, f"beta: {be}")
    need(be["output"]["auth"] == "standard-webhooks" and be["output"]["url"] == "https://example.invalid/<oculto>", f"beta.output: {be['output']}")
    need(be["input"] == {"adapter": "http_inbox", "url": "https://example.invalid/<oculto>", "max_poll_s": 30}, f"beta.input: {be['input']}")
    need(ga["enabled"] is False and ga["level"] == "important" and ga["authenticator"] is True, f"gamma: {ga}")
    need(ga["output"]["url"] == "https://example.invalid/<oculto>", f"gamma.output: {ga['output']}")
    need("input" not in ga, f"gamma.input nao deveria existir: {ga}")
    need(disp["paths"] == {"t3_cli": "/usr/local/bin/t3"}, f"paths: {disp['paths']}")
    need(disp["intervals"] == {"reconcile_s": 60}, f"intervalos: {disp['intervals']}")
    need(disp["limits"] == {"command_request_bytes": 524288, "command_output_bytes": 200000, "webhook_body_bytes": 1048576, "request_timeout_s": 600}, f"limits: {disp['limits']}")

    # formato antigo completo: adapter mailbox e limites mailbox_* sobem iguais aos nomes novos
    velho = base_config()
    velho["channels"][0]["input"]["adapter"] = "mailbox"
    velho["limits"] = {
        "mailbox_request_bytes": 700000,
        "mailbox_output_bytes": 300000,
        "webhook_body_bytes": 1048576,
        "request_timeout_s": 600,
    }
    dvelho = load_ok(velho)
    need(dvelho["channels"][0]["input"] == {"adapter": "command_folder", "path": "/var/tmp/commands"}, f"input antigo normalizado: {dvelho['channels'][0]['input']}")
    need(dvelho["limits"] == {"command_request_bytes": 700000, "command_output_bytes": 300000, "webhook_body_bytes": 1048576, "request_timeout_s": 600}, f"limits antigos normalizados: {dvelho['limits']}")
    equivalente = base_config()
    equivalente["limits"] = {
        "command_request_bytes": 700000,
        "command_output_bytes": 300000,
        "webhook_body_bytes": 1048576,
        "request_timeout_s": 600,
    }
    need(load_ok(equivalente) == dvelho, "config antiga e nova devem produzir a mesma exibicao")

    # config.example.json do instalador usa http_api como principal, http_inbox como segundo e command_folder desligado
    exemplo_path = os.path.normpath(os.path.join(ROOT, "..", "..", "..", "instalacao", "config.example.json"))
    with open(exemplo_path, "r", encoding="utf-8") as f:
        exemplo_txt = f.read()
    need("mailbox" not in exemplo_txt, "config.example.json ainda cita mailbox")
    dex = load_ok(exemplo_txt)
    need(dex.get("http_api") == {"port": 8173}, f"http_api do exemplo: {dex.get('http_api')}")
    need(len(dex["channels"]) == 3, f"canais do exemplo: {len(dex['channels'])}")
    ex_agent, ex_inbox, ex_folder = dex["channels"]
    need(ex_agent["enabled"] is True and ex_agent["input"] == {"adapter": "http_api"}, f"canal http_api do exemplo: {ex_agent}")
    need(ex_inbox["enabled"] is True and ex_inbox["input"] == {"adapter": "http_inbox", "url": "https://inbox.example.invalid/<oculto>", "max_poll_s": 2}, f"canal http_inbox do exemplo: {ex_inbox}")
    need(ex_folder["enabled"] is False and ex_folder["input"] == {"adapter": "command_folder", "path": "/var/lib/ponte-blood/commands-folder"}, f"canal command_folder do exemplo: {ex_folder}")
    need(dex["limits"]["command_request_bytes"] == 524288 and dex["limits"]["command_output_bytes"] == 200000, f"limits do exemplo: {dex['limits']}")
    need("mailbox_request_bytes" not in dex["limits"] and "mailbox_output_bytes" not in dex["limits"], f"exemplo com limite antigo: {dex['limits']}")

    # minimo: canais vazios, installation, intervals e limits padrao
    dmin = load_ok(minimal_config())
    need(dmin["installation"] == {"name": "ponte-blood", "locale": "pt-BR"}, f"installation padrao: {dmin['installation']}")
    need(dmin["channels"] == [], f"channels vazios: {dmin['channels']}")
    need(dmin["intervals"] == {"reconcile_s": 60}, f"intervalos padrao: {dmin['intervals']}")
    need(dmin["limits"] == {"command_request_bytes": 524288, "command_output_bytes": 200000, "webhook_body_bytes": 1048576, "request_timeout_s": 600}, f"limits padrao: {dmin['limits']}")

    # padroes de canal: ligado, important, autenticador ligado, sem output/input
    cdef = minimal_config()
    cdef["channels"] = [{"id": "a1"}, {"id": "b_2-x"}]
    ddef = load_ok(cdef)
    for ch in ddef["channels"]:
        need(ch["enabled"] is True and ch["level"] == "important" and ch["authenticator"] is True, f"padroes do canal: {ch}")
        need("output" not in ch and "input" not in ch, f"adaptadores ausentes deveriam sumir: {ch}")

    # installation.name e locale alternativos aceitos
    calt = base_config()
    calt["installation"] = {"name": "alpha-2", "locale": "en"}
    dalt = load_ok(calt)
    need(dalt["installation"] == {"name": "alpha-2", "locale": "en"}, f"installation alternativa: {dalt['installation']}")

    # auth padrao bearer e format padrao canonical
    cout = minimal_config()
    cout["channels"] = [{"id": "alpha", "output": {"adapter": "webhook", "url": "https://example.invalid/hook"}}]
    dout = load_ok(cout)
    need(dout["channels"][0]["output"] == {"adapter": "webhook", "url": "https://example.invalid/<oculto>", "auth": "bearer", "format": "canonical"}, f"output padrao: {dout['channels'][0]['output']}")

    # registro de formatos: canonical, muse e max aceitos e exibidos
    for fmt in ("muse", "max"):
        cfmt = minimal_config()
        cfmt["channels"] = [{"id": "alpha", "output": {"adapter": "webhook", "url": "https://example.invalid/hook", "format": fmt}}]
        dfmt = load_ok(cfmt)
        need(dfmt["channels"][0]["output"]["format"] == fmt, f"formato {fmt}: {dfmt['channels'][0]['output']}")
    # http de loopback aceito para webhook (servidores locais de prova)
    cloop = minimal_config()
    cloop["channels"] = [{"id": "alpha", "output": {"adapter": "webhook", "url": "http://127.0.0.1:8080/hook", "format": "muse"}}]
    dloop = load_ok(cloop)
    need(dloop["channels"][0]["output"]["url"] == "http://127.0.0.1:8080/<oculto>", f"loopback: {dloop['channels'][0]['output']}")
    cloop6 = minimal_config()
    cloop6["channels"] = [{"id": "alpha", "output": {"adapter": "webhook", "url": "http://[::1]:8080/hook"}}]
    load_ok(cloop6)
    formatos_ok = 4

    # 16 canais aceitos
    c16 = minimal_config()
    c16["channels"] = [{"id": f"c{i}"} for i in range(16)]
    load_ok(c16)

    casos = []
    def add(nome, data, campo, razao=None):
        casos.append((nome, data, campo, razao))

    add("chave desconhecida topo", mutate(lambda c: c.__setitem__("extra", 1)), "extra", "desconhecida")
    add("chave desconhecida t3", mutate(lambda c: c["t3"].__setitem__("extra", 1)), "t3.extra", "desconhecida")
    add("chave desconhecida installation", mutate(lambda c: c["installation"].__setitem__("extra", 1)), "installation.extra", "desconhecida")
    add("chave desconhecida canal", mutate(lambda c: c["channels"][0].__setitem__("extra", 1)), "channels[0].extra", "desconhecida")
    add("chave desconhecida output", mutate(lambda c: c["channels"][0]["output"].__setitem__("extra", 1)), "channels[0].output.extra", "desconhecida")
    add("chave desconhecida input", mutate(lambda c: c["channels"][1]["input"].__setitem__("extra", 1)), "channels[1].input.extra", "desconhecida")
    add("chave desconhecida paths", mutate(lambda c: c["paths"].__setitem__("extra", 1)), "paths.extra", "desconhecida")
    add("chave antiga paths.commands", mutate(lambda c: c["paths"].__setitem__("commands", "/tmp/m")), "paths.commands", "desconhecida")
    add("chave antiga max_inbox", mutate(lambda c: c.__setitem__("max_inbox", {"enabled": False, "url": ""})), "max_inbox", "desconhecida")
    add("chave desconhecida intervals", mutate(lambda c: c["intervals"].__setitem__("extra", 1)), "intervals.extra", "desconhecida")
    add("chave desconhecida limits", mutate(lambda c: c["limits"].__setitem__("extra", 1)), "limits.extra", "desconhecida")
    base_txt = json.dumps(valid, ensure_ascii=False)
    add("chave repetida topo", base_txt[:-1] + ', "version": 2}', "version", "repetida")
    add("chave repetida t3.address", base_txt.replace('"address": "http://127.0.0.1:3773"', '"address": "http://127.0.0.1:3773", "address": "http://127.0.0.1:3773"', 1), "t3.address", "repetida")
    add("chave repetida channels[0].enabled", base_txt.replace('"enabled": true', '"enabled": true, "enabled": true', 1), "channels[0].enabled", "repetida")
    add("chave repetida intervals.reconcile_s", base_txt.replace('"reconcile_s": 60', '"reconcile_s": 60, "reconcile_s": 60', 1), "intervals.reconcile_s", "repetida")

    add("formato antigo sem version", {
        "t3": {"address": "http://127.0.0.1:3773"},
        "channels": {"alpha": {"enabled": True, "url": "https://example.invalid/h", "auth": "bearer"}, "beta": {"enabled": False}},
        "paths": {"commands": "/var/tmp/m", "t3_cli": "/usr/local/bin/t3"},
        "max_inbox": {"enabled": False, "url": ""},
    }, "version", "formato antigo")
    add("falta version", mutate(lambda c: c.pop("version")), "version", "formato antigo")
    add("version 1", mutate(lambda c: c.__setitem__("version", 1)), "version", "2")
    add("version 3", mutate(lambda c: c.__setitem__("version", 3)), "version", "2")
    add("version texto", mutate(lambda c: c.__setitem__("version", "2")), "version", "inteiro")
    add("version booleano", mutate(lambda c: c.__setitem__("version", True)), "version", "inteiro")
    add("version fracao", mutate(lambda c: c.__setitem__("version", 2.5)), "version", "inteiro")

    add("installation tipo errado", mutate(lambda c: c.__setitem__("installation", [])), "installation", "objeto")
    add("installation.name vazio", mutate(lambda c: c["installation"].__setitem__("name", "")), "installation.name", "nome")
    add("installation.name maiusculo", mutate(lambda c: c["installation"].__setitem__("name", "Alpha")), "installation.name", "nome")
    add("installation.name com underscore", mutate(lambda c: c["installation"].__setitem__("name", "alpha_1")), "installation.name", "nome")
    add("installation.name comeca hifen", mutate(lambda c: c["installation"].__setitem__("name", "-alpha")), "installation.name", "nome")
    add("installation.name 49 chars", mutate(lambda c: c["installation"].__setitem__("name", "a" * 49)), "installation.name", "nome")
    add("installation.name numero", mutate(lambda c: c["installation"].__setitem__("name", 7)), "installation.name", "texto")
    add("installation.locale desconhecido", mutate(lambda c: c["installation"].__setitem__("locale", "es")), "installation.locale", "pt-BR")

    add("channels objeto antigo", mutate(lambda c: c.__setitem__("channels", {"alpha": {}})), "channels", "lista")
    add("channels numero", mutate(lambda c: c.__setitem__("channels", 3)), "channels", "lista")
    add("falta channels", mutate(lambda c: c.pop("channels")), "channels", "obrigatorio")
    add("canal tipo errado", mutate(lambda c: c["channels"].__setitem__(0, 1)), "channels[0]", "objeto")
    add("17 canais", mutate(lambda c: c.__setitem__("channels", [{"id": f"c{i}"} for i in range(17)])), "channels", "16")

    add("falta id", mutate(lambda c: c["channels"][0].pop("id")), "channels[0].id", "obrigatorio")
    add("id numero", mutate(lambda c: c["channels"][0].__setitem__("id", 7)), "channels[0].id", "texto")
    add("id vazio", mutate(lambda c: c["channels"][0].__setitem__("id", "")), "channels[0].id", "id")
    add("id maiusculo", mutate(lambda c: c["channels"][0].__setitem__("id", "Alpha")), "channels[0].id", "id")
    add("id com ponto", mutate(lambda c: c["channels"][0].__setitem__("id", "a.b")), "channels[0].id", "id")
    add("id comeca hifen", mutate(lambda c: c["channels"][0].__setitem__("id", "-a")), "channels[0].id", "id")
    add("id 33 chars", mutate(lambda c: c["channels"][0].__setitem__("id", "a" * 33)), "channels[0].id", "id")
    add("id external", mutate(lambda c: c["channels"][0].__setitem__("id", "external")), "channels[0].id", "external")
    add("id repetido", mutate(lambda c: c["channels"][1].__setitem__("id", "alpha")), "channels[1].id", "repetido")
    add("id repetido terceiro", mutate(lambda c: c["channels"][2].__setitem__("id", "alpha")), "channels[2].id", "repetido")
    add("enabled texto", mutate(lambda c: c["channels"][0].__setitem__("enabled", "sim")), "channels[0].enabled", "booleano")
    add("authenticator numero", mutate(lambda c: c["channels"][0].__setitem__("authenticator", 1)), "channels[0].authenticator", "booleano")
    add("level desconhecido", mutate(lambda c: c["channels"][0].__setitem__("level", "critical")), "channels[0].level", "nivel")
    add("level numero", mutate(lambda c: c["channels"][0].__setitem__("level", 1)), "channels[0].level", "texto")

    add("output tipo errado", mutate(lambda c: c["channels"][0].__setitem__("output", "webhook")), "channels[0].output", "objeto")
    add("output sem adapter", mutate(lambda c: c["channels"][0]["output"].pop("adapter")), "channels[0].output.adapter", "obrigatorio")
    add("output adapter numero", mutate(lambda c: c["channels"][0]["output"].__setitem__("adapter", 1)), "channels[0].output.adapter", "texto")
    add("output adapter desconhecido", mutate(lambda c: c["channels"][1]["output"].__setitem__("adapter", "smtp")), "channels[1].output.adapter", "desconhecido")
    add("output url http", mutate(lambda c: c["channels"][0]["output"].__setitem__("url", "http://example.invalid/hook")), "channels[0].output.url", "https")
    add("output url vazia", mutate(lambda c: c["channels"][0]["output"].__setitem__("url", "")), "channels[0].output.url", "obrigatorio")
    add("output url userpass", mutate(lambda c: c["channels"][0]["output"].__setitem__("url", f"https://user:{SEGREDO}@example.invalid/hook")), "channels[0].output.url", "usuario/senha")
    add("output url sem host", mutate(lambda c: c["channels"][0]["output"].__setitem__("url", "https:///hook")), "channels[0].output.url", "sem host")
    add("output url porta zero", mutate(lambda c: c["channels"][0]["output"].__setitem__("url", "https://example.invalid:0/hook")), "channels[0].output.url", "porta")
    add("output url porta alta", mutate(lambda c: c["channels"][0]["output"].__setitem__("url", "https://example.invalid:65536/hook")), "channels[0].output.url", "porta")
    add("output url ftp", mutate(lambda c: c["channels"][0]["output"].__setitem__("url", "ftp://example.invalid/hook")), "channels[0].output.url", "URL invalida")
    add("output url numero", mutate(lambda c: c["channels"][0]["output"].__setitem__("url", 9)), "channels[0].output.url", "texto")
    add("output auth invalido", mutate(lambda c: c["channels"][0]["output"].__setitem__("auth", "hmac")), "channels[0].output.auth", "bearer")
    add("output auth numero", mutate(lambda c: c["channels"][0]["output"].__setitem__("auth", 1)), "channels[0].output.auth", "texto")
    add("output format desconhecido", mutate(lambda c: c["channels"][0]["output"].__setitem__("format", "legacy")), "channels[0].output.format", "canonical")
    add("output format desconhecido nomes", mutate(lambda c: c["channels"][0]["output"].__setitem__("format", "legacy2")), "channels[0].output.format", "muse")
    add("output format numero", mutate(lambda c: c["channels"][0]["output"].__setitem__("format", 2)), "channels[0].output.format", "texto")
    add("output url http localhost", mutate(lambda c: c["channels"][0]["output"].__setitem__("url", "http://localhost:8080/hook")), "channels[0].output.url", "127.0.0.1")

    add("input tipo errado", mutate(lambda c: c["channels"][0].__setitem__("input", "command_folder")), "channels[0].input", "objeto")
    add("input sem adapter", mutate(lambda c: c["channels"][0]["input"].pop("adapter")), "channels[0].input.adapter", "obrigatorio")
    add("input adapter desconhecido", mutate(lambda c: c["channels"][1]["input"].__setitem__("adapter", "queue")), "channels[1].input.adapter", "desconhecido")
    add("command_folder sem path", mutate(lambda c: c["channels"][0]["input"].pop("path")), "channels[0].input.path", "obrigatorio")
    add("command_folder path relativo", mutate(lambda c: c["channels"][0]["input"].__setitem__("path", "relativo/mail")), "channels[0].input.path", "absoluto")
    add("command_folder path numero", mutate(lambda c: c["channels"][0]["input"].__setitem__("path", 9)), "channels[0].input.path", "texto")
    add("command_folder path grande", mutate(lambda c: c["channels"][0]["input"].__setitem__("path", "/" + "a" * 4096)), "channels[0].input.path", "invalido")
    add("http_inbox sem url", mutate(lambda c: c["channels"][1]["input"].pop("url")), "channels[1].input.url", "obrigatorio")
    add("http_inbox http", mutate(lambda c: c["channels"][1]["input"].__setitem__("url", "http://example.invalid/inbox")), "channels[1].input.url", "https")
    add("http_inbox userpass", mutate(lambda c: c["channels"][1]["input"].__setitem__("url", f"https://u:{SEGREDO}@example.invalid/inbox")), "channels[1].input.url", "usuario/senha")
    add("http_inbox sem host", mutate(lambda c: c["channels"][1]["input"].__setitem__("url", "https:///inbox")), "channels[1].input.url", "sem host")
    add("http_inbox porta zero", mutate(lambda c: c["channels"][1]["input"].__setitem__("url", "https://example.invalid:0/inbox")), "channels[1].input.url", "porta")
    add("http_inbox max_poll zero", mutate(lambda c: c["channels"][1]["input"].__setitem__("max_poll_s", 0)), "channels[1].input.max_poll_s", "faixa")
    add("http_inbox max_poll alto", mutate(lambda c: c["channels"][1]["input"].__setitem__("max_poll_s", 61)), "channels[1].input.max_poll_s", "faixa")
    add("http_inbox max_poll texto", mutate(lambda c: c["channels"][1]["input"].__setitem__("max_poll_s", "30")), "channels[1].input.max_poll_s", "inteiro")
    add("http_inbox max_poll negativo", mutate(lambda c: c["channels"][1]["input"].__setitem__("max_poll_s", -1)), "channels[1].input.max_poll_s", "inteiro")

    add("t3.address numero", mutate(lambda c: c["t3"].__setitem__("address", 123)), "t3.address", "texto")
    add("t3 https", mutate(lambda c: c["t3"].__setitem__("address", "https://127.0.0.1:3773")), "t3.address", "http")
    add("t3 host remoto", mutate(lambda c: c["t3"].__setitem__("address", "http://192.168.1.2:3773")), "t3.address", "host")
    add("t3 porta 0", mutate(lambda c: c["t3"].__setitem__("address", "http://127.0.0.1:0")), "t3.address", "porta")
    add("t3 porta 65536", mutate(lambda c: c["t3"].__setitem__("address", "http://127.0.0.1:65536")), "t3.address", "porta")
    add("t3 sem porta", mutate(lambda c: c["t3"].__setitem__("address", "http://127.0.0.1")), "t3.address", "porta")
    add("t3 com consulta", mutate(lambda c: c["t3"].__setitem__("address", "http://127.0.0.1:3773?x=1")), "t3.address")
    add("t3 userpass", mutate(lambda c: c["t3"].__setitem__("address", "http://u:p@127.0.0.1:3773")), "t3.address", "usuario/senha")
    add("falta t3", mutate(lambda c: c.pop("t3")), "t3", "obrigatorio")
    add("falta t3.address", mutate(lambda c: c["t3"].pop("address")), "t3.address", "obrigatorio")

    add("intervalo reconciliacao baixo", mutate(lambda c: c["intervals"].__setitem__("reconcile_s", 4)), "intervals.reconcile_s", "faixa")
    add("intervalo reconciliacao alto", mutate(lambda c: c["intervals"].__setitem__("reconcile_s", 3601)), "intervals.reconcile_s", "faixa")
    add("intervalo tipo texto", mutate(lambda c: c["intervals"].__setitem__("reconcile_s", "60")), "intervals.reconcile_s", "inteiro")
    add("intervalo negativo", mutate(lambda c: c["intervals"].__setitem__("reconcile_s", -1)), "intervals.reconcile_s", "inteiro")
    add("limite baixo", mutate(lambda c: c["limits"].__setitem__("command_request_bytes", 1023)), "limits.command_request_bytes", "faixa")
    add("limite antigo baixo", mutate(lambda c: (c["limits"].pop("command_request_bytes"), c["limits"].__setitem__("mailbox_request_bytes", 1023))), "limits.mailbox_request_bytes", "faixa")
    add("limite alto", mutate(lambda c: c["limits"].__setitem__("webhook_body_bytes", 16777217)), "limits.webhook_body_bytes", "faixa")
    add("limite timeout zero", mutate(lambda c: c["limits"].__setitem__("request_timeout_s", 0)), "limits.request_timeout_s", "faixa")
    add("limite negativo", mutate(lambda c: c["limits"].__setitem__("command_output_bytes", -5)), "limits.command_output_bytes", "inteiro")
    add("limite tipo booleano", mutate(lambda c: c["limits"].__setitem__("command_output_bytes", True)), "limits.command_output_bytes", "inteiro")
    add("limites nome antigo e novo juntos request", mutate(lambda c: c["limits"].__setitem__("mailbox_request_bytes", 524288)), "limits.command_request_bytes", "mailbox_request_bytes")
    add("limites nome antigo e novo juntos output", mutate(lambda c: c["limits"].__setitem__("mailbox_output_bytes", 200000)), "limits.command_output_bytes", "mailbox_output_bytes")
    add("caminho t3_cli relativo", mutate(lambda c: c["paths"].__setitem__("t3_cli", "t3")), "paths.t3_cli", "absoluto")
    add("caminho t3_cli numero", mutate(lambda c: c["paths"].__setitem__("t3_cli", 9)), "paths.t3_cli", "texto")
    add("caminho t3_cli grande", mutate(lambda c: c["paths"].__setitem__("t3_cli", "/" + "a" * 4096)), "paths.t3_cli", "invalido")
    add("falta paths", mutate(lambda c: c.pop("paths")), "paths", "obrigatorio")
    add("falta paths.t3_cli", mutate(lambda c: c["paths"].pop("t3_cli")), "paths.t3_cli", "obrigatorio")

    add("segredo token topo", mutate(lambda c: c.__setitem__("token", SEGREDO)), "token", "segredo")
    add("segredo password topo", mutate(lambda c: c.__setitem__("password", SEGREDO)), "password", "segredo")
    add("segredo bearer topo", mutate(lambda c: c.__setitem__("bearer", SEGREDO)), "bearer", "segredo")
    add("segredo TOKEN maiusculo", mutate(lambda c: c.__setitem__("TOKEN", SEGREDO)), "TOKEN", "segredo")
    add("segredo aninhado output.token", mutate(lambda c: c["channels"][0]["output"].__setitem__("token", SEGREDO)), "channels[0].output.token", "segredo")
    add("segredo aninhado output.secret", mutate(lambda c: c["channels"][1]["output"].__setitem__("secret", SEGREDO)), "channels[1].output.secret", "segredo")
    add("segredo aninhado input.password", mutate(lambda c: c["channels"][0]["input"].__setitem__("password", SEGREDO)), "channels[0].input.password", "segredo")
    add("segredo aninhado input.bearer", mutate(lambda c: c["channels"][1]["input"].__setitem__("bearer", SEGREDO)), "channels[1].input.bearer", "segredo")
    add("segredo aninhado installation.token", mutate(lambda c: c["installation"].__setitem__("token", SEGREDO)), "installation.token", "segredo")
    add("valor chave desconhecida", mutate(lambda c: c.__setitem__("extra", SEGREDO)), "extra", "desconhecida")

    add("json trailing comma", '{"version": 2, "t3": {"address": "http://127.0.0.1:3773",}, "segredo": "' + SEGREDO + '"}', "config", "JSON")
    add("json NaN", '{"version": 2, "t3": NaN, "x": "' + SEGREDO + '"}', "config", "JSON")
    add("json truncado", '{"version": 2, "t3": {"address": "http://127.0.0.1:3773"}, "x": "' + SEGREDO, "config", "JSON")
    add("json raiz array", '["' + SEGREDO + '"]', "config", "objeto")
    add("json utf8 invalido", b'{"version": 2, "t3": "\xff\xfe"}', "config", "UTF-8")
    grande = json.dumps(valid, ensure_ascii=False) + (" " * 70000)
    add("arquivo acima 64kb", grande, "config", "acima")
    if IS_WIN:
        add("arquivo ACL aberta (Everyone)", json.dumps(valid, ensure_ascii=False), "config", "unsafe_acl")
    else:
        add("arquivo modo 0644", json.dumps(valid, ensure_ascii=False), "config", "unsafe_mode")

    executados = 0
    for nome, data, campo, razao in casos:
        if nome == "json utf8 invalido":
            put("", 0o600)
            with open(cfg_path, "wb") as f:
                f.write(data)
            if not IS_WIN:
                os.chmod(cfg_path, 0o600)
        else:
            put(data)
        if nome == "arquivo modo 0644":
            os.chmod(cfg_path, 0o644)
        if nome == "arquivo ACL aberta (Everyone)":
            win_grant(cfg_path, "S-1-1-0", "R")
        r = run(["config-load", root], timeout=15)
        need(r.returncode != 101, f"{nome}: TRAP exit 101: {r.stdout} {r.stderr}")
        need(r.returncode == 0, f"{nome}: exit {r.returncode}: {r.stderr}")
        need(r.stdout.startswith("ERR "), f"{nome}: nao recusou: {r.stdout!r}")
        need(campo in r.stdout, f"{nome}: campo {campo!r} ausente em {r.stdout.strip()!r}")
        if razao:
            need(razao in r.stdout, f"{nome}: motivo {razao!r} ausente em {r.stdout.strip()!r}")
        need(SEGREDO not in r.stdout and SEGREDO not in r.stderr, f"{nome}: vazou segredo")
        executados += 1

    # config linkada para fora
    if os.path.lexists(cfg_path):
        os.unlink(cfg_path)
    fora = os.path.join(base, "fora_cfg.json")
    write_file(fora, json.dumps(valid, ensure_ascii=False))
    if IS_WIN:
        os.link(fora, cfg_path)
        r = run(["config-load", root])
        need(r.returncode == 0 and r.stdout.startswith("ERR ") and "config" in r.stdout and "hardlink" in r.stdout, f"config hardlink: {r.stdout!r}")
    else:
        os.symlink(fora, cfg_path)
        r = run(["config-load", root])
        need(r.returncode == 0 and r.stdout.startswith("ERR ") and "config" in r.stdout and "symlink" in r.stdout, f"config symlink: {r.stdout!r}")
    need(SEGREDO not in r.stdout + r.stderr, "config link vazou segredo")
    executados += 1
    os.unlink(cfg_path)
    need(executados >= 120, f"casos invalidos {executados} < 120")

    mutdir = os.path.join(base, "muts")
    os.makedirs(mutdir, exist_ok=True)
    rng = random.Random(20261227)
    base_bytes = json.dumps(base_config(), ensure_ascii=False).encode()
    tokens = [b'"token"', b"null", b"1e400", b"[", b"{", b"}", b":", b",", b'"secret"', b"\xff", b"{}", b"[]", b'"' + SEGREDO.encode() + b'"']
    for i in range(2000):
        b = bytearray(base_bytes)
        for _ in range(rng.randint(1, 4)):
            op = rng.randrange(7)
            if not b:
                b = bytearray(base_bytes)
            if op == 0:
                pos = rng.randrange(len(b)); b[pos] = rng.randrange(256)
            elif op == 1:
                pos = rng.randrange(len(b) + 1); b[pos:pos] = bytes([rng.randrange(256)])
            elif op == 2:
                pos = rng.randrange(len(b)); del b[pos:pos + rng.randint(1, 8)]
            elif op == 3:
                b = b[:rng.randrange(len(b) + 1)]
            elif op == 4:
                pos = rng.randrange(len(b) + 1); b[pos:pos] = rng.choice(tokens)
            elif op == 5:
                pos = rng.randrange(len(b)); b[pos] = rng.choice(b"{}[],:\"0123456789eE.-+ \n")
            else:
                b = bytearray(bytes(b) * 2)
        if len(b) > 65536:
            b = b[:65536]
        path = os.path.join(mutdir, f"m{i:04d}.json")
        with open(path, "wb") as f:
            f.write(b)
    rb = run(["config-batch", mutdir], timeout=60)
    need(rb.returncode != 101, f"config-batch TRAP 101: {rb.stderr}")
    need(rb.returncode == 0, f"config-batch exit {rb.returncode}: {rb.stderr}")
    mb = re.search(r"LOTE total=(\d+) ok=(\d+) err=(\d+)", rb.stdout)
    need(mb is not None, f"saida lote: {rb.stdout!r} {rb.stderr!r}")
    total, ok, errs = map(int, mb.groups())
    need(total == 2000 and ok + errs == 2000, f"lote total={total} ok={ok} err={errs}")
    print(f"PARTE5 casos_invalidos={executados} formatos_validos={formatos_ok} canais=16 mutados=2000 semente=20261227 ok={ok} recusados={errs} traps=0")
    print("PARTE 5 OK")


# ---------------------------------------------------------------- parte 6
def part6(tmp):
    base = os.path.join(tmp, "p6")
    prep_dir(base)
    root = os.path.join(base, "root")
    prep_dir(root)
    cfg_path = os.path.join(root, "config.json")

    def put(data, mode=0o600):
        if os.path.lexists(cfg_path):
            os.unlink(cfg_path)
        if isinstance(data, dict):
            data = json.dumps(data, ensure_ascii=False)
        write_file(cfg_path, data, mode)

    mensagens = []
    def collect(args):
        r = run(args)
        need(r.returncode != 101, f"trap 101 em {args}: {r.stderr}")
        mensagens.append(r.stdout)
        mensagens.append(r.stderr)
        return r

    c = base_config(); c["token"] = SEGREDO; put(c); collect(["config-load", root])
    c = base_config(); c["channels"][0]["output"]["secret"] = SEGREDO; put(c); collect(["config-load", root])
    c = base_config(); c["channels"][1]["input"]["password"] = SEGREDO; put(c); collect(["config-load", root])
    c = base_config(); c["installation"]["bearer"] = SEGREDO; put(c); collect(["config-load", root])
    c = base_config(); c["extra"] = SEGREDO; put(c); collect(["config-load", root])
    put(base_config())
    r = collect(["config-display", root])
    need("<oculto>" in r.stdout, "display nao ocultou url")
    c = base_config(); c["channels"][0]["output"]["url"] = f"https://user:{SEGREDO}@example.invalid/hook/{SEGREDO}"; put(c); collect(["config-load", root])
    c = base_config(); c["channels"][1]["input"]["url"] = f"https://example.invalid/inbox/{SEGREDO}?x={SEGREDO}"; put(c); r = collect(["config-display", root])
    need("<oculto>" in r.stdout, "display nao ocultou http_inbox")
    put('{"version": 2, "t3": {"address": "http://127.0.0.1:3773"}, "x": "' + SEGREDO); collect(["config-load", root])
    put('["' + SEGREDO + '"]'); collect(["config-load", root])
    put(json.dumps(base_config(), ensure_ascii=False) + (" " * 70000)); collect(["config-load", root])
    # segredo em arquivo inseguro: mensagem nao pode mostrar conteudo
    inseguro = os.path.join(root, "arquivo.txt")
    write_file(inseguro, SEGREDO)
    if IS_WIN:
        win_grant(inseguro, "S-1-1-0", "R")
        esperado = "unsafe_acl"
    else:
        os.chmod(inseguro, 0o644)
        esperado = "unsafe_mode"
    r = collect(["check-file", inseguro])
    need(esperado in r.stdout, f"check-file inseguro: {r.stdout}")
    r = collect(["read", root, "arquivo.txt", "65536"])
    need(esperado in r.stdout, f"read inseguro: {r.stdout}")
    fora = os.path.join(base, "fora.txt")
    write_file(fora, SEGREDO)
    link = os.path.join(root, "link.txt")
    if IS_WIN:
        os.link(fora, link)
        cod_link = "hardlink"
    else:
        os.symlink(fora, link)
        cod_link = "symlink"
    r = collect(["check-file", link])
    need(cod_link in r.stdout, f"check-file link: {r.stdout}")
    r = collect(["read", root, "link.txt", "65536"])
    need(cod_link in r.stdout, f"read link: {r.stdout}")
    todas = "\n".join(mensagens)
    need(SEGREDO not in todas, "SEGREDO vazou em mensagem")
    print(f"PARTE6 mensagens_verificadas={len(mensagens)} ocorrencias_segredo=0")
    print("PARTE 6 OK")


# ---------------------------------------------------------------- parte 7 (ACL, heranca, nomes, stress, Show)
def part7(tmp):
    if IS_LINUX and not linux_acl_available():
        print("PARTE7 PULADA: setfacl/getfacl ausentes")
        print("PARTE 7 OK")
        return
    base = os.path.join(tmp, "p7")
    prep_dir(base)
    stats = []
    limpar = []  # (path, ...) para limpeza de ACL

    def refuse(args, code, rotulo, exato=False):
        r = run(args, timeout=30)
        need(r.returncode != 101, f"{rotulo}: trap 101: {r.stderr}")
        need(r.returncode == 0, f"{rotulo}: exit {r.returncode}: {r.stderr}")
        got, _msg = parse_refusal(r.stdout)
        if got is None:
            m = re.search(r"(?:REFUSED|LOCKED) code=(\S+)", r.stdout)
            if m:
                got = m.group(1)
        # No Linux a mascara da ACL aparece nos bits de grupo do modo, conferido antes da ACL.
        aceitos = (code, "unsafe_mode") if IS_LINUX and not exato else (code,)
        need(got in aceitos, f"{rotulo}: esperado {code}, veio {got} ({r.stdout.strip()})")
        stats.append(rotulo)
        return r

    try:
        # 1. allow em arquivo (Everyone, Users, Authenticated Users no Windows; everyone/outro usuario nos demais)
        root_file = os.path.join(base, "root_file")
        prep_dir(root_file)
        fa = os.path.join(root_file, "arquivo.txt")
        write_file(fa, "conteudo")
        if IS_WIN:
            # OWNER RIGHTS so vale para o dono, ja conferido: aceito
            win_grant(fa, "S-1-3-4", "F")
            r = run(["check-file", fa])
            need(r.stdout.startswith("OK"), f"direitos do dono recusados: {r.stdout}")
            win_remove(fa, "S-1-3-4")
            stats.append("direitos do dono aceitos")
            for sid, nome in WIN_SUBJECTS:
                win_grant(fa, sid, "R")
                limpar.append(fa)
                refuse(["check-file", fa], "unsafe_acl", f"allow {nome} em arquivo (check-file)")
                refuse(["read", root_file, "arquivo.txt", "100"], "unsafe_acl", f"allow {nome} em arquivo (read)")
                win_remove(fa, sid)
            r = run(["check-file", fa])
            need(r.stdout.startswith("OK"), f"arquivo depois de limpar: {r.stdout}")
        else:
            acl_allow_read_third(fa)
            limpar.append(fa)
            if IS_MAC:
                need(mac_has_acl(mac_acl_text(fa)), "ACL allow nao apareceu no arquivo")
            refuse(["check-file", fa], "unsafe_acl", "allow em arquivo (check-file)")
            refuse(["read", root_file, "arquivo.txt", "100"], "unsafe_acl", "allow em arquivo (read)")
            acl_clear_third(fa)
            r = run(["check-file", fa])
            need(r.stdout.startswith("OK"), f"arquivo depois de limpar ACL: {r.stdout}")

        # 2. allow em pasta raiz
        root_acl = os.path.join(base, "root_acl")
        prep_dir(root_acl)
        write_file(os.path.join(root_acl, "dentro.txt"), "x")
        acl_allow_read_third(root_acl)
        limpar.append(root_acl)
        ref = refuse(["read", root_acl, "dentro.txt", "100"], "unsafe_acl", "allow em pasta raiz (read)")
        if IS_WIN:
            refuse(["write", root_acl, "novo.txt", "x"], "unsafe_acl", "allow em pasta raiz (write)")
            refuse(["start", root_acl], "unsafe_acl", "allow em pasta raiz (start)")
            need(not os.path.exists(os.path.join(root_acl, "novo.txt")), "arquivo criado em pasta com allow")
        else:
            refuse(["write", root_acl, "novo.txt", "x"], "unsafe_acl", "allow em pasta raiz (write)")
            refuse(["start", root_acl], "unsafe_acl", "allow em pasta raiz (start)")
            need(not os.path.exists(os.path.join(root_acl, "novo.txt")), "arquivo criado em pasta com allow")
        acl_clear_third(root_acl)

        # 3. allow em subpasta
        root_sub = os.path.join(base, "root_sub")
        prep_dir(root_sub)
        sub = os.path.join(root_sub, "sub")
        prep_dir(sub)
        write_file(os.path.join(sub, "f.txt"), "y")
        acl_allow_read_third(sub)
        limpar.append(sub)
        refuse(["read", root_sub, "sub/f.txt", "100"], "unsafe_acl", "allow em subpasta (read)")
        acl_clear_third(sub)

        # 4. allow no -wal (e nos outros auxiliares no Windows)
        dbdir = os.path.join(base, "db")
        prep_dir(dbdir)
        db = os.path.join(dbdir, "ponte.sqlite")
        for suf in ("", "-wal", "-shm", "-journal"):
            write_file(db + suf, "x")
        r = run(["check-db", db])
        need(r.returncode == 0 and r.stdout.startswith("OK"), f"db antes da ACL: {r.stdout}")
        for suf in (("-wal", "-shm", "-journal") if IS_WIN else ("-wal",)):
            alvo = db + suf
            acl_allow_read_third(alvo)
            limpar.append(alvo)
            refuse(["check-db", db], "unsafe_acl", f"allow no {suf}")
            acl_clear_third(alvo)
            r = run(["check-db", db])
            need(r.stdout.startswith("OK"), f"db depois de limpar {suf}: {r.stdout}")

        # 5. allow no .lock (nao altera o arquivo nem adquire)
        root_lock = os.path.join(base, "root_lock")
        prep_dir(root_lock)
        lock = os.path.join(root_lock, ".lock")
        write_file(lock, "12345\n")
        acl_allow_read_third(lock)
        limpar.append(lock)
        refuse(["lock-try", root_lock], "unsafe_acl", "allow no .lock")
        need(open(lock, "r").read() == "12345\n", "lock com ACL foi alterado")
        acl_clear_third(lock)
        rl = run(["lock-try", root_lock])
        need(rl.returncode == 0 and "WON" in rl.stdout, f"lock-try apos limpar ACL: {rl.stdout}")

        # 6. so deny / ACL que nao concede a terceiros e aceita
        root_deny = os.path.join(base, "root_deny")
        prep_dir(root_deny)
        fd = os.path.join(root_deny, "deny.txt")
        write_file(fd, "deny-ok")
        if IS_WIN:
            win_deny(fd, "S-1-1-0", "WD")
            limpar.append(("deny", fd))
            r = run(["check-file", fd])
            need(r.returncode == 0 and r.stdout.startswith("OK"), f"deny-only check-file: {r.stdout}")
            r = run(["read", root_deny, "deny.txt", "100"])
            need(r.returncode == 0 and r.stdout.startswith("OK:deny-ok"), f"deny-only read: {r.stdout}")
            dir_deny = os.path.join(base, "dir_deny")
            prep_dir(dir_deny)
            write_file(os.path.join(dir_deny, "f.txt"), "ok")
            win_deny(dir_deny, "S-1-1-0", "DE")
            limpar.append(("deny", dir_deny))
            r = run(["read", dir_deny, "f.txt", "100"])
            need(r.returncode == 0 and r.stdout.startswith("OK:ok"), f"deny-only pasta read: {r.stdout}")
            r = run(["start", dir_deny])
            need(r.returncode == 0 and "START_OK" in r.stdout, f"deny-only pasta start: {r.stdout}")
            stats.append("deny-only aceito (arquivo e pasta)")
            root_acl2 = os.path.join(base, "root_acl2")
            prep_dir(root_acl2)
            write_file(os.path.join(root_acl2, "f.txt"), "ok")
            win_grant(root_acl2, "S-1-1-0", "R", True)
            limpar.append(("sid", root_acl2, "S-1-1-0"))
            # escrita nova nao pode ser feita pelo codigo (pasta aberta); leitura tambem recusada
            refuse(["read", root_acl2, "f.txt", "100"], "unsafe_acl", "pasta com allow nao protegido (read)")
            acl_clear_third(root_acl2)
            limpar.pop()
        elif IS_MAC:
            mac_add_acl(fd, "everyone deny write")
            limpar.append(fd)
            need(mac_has_acl(mac_acl_text(fd)), "ACL deny nao apareceu no arquivo")
            r = run(["check-file", fd])
            need(r.returncode == 0 and r.stdout.startswith("OK"), f"deny-only check-file: {r.stdout}")
            r = run(["read", root_deny, "deny.txt", "100"])
            need(r.returncode == 0 and r.stdout.startswith("OK:deny-ok"), f"deny-only read: {r.stdout}")
            dir_deny = os.path.join(base, "dir_deny")
            prep_dir(dir_deny)
            write_file(os.path.join(dir_deny, "f.txt"), "ok")
            mac_add_acl(dir_deny, "everyone deny delete")
            limpar.append(dir_deny)
            need(mac_has_acl(mac_acl_text(dir_deny)), "ACL deny nao apareceu na pasta")
            r = run(["read", dir_deny, "f.txt", "100"])
            need(r.returncode == 0 and r.stdout.startswith("OK:ok"), f"deny-only pasta read: {r.stdout}")
            r = run(["start", dir_deny])
            need(r.returncode == 0 and "START_OK" in r.stdout, f"deny-only pasta start: {r.stdout}")
            stats.append("deny-only aceito (arquivo e pasta)")
        else:
            # Linux: ACL estendida que nao concede a terceiros e aceita
            r = linux_setfacl(["-m", "u:nobody:---", fd])
            need(r.returncode == 0, f"setfacl u:nobody:---: {r.stderr}")
            limpar.append(fd)
            r = run(["check-file", fd])
            need(r.returncode == 0 and r.stdout.startswith("OK"), f"ACL nomeada sem permissao: {r.stdout}")
            r = run(["read", root_deny, "deny.txt", "100"])
            need(r.returncode == 0 and r.stdout.startswith("OK:deny-ok"), f"ACL nomeada sem permissao (read): {r.stdout}")
            linux_acl_clear(fd)
            r = linux_setfacl(["-m", "u::rw-,g::---,o::---", fd])
            need(r.returncode == 0, f"setfacl minima: {r.stderr}")
            r = run(["check-file", fd])
            need(r.returncode == 0 and r.stdout.startswith("OK"), f"ACL minima: {r.stdout}")
            stats.append("ACL POSIX sem acesso a terceiros aceita")

        # 6b. sonda de errno das ACL (macOS: ENOENT != EBADF; Linux: ENODATA != EBADF)
        if IS_MAC or IS_LINUX:
            root_errno = os.path.join(base, "root_errno")
            prep_dir(root_errno)
            noacl = os.path.join(root_errno, "sem_acl.txt")
            write_file(noacl, "x")
            r_eno = run(["acl-errno", noacl])
            r_ebadf = run(["acl-errno", "bad"])
            if IS_MAC:
                need(r_eno.returncode == 0 and "ACL_ERRNO has=false eno=2" in r_eno.stdout, f"acl-errno ENOENT: {r_eno.stdout!r}")
                need(r_ebadf.returncode == 0 and "ACL_ERRNO has=false eno=9" in r_ebadf.stdout, f"acl-errno EBADF: {r_ebadf.stdout!r}")
                stats.append("errno ENOENT=2 != EBADF=9")
            else:
                acl_allow_read_third(noacl)
                limpar.append(noacl)
                r_has = run(["acl-errno", noacl])
                acl_clear_third(noacl)
                need(r_eno.returncode == 0 and "ACL_ERRNO has=false eno=61" in r_eno.stdout, f"acl-errno ENODATA: {r_eno.stdout!r}")
                need(r_has.returncode == 0 and "ACL_ERRNO has=true" in r_has.stdout, f"acl-errno has: {r_has.stdout!r}")
                need(r_ebadf.returncode == 0 and "ACL_ERRNO has=false eno=9" in r_ebadf.stdout, f"acl-errno EBADF: {r_ebadf.stdout!r}")
                stats.append("errno ENODATA=61 != EBADF=9; ACL detectada")
        else:
            stats.append("sonda acl-errno nao se aplica no Windows (sem ACL estendida)")

        # 7. heranca
        root_her = os.path.join(base, "root_her")
        prep_dir(root_her)
        acl_allow_read_third(root_her, inherit=True)
        limpar.append(root_her)
        if IS_MAC:
            need("allow" in mac_acl_text(root_her), "ACL herdavel nao apareceu na pasta")
        if IS_LINUX:
            need("default:" in linux_acl_text(root_her), "default ACL nao apareceu na pasta")
        # a ACL padrao nao muda o modo da pasta: aqui so a leitura da ACL pode recusar
        refuse(["write", root_her, "final.txt", "dados"], "unsafe_acl", "heranca: pasta allow recusada no write", exato=True)
        need(not os.path.exists(os.path.join(root_her, "final.txt")), "arquivo final foi criado em pasta com allow")
        herdado = os.path.join(root_her, "herdado.txt")
        if IS_LINUX:
            # sem chmod depois: o chmod mascararia a ACL herdada (mask=---) e o arquivo deixaria de dar acesso
            with open(herdado, "w") as f:
                f.write("herdado")
        else:
            write_file(herdado, "herdado")
        if IS_WIN:
            need(win_ace_count(herdado) >= 4, "heranca nao ocorreu no arquivo")
            limpar.append(("sid", herdado, "S-1-1-0"))
        elif IS_MAC:
            txt = mac_acl_text(herdado)
            need("allow" in txt and "inherited" in txt, f"heranca nao ocorreu no arquivo: {txt}")
            limpar.append(herdado)
        else:
            txt = linux_acl_text(herdado)
            need("user:nobody" in txt or "user:65534" in txt, f"heranca nao ocorreu no arquivo: {txt}")
            limpar.append(herdado)
        refuse(["check-file", herdado], "unsafe_acl", "heranca: arquivo herdado recusado")
        acl_clear_third(herdado)
        acl_clear_third(root_her)
        limpar = [x for x in limpar if x != root_her]
        if IS_WIN:
            limpar = [x for x in limpar if x != ("sid", herdado, "S-1-1-0")]
        else:
            limpar = [x for x in limpar if x != herdado]
        r = run(["write", root_her, "final.txt", "dados"])
        need(r.returncode == 0 and r.stdout.startswith("OK"), f"write apos remover ACL: {r.stdout}")
        final = os.path.join(root_her, "final.txt")
        r = run(["check-file", final])
        need(r.returncode == 0 and r.stdout.startswith("OK"), f"final check-file: {r.stdout}")
        if IS_WIN:
            need(win_ace_count(final) == 3 and not win_has_traces(final), "arquivo final ficou com SID extra")
        remanescentes = [n for n in os.listdir(root_her) if n.startswith(".ponte-tmp-")]
        need(len(remanescentes) == 0, f"temporarios herdados: {remanescentes}")
        stats.append("heranca: pasta recusada; herdado recusado; final sem allow")

        # 8. 2000 verificacoes sem crescer handles nem memoria relevante
        root_st = os.path.join(base, "root_stress")
        prep_dir(root_st)
        ok_file = os.path.join(root_st, "ok.txt")
        write_file(ok_file, "ok")
        if IS_WIN:
            win_deny(ok_file, "S-1-1-0", "WD")
            limpar.append(("deny", ok_file))
        else:
            if IS_MAC:
                mac_add_acl(ok_file, "everyone deny write")
            else:
                linux_setfacl(["-m", "u:nobody:---", ok_file])
            limpar.append(ok_file)
        allow_st = os.path.join(base, "allow_stress.txt")
        write_file(allow_st, "x")
        acl_allow_read_third(allow_st)
        limpar.append(allow_st)
        rs = run(["acl-stress", root_st, "ok.txt", allow_st, "2000"], timeout=120)
        need(rs.returncode != 101, f"acl-stress trap: {rs.stderr}")
        need(rs.returncode == 0, f"acl-stress exit {rs.returncode}: {rs.stderr}")
        m = re.search(r"ACL_STRESS n=(\d+) fds_antes=(\d+) fds_depois=(\d+) rss_antes_kb=(\d+) rss_depois_kb=(\d+) erros=(\d+)", rs.stdout)
        need(m is not None, f"saida acl-stress: {rs.stdout!r}")
        n, fda, fdd, r0, r1, errs = map(int, m.groups())
        need(n == 2000 and errs == 0, f"stress n={n} erros={errs}")
        need(fda == fdd, f"handles/descritores cresceram: {fda} -> {fdd}")
        if not IS_WIN:
            cresceu = max(0, r1 - r0)
            need(cresceu <= 256, f"RSS cresceu {cresceu} kB (antes {r0}, depois {r1})")
        stats.append(f"stress n=2000 handles={fda}->{fdd} rss_kb={r0}->{r1}")
        acl_clear_third(allow_st)
        if IS_WIN:
            limpar = [x for x in limpar if x != ("deny", ok_file)]
            icacls(ok_file, "/remove:d", "*S-1-1-0")
        else:
            acl_clear_third(ok_file)

        # 9. Show sem segredo
        root_show = os.path.join(base, "root_show")
        prep_dir(root_show)
        segredo_show = "SEGREDO-SHOW-NAO-PODE-VAZAR-77"
        cshow = base_config(secret_path=False)
        cshow["channels"][0]["output"]["url"] = f"https://example.invalid/hook/{segredo_show}"
        cshow["channels"][1]["output"]["url"] = f"https://example.invalid/b/{segredo_show}?x={segredo_show}"
        cshow["channels"][2]["output"]["url"] = f"https://example.invalid/g/{segredo_show}"
        cshow["channels"][1]["input"]["url"] = f"https://example.invalid/inbox/{segredo_show}"
        write_file(os.path.join(root_show, "config.json"), json.dumps(cshow, ensure_ascii=False))
        r = run(["config-show", root_show])
        need(r.returncode != 101 and r.returncode == 0, f"config-show: rc={r.returncode} {r.stderr}")
        need(r.stdout.count("SHOW_CHANNEL") == 3 and "SHOW_INSTALL" in r.stdout and "SHOW_CONFIG" in r.stdout, f"show incompleto: {r.stdout!r}")
        need(segredo_show not in r.stdout and segredo_show not in r.stderr, f"Show vazou segredo: {r.stdout!r}")
        need("example.invalid" in r.stdout and "<oculto>" in r.stdout, f"Show nao redigiu: {r.stdout!r}")
        r2 = run(["config-display", root_show])
        need(r2.returncode == 0 and segredo_show not in r2.stdout + r2.stderr, "display vazou segredo no Show")
        stats.append("Show sem segredo (Channel/InputSpec/Config e display)")

        # 10. nomes especiais / acento / espaco / caminho longo
        if IS_WIN:
            root_nome = os.path.join(base, "raiz com açãó e espaço")
            prep_dir(root_nome)
            write_file(os.path.join(root_nome, "config com acentuação ç.txt"), "conteudo acentuado")
            r = run(["read", root_nome, "config com acentuação ç.txt", "1000"])
            need(r.returncode == 0 and r.stdout.startswith("OK:conteudo acentuado"), f"acento: {r.stdout} {r.stderr}")
            r = run(["write", root_nome, "novo arquivo çã.txt", "escrito"])
            need(r.returncode == 0 and r.stdout.startswith("OK"), f"write acento: {r.stdout}")
            # caminho longo > 260 caracteres
            longo = base
            for k in range(5):
                longo = os.path.join(longo, "segmento-longo-" + ("x" * 35) + f"-{k}")
                prep_dir(longo)
            need(len(longo) > 270, "caminho longo curto demais")
            r = run(["write", longo, "segredo longo.txt", "caminho longo ok"])
            need(r.returncode == 0 and r.stdout.startswith("OK"), f"write caminho longo: {r.stdout} {r.stderr}")
            r = run(["read", longo, "segredo longo.txt", "1000"])
            need(r.returncode == 0 and r.stdout.startswith("OK:caminho longo ok"), f"read caminho longo: {r.stdout} {r.stderr}")
            r = run(["check-file", os.path.join(longo, "segredo longo.txt")])
            need(r.returncode == 0 and r.stdout.startswith("OK"), f"check caminho longo: {r.stdout}")
            stats.append(f"acento/espaco/caminho longo ({len(longo)} chars) aceitos")
        else:
            root_nome = os.path.join(base, "raiz com açãó e espaço")
            os.makedirs(root_nome, exist_ok=True)
            os.chmod(root_nome, 0o700)
            write_file(os.path.join(root_nome, "config com acentuação ç.txt"), "conteudo acentuado", 0o600)
            r = run(["read", root_nome, "config com acentuação ç.txt", "1000"])
            need(r.returncode == 0 and r.stdout.startswith("OK:conteudo acentuado"), f"acento: {r.stdout} {r.stderr}")
            stats.append("acento/espaco aceitos")

        # limpeza explicita de ACLs e temporarios
        limpas = 0
        for item in limpar:
            if isinstance(item, tuple):
                if item[0] == "deny":
                    if IS_WIN:
                        icacls(item[1], "/remove:d", "*S-1-1-0")
                    elif IS_MAC:
                        mac_clear_acl(item[1])
                    else:
                        linux_acl_clear(item[1])
                else:
                    win_remove(item[1], item[2])
                limpas += 1
            else:
                if os.path.lexists(item):
                    acl_clear_third(item)
                    limpas += 1
        temps_p7 = []
        for dirpath, dirnames, filenames in os.walk(base):
            for nome in filenames:
                if nome.startswith(".ponte-tmp-"):
                    temps_p7.append(os.path.join(dirpath, nome))
        need(len(temps_p7) == 0, f"temporarios restantes: {temps_p7}")
        print("PARTE7 " + "; ".join(stats) + f"; acls_limpas={limpas}")
        print("PARTE 7 OK")
    finally:
        for item in limpar:
            try:
                if isinstance(item, tuple):
                    if item[0] == "deny":
                        if IS_WIN:
                            icacls(item[1], "/remove:d", "*S-1-1-0")
                        else:
                            mac_clear_acl(item[1])
                    elif IS_WIN:
                        win_remove(item[1], item[2])
                else:
                    acl_clear_third(item)
            except Exception:
                pass


PARTS = {"1": part1, "2": part2, "3": part3, "4": part4, "5": part5, "6": part6, "7": part7}


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in PARTS:
        print("uso: provas.py <1..7> <tmp>")
        return 2
    part = sys.argv[1]
    tmp = sys.argv[2]
    if IS_WIN:
        tmp = tmp.replace("\\", "/")
    try:
        PARTS[part](tmp)
        return 0
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"PARTE {part} FALHOU: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
