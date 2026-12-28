#!/usr/bin/env python3
"""Confere portas TCP em loopback (substitui lsof -sTCP:LISTEN no Windows).

Imprime 'PORTA <n> OCUPADA' ou 'PORTA <n> livre' e 'portas_ocupadas=N'.
Considera ocupada se a conexao a 127.0.0.1:<porta> e aceita; conexao recusada = livre
(TIME_WAIT nao conta como ocupada, como no lsof -sTCP:LISTEN).
"""
import select
import socket
import sys


def ocupada(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setblocking(False)
        rc = s.connect_ex(("127.0.0.1", port))
        if rc == 0:
            return True
        if rc not in (10035, 115):  # WSAEWOULDBLOCK / EINPROGRESS: conexao em andamento
            return False
        _, w, _ = select.select([], [s], [], 0.5)
        if not w:
            return False  # TIME_WAIT/sem resposta: nao ha listener (lsof -sTCP:LISTEN tambem nao lista)
        err = s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
        return err == 0
    except OSError:
        return False
    finally:
        s.close()


def main():
    ocupadas = 0
    for a in sys.argv[1:]:
        port = int(a)
        if ocupada(port):
            print(f"PORTA {port} OCUPADA")
            ocupadas += 1
        else:
            print(f"PORTA {port} livre")
    print(f"portas_ocupadas={ocupadas}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
