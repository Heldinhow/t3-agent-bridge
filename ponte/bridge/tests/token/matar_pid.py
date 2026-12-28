#!/usr/bin/env python3
"""Encerra somente os PIDs informados (Windows: TerminateProcess; POSIX: kill -9).

Usado pelo provar.sh para limpar arvores T3 cujo lider foi criado pelo proprio teste.
Nunca busca por nome. No Windows, o lider e o processo Python do t3iso-win.py, que segura
o Job Object com KILL_ON_JOB_CLOSE da arvore do servidor.
"""
import os
import sys

if sys.platform == "win32":
    import ctypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    for a in sys.argv[1:]:
        try:
            pid = int(a)
        except ValueError:
            continue
        if pid <= 0:
            continue
        h = k.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
        if h:
            k.TerminateProcess(h, 9)
            k.CloseHandle(h)
else:
    import signal
    for a in sys.argv[1:]:
        try:
            pid = int(a)
        except ValueError:
            continue
        if pid <= 0:
            continue
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
