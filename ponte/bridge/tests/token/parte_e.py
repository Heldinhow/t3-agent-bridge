#!/usr/bin/env python3
"""Parte E: aviso controlado pelo chamador, prazos do executar_cli, validação do nome de sessão
e renew_mcp exigindo verify == Accepted (inclusive client_name do OAuth)."""
import argparse
import hashlib
import http.server
import json
import os
import secrets
import shlex
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comum as c
from comum import _win_path


class FakeMcpState:
    def __init__(self, origin, new_token, mcp_status):
        self.origin = origin
        self.new_token = new_token
        self.mcp_status = mcp_status
        self.revoked = []
        self.mcp_auth_seen = 0
        self.token_issued = 0
        self.client_names = []


def subir_fake_mcp(port, new_token, mcp_status):
    origin = f"http://127.0.0.1:{port}"
    state = FakeMcpState(origin, new_token, mcp_status)

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body=b"", headers=None):
            self.send_response(code)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(n) if n else b""
            if self.path == "/mcp":
                if not self.headers.get("Authorization"):
                    return self._send(401, b"{}", {
                        "WWW-Authenticate": f'Bearer resource_metadata="{origin}/.well-known/oauth-protected-resource/mcp"'
                    })
                state.mcp_auth_seen += 1
                if state.mcp_status == 401:
                    return self._send(401, b'{"error":"invalid_mcp_credential"}',
                                      {"WWW-Authenticate": 'Bearer error="invalid_token"'})
                return self._send(503, b'{"status":"starting"}')
            if self.path == "/oauth/mcp/register":
                try:
                    body = json.loads(raw.decode("utf-8", "replace"))
                    state.client_names.append(body.get("client_name"))
                except Exception:
                    state.client_names.append(None)
                return self._send(201, json.dumps({"client_id": "fake-client"}).encode())
            if self.path == "/oauth/mcp/token":
                state.token_issued += 1
                return self._send(200, json.dumps({
                    "access_token": state.new_token,
                    "token_type": "Bearer",
                    "expires_in": 2592000,
                    "scope": "orchestration:read",
                }).encode())
            if self.path == "/oauth/mcp/revoke":
                try:
                    form = urllib.parse.parse_qs(raw.decode("utf-8", "replace"))
                    tok = (form.get("token") or [""])[0]
                    if tok:
                        state.revoked.append(tok)
                except Exception:
                    pass
                return self._send(200, b"")
            return self._send(404, b"{}")

        def do_GET(self):
            if "protected-resource" in self.path:
                body = json.dumps({
                    "resource": f"{origin}/mcp",
                    "authorization_servers": [origin],
                    "scopes_supported": ["orchestration:read"],
                    "bearer_methods_supported": ["header"],
                }).encode()
                return self._send(200, body)
            if "authorization-server" in self.path:
                body = json.dumps({
                    "issuer": origin,
                    "authorization_endpoint": f"{origin}/oauth/mcp/authorize",
                    "token_endpoint": f"{origin}/oauth/mcp/token",
                    "registration_endpoint": f"{origin}/oauth/mcp/register",
                    "revocation_endpoint": f"{origin}/oauth/mcp/revoke",
                    "response_types_supported": ["code"],
                    "grant_types_supported": ["authorization_code"],
                    "code_challenge_methods_supported": ["S256"],
                    "token_endpoint_auth_method_supported": ["none"],
                    "token_endpoint_auth_methods_supported": ["none"],
                    "authorization_response_iss_parameter_supported": True,
                    "scopes_supported": ["orchestration:read"],
                }).encode()
                return self._send(200, body)
            return self._send(404, b"{}")

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, state


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prova", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--t3iso", required=True)
    ap.add_argument("--aprovar", required=True)
    ap.add_argument("--port", type=int, default=49206)
    a = ap.parse_args()

    cont = c.Contador("E")
    logs = os.path.join(a.work, "logs")
    os.makedirs(logs, exist_ok=True)

    # =================================================================
    # E2. login_mcp sem stdout: eventos/URL vao para camada do chamador
    # =================================================================
    t3b = None
    base_url = f"http://127.0.0.1:{a.port}"
    try:
        base_dir_b = os.path.join(a.work, "base-E2")
        arm_b = os.path.join(a.work, "arm-E2")
        os.makedirs(arm_b, exist_ok=True)
        os.chmod(arm_b, 0o700)
        t3b = c.iniciar_t3(a.t3iso, base_dir_b, a.port, os.path.join(logs, "t3-E2.log"))
        cont.check("E2: T3 isolado (porta 49206) pronto para login-captura", c.esperar_t3(a.port))
        cont.check("E2: CLI enxerga o T3", c.esperar_cli(a.t3iso, base_dir_b))
        eventos = os.path.join(logs, "E-eventos-login.txt")
        stdout_log = os.path.join(logs, "E-login-captura.stdout")
        out_mcp = os.path.join(arm_b, "armazem-mcp-read.json")
        logf = open(stdout_log, "w")
        p = c.abrir_processo(
            [a.prova, "login-captura", "--base", base_url, "--out", out_mcp,
             "--eventos", eventos, "--inv-dir", arm_b, "--timeout-ms", "15000",
             "--nome-sessao", "ponte-alfa"],
            stdout=logf, stderr=subprocess.STDOUT,
        )
        url = ""
        for _ in range(200):
            try:
                with open(eventos, errors="replace") as f:
                    for line in f:
                        if line.startswith("AUTH_URL "):
                            url = line.strip().split(" ", 1)[1]
                            break
            except OSError:
                pass
            if url:
                break
            time.sleep(0.05)
        cont.check("E2: camada do chamador recebeu AUTH_URL no arquivo de eventos", bool(url))
        if url:
            ap = c.rodar([c.PY, a.aprovar, "--t3iso", a.t3iso, "--base-dir", base_dir_b,
                          "--base", base_url, "--authorize-url", url], timeout=30)
            cont.check("E2: aprovacao do login-captura ok", ap.returncode == 0)
        try:
            rc = p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            c.matar_grupo(p)
            p.wait()
            rc = 124
        c.fechar_grupo(p)
        logf.close()
        stdout_txt = open(stdout_log, errors="replace").read()
        eventos_txt = open(eventos, errors="replace").read() if os.path.exists(eventos) else ""
        cont.check("E2: login-captura rc=0", rc == 0, f"rc={rc}")
        cont.check("E2: stdout do processo chamador nao tem AUTH_URL/LOGIN_OK (biblioteca nao escreve stdout)",
                   "AUTH_URL" not in stdout_txt and "LOGIN_OK" not in stdout_txt and "CAPTURA_CONCLUIDA" in stdout_txt,
                   stdout_txt[:120])
        cont.check("E2: eventos do chamador receberam URL e LOGIN_OK",
                   "AUTH_URL " in eventos_txt and "LOGIN_OK scope=orchestration:read" in eventos_txt)
        v, _ = c.verificar_arquivo(a.prova, out_mcp)
        cont.check("E2: token do login-captura funciona no /mcp", v == "Accepted", v)
    finally:
        c.parar_t3(t3b)
    cont.check("E2: porta 49206 livre", c.esperar_porta_livre(a.port))

    # =================================================================
    # E3. prazos do executar_cli (sem T3): stdout fechado, neto setsid, SIGTERM ignorado
    # =================================================================
    tdir = os.path.join(a.work, "timeout-E")
    arm_t = os.path.join(a.work, "arm-E-timeout")
    os.makedirs(tdir, exist_ok=True)
    os.makedirs(arm_t, exist_ok=True)
    os.chmod(arm_t, 0o700)
    base_fake = "http://127.0.0.1:49219"

    def rodar_timeout(nome, script):
        sp = c.criar_cli_script(os.path.join(tdir, nome), script)
        t0 = time.monotonic()
        r = c.rodar_prova(a.prova, ["issue-operate", "--cli", sp, "--base", base_fake,
                                    "--home", os.path.join(a.work, "h"), "--t3-home", os.path.join(a.work, "t"),
                                    "--tmp", os.path.join(a.work, "tmp"), "--prazo-ms", "1000",
                                    "--estado-dir", arm_t], timeout=20)
        return time.monotonic() - t0, r.returncode, c.texto(r)

    def pid_vivo(pid):
        return c.pid_vivo(pid)

    def pid_vivo_arq(path):
        vivo, _pid = c.pid_vivo_arquivo(path)
        return vivo

    def ler_pid(path):
        try:
            return int(open(path).read().strip())
        except Exception:
            return 0

    # (a) fecha stdout e continua viva
    pa = os.path.join(tdir, "pid-a")
    if os.path.exists(pa):
        os.remove(pa)
    el, rc, saida = rodar_timeout("a", f'{c.shell_pid_self(pa)}; exec 1>&-; sleep 30')
    pid_a = ler_pid(pa)
    time.sleep(0.2)
    cont.check("E3 a: CLI que fecha stdout e continua viva retorna em prazo+2s",
               rc == 1 and el <= 3.0 and "ISSUE_ERR" in saida, f"rc={rc} el={el:.2f}s")
    cont.check("E3 a: nenhum processo do grupo sobrou", pid_a > 0 and not pid_vivo_arq(pa), f"pid={pid_a}")

    # (b) neto em outro grupo/sessao segurando stdout aberto
    pb = os.path.join(tdir, "pid-b")
    nb = os.path.join(tdir, "pid-b-neto")
    for pth in (pb, nb):
        if os.path.exists(pth):
            os.remove(pth)
    py = shlex.quote(_win_path(c.PY) if c.WIN else sys.executable)
    if c.WIN:
        # Windows: nao existe setsid; o neto nasce com DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP
        # e, como todo descendente, continua no Job Object do processo da ponte.
        neto_code = "import subprocess,sys,time; p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'], creationflags=subprocess.DETACHED_PROCESS|subprocess.CREATE_NEW_PROCESS_GROUP, close_fds=False); open(sys.argv[1],'w').write(str(p.pid)); time.sleep(30)"
        script_b = (
            f'{c.shell_pid_self(pb)}\n'
            f'{py} -c "{neto_code}" "{nb}" &\n'
            "sleep 30\n"
        )
    else:
        script_b = (
            f'{c.shell_pid_self(pb)}\n'
            f'{py} -c \'import os,sys,time; os.setsid(); open(sys.argv[1],"w").write(str(os.getpid())); time.sleep(30)\' "{nb}" &\n'
            "sleep 30\n"
        )
    el, rc, saida = rodar_timeout("b", script_b)
    pid_b = ler_pid(pb)
    for _ in range(40):
        if ler_pid(nb) > 0:
            break
        time.sleep(0.05)
    pid_n = ler_pid(nb)
    time.sleep(0.2)
    cont.check("E3 b: neto setsid segurando stdout retorna em prazo+2s",
               rc == 1 and el <= 3.0 and "ISSUE_ERR" in saida, f"rc={rc} el={el:.2f}s")
    cont.check("E3 b: processo do grupo (shell pai) nao sobrou", pid_b > 0 and not pid_vivo_arq(pb), f"pid={pid_b}")
    if c.WIN:
        cont.check("E3 b: neto em outro grupo foi encerrado junto (Job Object)",
                   pid_n > 0 and not pid_vivo_arq(nb), f"neto={pid_n} vivo={pid_vivo_arq(nb)}")
    else:
        neto_vivo = pid_n > 0 and pid_vivo(pid_n)
        if neto_vivo:
            try:
                os.killpg(pid_n, signal.SIGKILL)
            except OSError:
                try:
                    os.kill(pid_n, signal.SIGKILL)
                except OSError:
                    pass
            for _ in range(20):
                if not pid_vivo(pid_n):
                    break
                time.sleep(0.05)
        cont.check("E3 b: neto em outra sessao foi encerrado no proprio teste",
                   pid_n > 0 and not pid_vivo(pid_n), f"neto={pid_n} vivo_antes={neto_vivo}")

    # (c) CLI que ignora SIGTERM
    pc = os.path.join(tdir, "pid-c")
    cc = os.path.join(tdir, "pid-c-filho")
    for pth in (pc, cc):
        if os.path.exists(pth):
            os.remove(pth)
    script_c = (
        "trap '' TERM\n"
        f'{c.shell_pid_self(pc)}\n'
        f'sleep 30 & {c.shell_pid_last(cc)}\n'
        "wait"
    )
    el, rc, saida = rodar_timeout("c", script_c)
    pid_c = ler_pid(pc)
    pid_f = ler_pid(cc)
    time.sleep(0.2)
    cont.check("E3 c: CLI que ignora SIGTERM retorna em prazo+2s",
               rc == 1 and el <= 3.0 and "ISSUE_ERR" in saida, f"rc={rc} el={el:.2f}s")
    cont.check("E3 c: CLI e filho do grupo mortos (SIGKILL)",
               pid_c > 0 and not pid_vivo_arq(pc) and pid_f > 0 and not pid_vivo_arq(cc),
               f"cli={pid_c} filho={pid_f}")

    # =================================================================
    # E4. validação do nome de sessão (formato [a-z0-9][a-z0-9-]{0,47})
    # =================================================================
    no_cli = os.path.join(tdir, "nao-existe.exe" if c.WIN else "nao-existe.sh")
    validos = ["a", "a0", "a" * 48]
    invalidos = ["", "Maiusculo", "a_b", "-inicio", "a" * 49, "a.b", "a b"]
    for nome in invalidos:
        r = c.rodar_prova(a.prova, ["issue-operate", "--cli", no_cli, "--base", base_fake,
                                    "--home", os.path.join(a.work, "h"), "--t3-home", os.path.join(a.work, "t"),
                                    "--tmp", os.path.join(a.work, "tmp"), "--prazo-ms", "1000",
                                    "--estado-dir", arm_t, "--nome-sessao", nome])
        cont.check(f"E4: nome invalido {nome!r} recusado com tipo=nome",
                   r.returncode == 1 and "tipo=nome" in c.texto(r), c.texto(r)[:120])
    for nome in validos:
        r = c.rodar_prova(a.prova, ["issue-operate", "--cli", no_cli, "--base", base_fake,
                                    "--home", os.path.join(a.work, "h"), "--t3-home", os.path.join(a.work, "t"),
                                    "--tmp", os.path.join(a.work, "tmp"), "--prazo-ms", "1000",
                                    "--estado-dir", arm_t, "--nome-sessao", nome])
        cont.check(f"E4: nome valido de {len(nome)} chars passa da validacao e tenta a CLI",
                   r.returncode == 1 and "tipo=spawn" in c.texto(r), c.texto(r)[:120])
    r = c.rodar_prova(a.prova, ["login-captura", "--base", base_fake,
                                "--out", os.path.join(arm_t, "x.json"),
                                "--eventos", os.path.join(tdir, "ev.txt"),
                                "--nome-sessao", "Invalido"])
    cont.check("E4: login_mcp tambem recusa nome invalido antes da rede",
               r.returncode != 0 and "tipo=nome" in c.texto(r), c.texto(r)[:120])

    # =================================================================
    # E5. renew_mcp exige verify == Accepted antes de salvar e usa client_name param
    # =================================================================
    for status_mcp, estado_esperado, port_fake, nome_s in (
            (401, "Rejected", 49218, "ponte-alfa"),
            (503, "ServerStarting", 49219, "ponte-beta")):
        origin = f"http://127.0.0.1:{port_fake}"
        old_tok = "antigo-" + secrets.token_urlsafe(32)
        new_tok = "novo-" + secrets.token_urlsafe(32)
        arm_m = os.path.join(a.work, f"arm-MCP-fake-{status_mcp}")
        os.makedirs(arm_m, exist_ok=True)
        os.chmod(arm_m, 0o700)
        old_path_m = os.path.join(arm_m, "armazem-mcp-read.json")
        c.criar_registro_simples(old_path_m, old_tok, origin, nome="mcp-read")
        c.anexar_segredo(arm_m, old_tok)
        c.anexar_segredo(arm_m, new_tok)
        sha_old = hashlib.sha256(open(old_path_m, "rb").read()).hexdigest()
        srv, st = subir_fake_mcp(port_fake, new_tok, status_mcp)
        try:
            log_path = os.path.join(logs, f"E5-mcp-{status_mcp}.out")
            logf = open(log_path, "w")
            p = c.abrir_processo(
                [a.prova, "renew-mcp", "--base", origin, "--estado-dir", arm_m,
                 "--timeout-ms", "15000", "--nome-sessao", nome_s],
                stdout=logf, stderr=subprocess.STDOUT,
            )
            url_m = ""
            for _ in range(200):
                try:
                    with open(log_path, errors="replace") as f:
                        for line in f:
                            if line.startswith("AUTH_URL "):
                                url_m = line.strip().split(" ", 1)[1]
                                break
                except OSError:
                    pass
                if url_m:
                    break
                time.sleep(0.05)
            cont.check(f"E5 {status_mcp}: renew_mcp imprimiu AUTH_URL", bool(url_m))
            if url_m:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(url_m).query)
                redir = q["redirect_uri"][0]
                st_q = q["state"][0]
                ru = urllib.parse.urlparse(redir)
                qs = urllib.parse.urlencode({"code": "fake-code", "state": st_q, "iss": origin})
                try:
                    urllib.request.urlopen(f"http://{ru.netloc}{ru.path}?{qs}", timeout=10).read()
                except Exception:
                    pass
            try:
                rc_m = p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                c.matar_grupo(p)
                p.wait()
                rc_m = 124
            c.fechar_grupo(p)
            logf.close()
            txt = open(log_path, errors="replace").read()
            print(f"SAIDA E5 {status_mcp}: {txt.strip().splitlines()[-1] if txt.strip() else ''}", flush=True)
            cont.check(f"E5 {status_mcp}: verify != Accepted impede salvar, mantem antigo e revoga novo",
                       rc_m == 1 and "tipo=teste_novo" in txt and estado_esperado in txt
                       and "token antigo mantido" in txt and "credencial nova revogada" in txt,
                       txt[-200:])
            cont.check(f"E5 {status_mcp}: arquivo antigo intacto", hashlib.sha256(open(old_path_m, "rb").read()).hexdigest() == sha_old)
            cont.check(f"E5 {status_mcp}: houve chamada de verify /mcp com token", st.mcp_auth_seen >= 1)
            cont.check(f"E5 {status_mcp}: credencial nova revogada por POST /oauth/mcp/revoke", st.revoked == [new_tok])
            cont.check(f"E5 {status_mcp}: client_name do OAuth veio de nome_sessao",
                       st.client_names == [nome_s], str(st.client_names))
            cont.check(f"E5 {status_mcp}: nenhum token apareceu na saida",
                       old_tok not in txt and new_tok not in txt)
        finally:
            srv.shutdown()
            srv.server_close()

    return cont.fim()


if __name__ == "__main__":
    sys.exit(main())
