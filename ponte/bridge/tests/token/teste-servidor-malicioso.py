import http.server,json,sys,subprocess,threading,os,time
B=sys.argv[1]
CASES=["issuer_externo","token_externo","token_outra_porta","prm_externo","authserver_externo","redirect_prm","gigante","json_ruim","sem_s256"]
class S(http.server.ThreadingHTTPServer):
    daemon_threads=True
def mk(case,port,hits):
    o=f"http://127.0.0.1:{port}"
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(s,*a):pass
        def send(s,c,b=b"",h={}):
            s.send_response(c)
            for k,v in h.items(): s.send_header(k,v)
            s.send_header("Content-Length",str(len(b))); s.end_headers()
            try: s.wfile.write(b)
            except OSError: pass
        def do_POST(s):
            hits.append("POST "+s.path); s.rfile.read(int(s.headers.get("Content-Length",0)))
            if s.path=="/mcp":
                u="http://evil.example" if case=="prm_externo" else o
                return s.send(401,b"",{"WWW-Authenticate":f'Bearer resource_metadata="{u}/.well-known/oauth-protected-resource/mcp"'})
            s.send(500)
        def do_GET(s):
            hits.append("GET "+s.path)
            if "protected-resource" in s.path:
                if case=="redirect_prm": return s.send(302,b"",{"Location":f"{o}/desviado"})
                if case=="gigante": return s.send(200,b"["+b" "*(80*1024*1024))
                if case=="json_ruim": return s.send(200,b"{nao json")
                a="http://evil.example" if case=="authserver_externo" else o
                return s.send(200,json.dumps(dict(resource=o+"/mcp",authorization_servers=[a],scopes_supported=["orchestration:read"],bearer_methods_supported=["header"])).encode())
            if "authorization-server" in s.path:
                m=dict(issuer=o,authorization_endpoint=o+"/oauth/mcp/authorize",token_endpoint=o+"/oauth/mcp/token",registration_endpoint=o+"/oauth/mcp/register",revocation_endpoint=o+"/oauth/mcp/revoke",response_types_supported=["code"],grant_types_supported=["authorization_code"],code_challenge_methods_supported=["S256"],token_endpoint_auth_methods_supported=["none"],authorization_response_iss_parameter_supported=True,scopes_supported=["orchestration:read"])
                if case=="issuer_externo": m["issuer"]="http://evil.example"
                if case=="token_externo": m["token_endpoint"]="http://evil.example/oauth/mcp/token"
                if case=="token_outra_porta": m["token_endpoint"]="http://127.0.0.1:1/oauth/mcp/token"
                if case=="sem_s256": m["code_challenge_methods_supported"]=["plain"]
                return s.send(200,json.dumps(m).encode())
            s.send(404)
    return H
def run(i,case):
    port=49212+i%6; hits=[]
    # no Linux a porta cai na faixa das conexoes de saida e pode estar ocupada por instantes
    for tentativa in range(100):
        try:
            srv=S(("127.0.0.1",port),mk(case,port,hits)); break
        except OSError:
            if tentativa == 99: raise
            time.sleep(0.05)
    threading.Thread(target=srv.serve_forever,daemon=True).start()
    f=f"{os.getcwd()}/falso-{case}.json"
    t=time.time()
    try:
        p=subprocess.run([B]+[a.replace("@B",f"http://127.0.0.1:{port}").replace("@F",f) for a in sys.argv[2:]],capture_output=True,text=True,timeout=25); rc=p.returncode; o=(p.stdout+p.stderr).strip()[-220:]
    except subprocess.TimeoutExpired as e: rc="TIMEOUT"; o=str(e.stdout)[-220:]
    print(case,"rc",rc,f"{time.time()-t:.1f}s","arquivo",os.path.exists(f),"hits",hits,"|",o.replace("\n"," / "),flush=True)
    srv.shutdown(); srv.server_close()
for i,c in enumerate(CASES): run(i,c)
