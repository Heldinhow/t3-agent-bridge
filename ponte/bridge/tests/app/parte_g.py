#!/usr/bin/env python3
"""Parte G: kill -9 em instantes aleatórios da renovação do token de operação, só no
processo da ponte (a CLI filha continua viva). Depois de cada queda o token salvo
tem de funcionar e toda sessão extra tem de aparecer como órfã."""
import argparse
import os
import random
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--t3iso", required=True)
    ap.add_argument("--port", type=int, default=49217)
    ap.add_argument("--segundos", type=float, default=35.0)
    ap.add_argument("--semente", type=int, default=0)
    a = ap.parse_args()
    os.umask(0o077)
    semente = a.semente or int(time.time())
    rnd = random.Random(semente)
    w = os.path.join(a.work, "g")
    logs = os.path.join(a.work, "logs")
    raiz, home, tmp = (os.path.join(w, x) for x in ("raiz", "home", "tmp"))
    for d in (home, tmp, logs):
        os.makedirs(d, exist_ok=True)
    c.preparar_pasta_privada(raiz, a.base)
    iso = os.path.join(w, "t3base")
    cli = c.criar_wrapper(os.path.join(w, "cli"), a.t3iso, iso)
    c.criar_config(raiz, a.port, cli)
    db = os.path.join(raiz, "ponte.sqlite")
    nome = "queda"
    args = c.args_base(raiz, home, iso, tmp, nome)
    cont = c.Contador("G")
    t3 = None
    try:
        t3 = c.iniciar_t3(a.t3iso, iso, a.port, os.path.join(logs, "g-t3.log"))
        cont.check("T3 isolado pronto", c.esperar_t3(a.port) and c.esperar_cli(a.t3iso, iso))
        c.rodar([a.base, "create", raiz])
        r = c.rodar([a.base, "issue-operate"] + args)
        cont.check("emissão inicial", "SAVE_OK" in r.stdout, c.texto(r))
        t = time.time()
        r = c.rodar([a.base, "renew-operate"] + args)
        dur = time.time() - t
        cont.check("renovação sem queda", "RENEW_OK" in r.stdout, c.texto(r))
        mortas = completas = trocou = com_orfa = ruins = 0
        # limite de espera limitado para manter quedas mesmo sob carga alta da máquina
        limite = min(dur * 1.1, 2.5)
        fim = time.time() + a.segundos
        tentativas = 0
        while time.time() < fim or tentativas < 12:
            tentativas += 1
            antes = c.sessao_arquivo_db(db).get("t3-operate")
            kw = {} if c.WIN else {"start_new_session": True}
            p = subprocess.Popen([a.base, "renew-operate"] + args, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, **kw)
            time.sleep(rnd.uniform(0, limite))
            if p.poll() is None:
                if c.WIN:
                    p.kill()  # TerminateProcess só no PID criado por esta prova
                else:
                    os.kill(p.pid, signal.SIGKILL)
                mortas += 1
            else:
                completas += 1
            p.wait()
            time.sleep(0.4)  # a CLI filha termina sozinha
            s = c.texto(c.rodar([a.base, "verify-stored"] + args))
            salva = c.sessao_arquivo_db(db).get("t3-operate")
            ativas = c.sessoes_ativas(a.t3iso, iso, nome)
            status, orfas = c.parse_orphans(s)
            bom = "operate_ws=ok" in s and status == "listed" and ativas is not None \
                and salva in ativas and set(orfas) == set(ativas) - {salva}
            trocou += salva != antes
            com_orfa += bool(orfas)
            if not bom:
                ruins += 1
                print("G_RUIM saida=%r salva=%s ativas=%s" % (s[-300:], salva, ativas), flush=True)
            for sid in orfas:
                c.revogar_sessao(a.t3iso, iso, sid)
            c.inventariar(a.work, db, "g")
        print(f"QUEDA_ALEATORIA semente={semente} duracao_normal={dur:.2f}s mortas={mortas} completas={completas} "
              f"token_trocado={trocou} com_orfa={com_orfa} ruins={ruins}", flush=True)
        cont.check("token salvo sempre funciona e órfãs sempre identificadas", mortas >= 10 and ruins == 0)
    finally:
        c.parar_t3(t3)
    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
