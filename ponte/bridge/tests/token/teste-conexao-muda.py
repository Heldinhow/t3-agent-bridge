#!/usr/bin/env python3
"""Testes do callback TCP do login: conexoes mudas/lentas nao podem prender o processo.

Uso: python3 teste-conexao-muda.py ./login
Sai com codigo 1 se qualquer caso falhar. Usa servidor OAuth falso local em 127.0.0.1:49210.
"""
import http.server
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

PORT = 49210
ORIGIN = f"http://127.0.0.1:{PORT}"
BIN = sys.argv[1]
FAILURES = []


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, code, body=b"", headers=None):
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
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        if self.path == "/mcp":
            self.send(401, b"", {"WWW-Authenticate": f'Bearer resource_metadata="{ORIGIN}/.well-known/oauth-protected-resource/mcp"'})
        elif self.path == "/oauth/mcp/register":
            self.send(201, json.dumps({
                "client_id": "x", "client_name": "x", "redirect_uris": [],
                "grant_types": ["authorization_code"], "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            }).encode())
        elif self.path == "/oauth/mcp/token":
            self.send(200, json.dumps({
                "access_token": "token-de-teste-nao-secreto", "token_type": "Bearer",
                "expires_in": 2592000, "scope": "orchestration:read",
            }).encode())
        else:
            self.send(404)

    def do_GET(self):
        if "protected-resource" in self.path:
            data = {
                "resource": f"{ORIGIN}/mcp",
                "authorization_servers": [ORIGIN],
                "scopes_supported": ["orchestration:read"],
                "bearer_methods_supported": ["header"],
            }
        elif "authorization-server" in self.path:
            data = {
                "issuer": ORIGIN,
                "authorization_endpoint": f"{ORIGIN}/oauth/mcp/authorize",
                "token_endpoint": f"{ORIGIN}/oauth/mcp/token",
                "registration_endpoint": f"{ORIGIN}/oauth/mcp/register",
                "revocation_endpoint": f"{ORIGIN}/oauth/mcp/revoke",
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_method_supported": ["none"],
                "token_endpoint_auth_methods_supported": ["none"],
                "authorization_response_iss_parameter_supported": True,
                "scopes_supported": ["orchestration:read"],
            }
        else:
            self.send(404)
            return
        self.send(200, json.dumps(data).encode())


srv = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()


def fail(name, msg):
    FAILURES.append(f"{name}: {msg}")
    print(f"FALHOU {name}: {msg}", flush=True)


def start_login(outfile, timeout_ms):
    p = subprocess.Popen(
        [BIN, "login", "--base", ORIGIN, "--out", outfile, "--timeout-ms", str(timeout_ms)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    port = None
    url = None
    for line in p.stdout:
        m = re.search(r"listening 127\.0\.0\.1:(\d+)", line)
        if m:
            port = int(m.group(1))
        if line.startswith("AUTH_URL "):
            url = line.strip().split(" ", 1)[1]
            break
    return p, port, url


def finish(p, limit):
    try:
        rc = p.wait(limit)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        return "TIMEOUT"
    return rc


def wait_port_closed(port, limit=2.0):
    end = time.time() + limit
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                pass
        except OSError:
            return True
        time.sleep(0.05)
    return False


def callback_request(url):
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    redirect = q["redirect_uri"][0]
    state = q["state"][0]
    ru = urllib.parse.urlparse(redirect)
    cb_port = ru.port
    query = urllib.parse.urlencode({"code": "codigo-teste", "state": state, "iss": ORIGIN})
    req = (f"GET {ru.path}?{query} HTTP/1.1\r\nHost: 127.0.0.1:{cb_port}\r\n"
           f"Connection: close\r\n\r\n").encode()
    return cb_port, req


def send_callback(cb_port, req, read_reply=True):
    s = socket.create_connection(("127.0.0.1", cb_port), timeout=3)
    s.sendall(req)
    if read_reply:
        try:
            s.recv(4096)
        except OSError:
            pass
    return s


def check(name, cond, msg):
    if not cond:
        fail(name, msg)


def case_done(name, rc, elapsed, before):
    if len(FAILURES) == before:
        print(f"OK {name} rc={rc} elapsed={elapsed:.1f}s", flush=True)
    else:
        print(f"FALHOU {name} rc={rc} elapsed={elapsed:.1f}s", flush=True)


with tempfile.TemporaryDirectory() as td:
    # 1. sem conexao: timeout de 3 s
    name = "sem_conexao"
    before = len(FAILURES)
    out = os.path.join(td, "sem.json")
    t = time.time()
    p, port, url = start_login(out, 3000)
    rc = finish(p, 12)
    el = time.time() - t
    check(name, port is not None and url is not None, f"sem porta/url (rc={rc})")
    check(name, rc == 3, f"rc={rc} (esperado 3)")
    check(name, 2.5 <= el <= 5.0, f"elapsed={el:.1f}s")
    check(name, not os.path.exists(out), "gravou token")
    case_done(name, rc, el, before)

    # 2. conexao muda: prazo total de 3 s deve valer
    name = "conexao_muda"
    before = len(FAILURES)
    out = os.path.join(td, "muda.json")
    t = time.time()
    p, port, url = start_login(out, 3000)
    mute = socket.create_connection(("127.0.0.1", port), timeout=3)
    rc = finish(p, 12)
    el = time.time() - t
    mute.close()
    check(name, rc == 3, f"rc={rc} (esperado 3)")
    check(name, 2.5 <= el <= 5.0, f"elapsed={el:.1f}s")
    check(name, not os.path.exists(out), "gravou token")
    case_done(name, rc, el, before)

    # 3. conexao muda aberta antes + retorno legitimo em outra conexao -> LOGIN_OK
    name = "muda_mais_retorno_legitimo"
    before = len(FAILURES)
    out = os.path.join(td, "ok.json")
    t = time.time()
    p, port, url = start_login(out, 5000)
    mute = socket.create_connection(("127.0.0.1", port), timeout=3)
    time.sleep(0.2)
    cb_port, req = callback_request(url)
    legit = send_callback(cb_port, req)
    rc = finish(p, 12)
    out_text = p.stdout.read()
    legit.close()
    mute.close()
    el = time.time() - t
    check(name, rc == 0, f"rc={rc} (esperado 0)")
    check(name, el < 3.0, f"elapsed={el:.1f}s (retorno legitimo atrasou)")
    check(name, "LOGIN_OK scope=orchestration:read" in out_text, "sem LOGIN_OK")
    check(name, os.path.exists(out) and (os.name == "nt" or (os.stat(out).st_mode & 0o777) == 0o600), "token ausente ou modo != 0600")
    if os.path.exists(out):
        with open(out) as f:
            d = json.load(f)
        check(name, d.get("escopo") == "orchestration:read" and d.get("expira_em", 0) > d.get("emitido_em", 0), "token metadata invalido")
    case_done(name, rc, el, before)

    # 4. 20 conexoes mudas simultaneas: ainda expira em ~3 s
    name = "vinte_mudas"
    before = len(FAILURES)
    out = os.path.join(td, "vinte.json")
    t = time.time()
    p, port, url = start_login(out, 3000)
    socks = []
    for _i in range(20):
        socks.append(socket.create_connection(("127.0.0.1", port), timeout=3))
    rc = finish(p, 12)
    el = time.time() - t
    for s in socks:
        s.close()
    check(name, rc == 3, f"rc={rc} (esperado 3)")
    check(name, 2.5 <= el <= 5.0, f"elapsed={el:.1f}s")
    check(name, not os.path.exists(out), "gravou token")
    case_done(name, rc, el, before)

    # 5. cliente que envia 1 byte a cada 200 ms: nao prende alem do prazo
    name = "lento_1byte_200ms"
    before = len(FAILURES)
    out = os.path.join(td, "lento.json")
    t = time.time()
    p, port, url = start_login(out, 3000)
    slow = socket.create_connection(("127.0.0.1", port), timeout=3)
    stop = threading.Event()
    payload = ("GET /callback?state=invalido HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n").encode()

    def drip():
        for b in payload:
            if stop.is_set():
                return
            try:
                slow.send(bytes([b]))
            except OSError:
                return
            stop.wait(0.2)

    send_thread = threading.Thread(target=drip, daemon=True)
    send_thread.start()
    rc = finish(p, 12)
    el = time.time() - t
    stop.set()
    slow.close()
    check(name, rc == 3, f"rc={rc} (esperado 3)")
    check(name, 2.5 <= el <= 5.0, f"elapsed={el:.1f}s")
    check(name, not os.path.exists(out), "gravou token")
    case_done(name, rc, el, before)

srv.shutdown()
srv.server_close()
if FAILURES:
    print(f"RESULTADO: {len(FAILURES)} FALHA(S)")
    for f in FAILURES:
        print("  -", f)
    sys.exit(1)
print("RESULTADO: TODOS OS CASOS PASSARAM")
sys.exit(0)
