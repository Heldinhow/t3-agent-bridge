#!/usr/bin/env python3
"""Simula o que o navegador faria contra o T3 isolado para aprovar um login MCP.

Nao imprime token, codigo de aprovacao, codigo de autorizacao, state nem a URL de retorno.
Uso:
  aprovar.py --t3iso PATH --base-dir DIR --base http://127.0.0.1:49200 \
             --authorize-url 'http://127.0.0.1:49200/oauth/mcp/authorize?...' \
             [--deny] [--wrong-state] [--repeat N]
"""
import argparse
import json
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request


def die(msg):
    print(f"aprovar: ERRO {msg}", flush=True)
    sys.exit(1)


def http(method, url, data=None, headers=None, opener=None):
    h = dict(headers or {})
    body = None
    if data is not None:
        if isinstance(data, (dict, list)):
            body = json.dumps(data).encode()
            h.setdefault("Content-Type", "application/json")
        elif isinstance(data, str):
            body = data.encode()
        else:
            body = data
    req = urllib.request.Request(url, body, h, method=method)
    try:
        with (opener or urllib.request.build_opener()).open(req, timeout=15) as r:
            return r.status, r.headers, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode("utf-8", "replace")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--t3iso", required=True)
    ap.add_argument("--base-dir", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--authorize-url", required=True)
    ap.add_argument("--deny", action="store_true")
    ap.add_argument("--wrong-state", action="store_true")
    ap.add_argument("--wrong-iss", action="store_true")
    ap.add_argument("--missing-code", action="store_true")
    ap.add_argument("--repeat", type=int, default=1)
    args = ap.parse_args()

    base = args.base.rstrip("/")
    u = urllib.parse.urlparse(args.authorize_url)
    q = urllib.parse.parse_qs(u.query, keep_blank_values=True)
    needed = ["response_type", "client_id", "redirect_uri", "code_challenge",
              "code_challenge_method", "state", "resource"]
    authorization = {}
    for k in needed:
        if k not in q or not q[k]:
            die(f"URL de autorizacao sem {k}")
        authorization[k] = q[k][0]

    # 1. Sessao de dono: a pagina de consentimento, quando nao ha cookie, usa
    #    um codigo de pareamento de uso unico (como `t3 auth pairing create`).
    cmd_t3 = [sys.executable, args.t3iso, args.base_dir] if args.t3iso.lower().endswith(".py") else [args.t3iso, args.base_dir]
    p = subprocess.run(
        cmd_t3 + ["auth", "pairing", "create", "--json"],
        capture_output=True, text=True, timeout=30,
    )
    if p.returncode != 0:
        die("t3 auth pairing create falhou")
    try:
        pairing = json.loads(p.stdout)["credential"]
    except Exception:
        die("resposta de pairing create sem credential")
    status, headers, body = http("POST", base + "/api/auth/browser-session",
                                 {"credential": pairing})
    if status != 200:
        die(f"browser-session status={status}")
    set_cookie = headers.get("Set-Cookie") or headers.get("set-cookie")
    if not set_cookie:
        die("browser-session sem Set-Cookie")
    cookie = set_cookie.split(";", 1)[0]
    cookie_name = cookie.split("=", 1)[0]
    try:
        sess = json.loads(body)
        perms = sess.get("permissions") or sess.get("scopes") or []
        has_write = "access:write" in perms
    except Exception:
        has_write = False
    print(f"aprovar: browser-session 200 cookie={cookie_name} access_write={str(has_write).lower()}", flush=True)

    # 2. O que o dialogo "Use T3 Code in another app (MCP)" faz para "Read only":
    #    pede ao servidor um codigo de aprovacao desse nivel (prefixo READ-).
    status, headers, body = http("POST", base + "/api/auth/pairing-token",
                                 {"access": "read-only"},
                                 {"Content-Type": "application/json", "Cookie": cookie})
    if status != 200:
        die(f"pairing-token status={status}")
    try:
        approval = json.loads(body)["credential"]
        access = json.loads(body).get("access")
    except Exception:
        die("pairing-token sem credential")
    prefix = approval.split("-", 1)[0]
    print(f"aprovar: codigo de aprovacao emitido access={access} prefixo={prefix} valor=oculto", flush=True)

    # 3. A pagina de consentimento carrega os detalhes (POST /oauth/mcp/approval).
    status, headers, body = http("POST", base + "/oauth/mcp/approval", authorization)
    if status != 200:
        detail = ""
        try:
            detail = json.loads(body).get("message", "")
        except Exception:
            pass
        die(f"approval status={status} mensagem={detail[:160]}")
    try:
        det = json.loads(body)
        print("aprovar: pagina de consentimento 200 clientName="
              f"{det.get('clientName')} redirectHost={det.get('redirectHost')} "
              f"environmentHost={det.get('environmentHost')}", flush=True)
    except Exception:
        print("aprovar: pagina de consentimento 200", flush=True)

    # 4. O formulario: clicar em "Aprovar Read only" (ou "Negar").
    if args.deny:
        decision = {"_tag": "deny"}
    else:
        decision = {"_tag": "pairing-code", "access": "read-only", "code": approval}
    status, headers, body = http("POST", base + "/oauth/mcp/decision",
                                 {"authorization": authorization, "decision": decision})
    if status != 200:
        detail = ""
        try:
            detail = json.loads(body).get("message", "")
        except Exception:
            pass
        die(f"decision status={status} mensagem={detail[:160]}")
    try:
        redirect_to = json.loads(body)["redirectTo"]
    except Exception:
        die("decision sem redirectTo")
    ru = urllib.parse.urlparse(redirect_to)
    rq = urllib.parse.parse_qs(ru.query, keep_blank_values=True)
    safe_keys = sorted(k for k in rq if k in ("state", "iss", "code", "error"))
    has_error = rq.get("error", [""])[0]
    print(f"aprovar: decision 200 redirect_host={ru.netloc} path={ru.path} "
          f"parametros={','.join(safe_keys)} error={has_error or 'nenhum'}", flush=True)

    if args.wrong_state:
        # Simula retorno adulterado: troca o state antes de navegar.
        rq["state"] = ["state-errado-simulado"]
        redirect_to = ru._replace(query=urllib.parse.urlencode(rq, doseq=True)).geturl()
        print("aprovar: state do retorno adulterado antes do callback", flush=True)
    if args.wrong_iss:
        rq["iss"] = ["http://127.0.0.1:1"]
        redirect_to = ru._replace(query=urllib.parse.urlencode(rq, doseq=True)).geturl()
        print("aprovar: iss do retorno adulterado antes do callback", flush=True)
    if args.missing_code:
        rq.pop("code", None)
        redirect_to = ru._replace(query=urllib.parse.urlencode(rq, doseq=True)).geturl()
        print("aprovar: code removido do retorno antes do callback", flush=True)

    # 5. O navegador segue o redirect para o servidor local do agente.
    for attempt in range(1, args.repeat + 1):
        try:
            status, headers, body = http("GET", redirect_to)
            snippet = body.strip().replace("\n", " ")[:80]
            print(f"aprovar: callback #{attempt} status={status} corpo={snippet}", flush=True)
        except Exception as e:
            print(f"aprovar: callback #{attempt} conexao recusada/erro={type(e).__name__}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
