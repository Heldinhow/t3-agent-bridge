#!/usr/bin/env python3
"""Testes do callback TCP do login: conexoes mudas/lentas nao podem prender o processo.

Uso: python3 teste-conexao-muda.py ./login
Sai com codigo 1 se qualquer caso falhar. Usa servidor OAuth falso local em 127.0.0.1:49211.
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

PORT = 49211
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


def caso(nome,limite,n):
    with tempfile.TemporaryDirectory() as td:
        global BIN
        if os.name != "nt":
            import resource
            resource.setrlimit(resource.RLIMIT_NOFILE,(1024,resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
            w=os.path.join(td,"w.sh"); open(w,"w").write(f'#!/bin/sh\nulimit -n {limite}\nexec {os.path.abspath(sys.argv[1])} "$@"\n'); os.chmod(w,0o755); BIN=w
        else:
            BIN=sys.argv[1]
        f=os.path.join(td,"t.json"); p,port,url=start_login(f,8000)
        ab=[]
        for _ in range(n):
            s=socket.socket(); s.settimeout(.2)
            try: s.connect(("127.0.0.1",port)); ab.append(s)
            except OSError: s.close()
        cp,req=callback_request(url); t=time.time(); resp=b""; tent=0
        while time.time()-t<6 and b"200" not in resp:
            tent+=1
            try:
                s=socket.create_connection(("127.0.0.1",cp),timeout=3); s.sendall(req); resp=s.recv(200)
            except OSError as e: time.sleep(.2)
        el=time.time()-t; rc=finish(p,10); print(nome,"abertas",len(ab),"tentativas",tent,f"aceito em {el:.2f}s rc={rc} token={os.path.exists(f)}",resp[:20],flush=True)
        [s.close() for s in ab]
        ok = (b"200" in resp) and rc==0 and os.path.exists(f)
        if not ok:
            FAILURES.append(nome)
if os.name == "nt":
    caso("300 mudas, Windows sem RLIMIT_NOFILE (rodada 1)",0,300)
    caso("300 mudas, Windows sem RLIMIT_NOFILE (rodada 2)",0,300)
else:
    caso("300 mudas, limite 1024",1024,300)
    caso("300 mudas, limite 256",256,300)
if FAILURES:
    print("RESULTADO:", len(FAILURES), "FALHA(S)"); sys.exit(1)
print("RESULTADO: TODOS OS CASOS PASSARAM")
