#!/usr/bin/env python3
"""Parte C: prova 6 — T3 parado (Unreachable), iniciando (503 = ServerStarting) e reiniciado."""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prova", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--t3iso", required=True)
    ap.add_argument("--aprovar", required=True)
    ap.add_argument("--port", type=int, default=49202)
    a = ap.parse_args()

    cont = c.Contador("C")
    base_url = f"http://127.0.0.1:{a.port}"
    base_dir = os.path.join(a.work, "base-C")
    arm = os.path.join(a.work, "arm-C")
    logs = os.path.join(a.work, "logs")
    os.makedirs(logs, exist_ok=True)
    os.makedirs(arm, exist_ok=True)
    os.chmod(arm, 0o700)
    wrapper = c.criar_wrapper(os.path.join(arm, "cli-C"), a.t3iso, base_dir)
    mcp_path = os.path.join(arm, "armazem-mcp-read.json")
    op_path = os.path.join(arm, "armazem-t3-operate.json")
    t3 = None

    def verificar_ambos():
        vm, _ = c.verificar_arquivo(a.prova, mcp_path)
        vo, _ = c.verificar_arquivo(a.prova, op_path)
        return vm, vo

    try:
        t3 = c.iniciar_t3(a.t3iso, base_dir, a.port, os.path.join(logs, "t3-C-1.log"))
        cont.check("C: T3 pronto", c.esperar_t3(a.port))
        cont.check("C: CLI enxerga o T3", c.esperar_cli(a.t3iso, base_dir))

        log = os.path.join(logs, "C-login-mcp.out")
        rc, _, _, _ = c.executar_com_aprovacao(
            a.prova,
            ["login", "--base", base_url, "--out", mcp_path, "--inv-dir", arm, "--timeout-ms", "15000"],
            log, a.aprovar, a.t3iso, base_dir, base_url,
        )
        cont.check("C: login MCP rc=0", rc == 0)
        r = c.rodar_prova(a.prova, [
            "issue-operate", "--cli", wrapper, "--base", base_url,
            "--home", os.path.join(base_dir, "home"),
            "--t3-home", os.path.join(base_dir, "base"),
            "--tmp", os.path.join(base_dir, "tmp"),
            "--estado-dir", arm, "--inv-dir", arm,
        ])
        cont.check("C: issue_operate rc=0", r.returncode == 0, c.texto(r)[:160])
        vm, vo = verificar_ambos()
        cont.check("C: T3 rodando -> Accepted nos dois tokens", vm == "Accepted" and vo == "Accepted",
                   f"mcp={vm} op={vo}")

        # T3 parado
        c.parar_t3(t3)
        t3 = None
        cont.check("C: porta livre apos parar", c.esperar_porta_livre(a.port))
        vm, vo = verificar_ambos()
        cont.check("C: T3 parado -> Unreachable nos dois tokens",
                   vm == "Unreachable" and vo == "Unreachable", f"mcp={vm} op={vo}")
        print(f"SAIDA C parado: mcp={vm} op={vo}", flush=True)

        # reinício: observar ServerStarting (503) e depois Accepted.
        # No Windows o servidor fica pouco tempo em "iniciando"; duas threads sondam os dois
        # tokens em paralelo desde antes de a porta abrir, para nao perder a janela do 503.
        import threading
        t3 = c.iniciar_t3(a.t3iso, base_dir, a.port, os.path.join(logs, "t3-C-2.log"))
        seq_m = []
        seq_o = []
        vistos_m = set()
        vistos_o = set()
        fim = time.time() + 30.0
        trava = threading.Lock()

        def sondar(arq, vistos, seq):
            while time.time() < fim:
                v, _ = c.verificar_arquivo(a.prova, arq)
                with trava:
                    if not seq or seq[-1] != v:
                        seq.append(v)
                    vistos.add(v)
                if v == "Accepted":
                    break
                time.sleep(0.005)

        tm = threading.Thread(target=sondar, args=(mcp_path, vistos_m, seq_m))
        to = threading.Thread(target=sondar, args=(op_path, vistos_o, seq_o))
        tm.start(); to.start()
        tm.join(timeout=35); to.join(timeout=35)
        vm = seq_m[-1] if seq_m else "Unreachable"
        vo = seq_o[-1] if seq_o else "Unreachable"
        print(f"SAIDA C reinicio: mcp={'->'.join(seq_m)} op={'->'.join(seq_o)}", flush=True)
        cont.check("C: T3 iniciando -> ServerStarting (503) nos dois tokens",
                   "ServerStarting" in vistos_m and "ServerStarting" in vistos_o,
                   f"mcp={sorted(vistos_m)} op={sorted(vistos_o)}")
        cont.check("C: T3 reiniciado -> Accepted nos dois tokens (tokens persistem)",
                   vm == "Accepted" and vo == "Accepted", f"mcp={vm} op={vo}")
        vm, vo = verificar_ambos()
        cont.check("C: verificacao final Accepted", vm == "Accepted" and vo == "Accepted",
                   f"mcp={vm} op={vo}")
    finally:
        c.parar_t3(t3)
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
