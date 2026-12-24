"""Signing in to an MCP server (mcp_oauth.py) against a small server that checks what a real one checks."""
import os, sys, json, time, base64, hashlib, secrets, shutil, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs, parse_qsl
sys.path[:0] = ["stubs", "."]
D = os.path.abspath("d62"); shutil.rmtree(D, ignore_errors=True); os.makedirs(D)
os.environ.update(DAEMON_CONFIG=D + "/c.yaml", DAEMON_ENV=D + "/.env", DAEMON_CHATS=D + "/chats", DAEMON_MEMORY=D + "/m.json", DAEMON_REMINDERS=D + "/r.json",
                  DAEMON_CALENDAR=D + "/cal.json", DAEMON_TRIGGERS=D + "/t.json", DAEMON_JOBS=D + "/j.json")
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
LOG, S = [], {"codes": {}, "access": {}, "refresh": {}, "life": 3600, "register": True, "issuer": None, "pkce": ["S256"], "iss": True, "grant_error": None, "need": None, "doc": False}
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def out(self, code, d, **h):
        b = json.dumps(d).encode(); self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b)))
        for k, v in h.items(): self.send_header(k.replace("_", "-"), v)
        self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        p = urlsplit(self.path).path; LOG.append("GET " + p)
        if p == "/.well-known/oauth-protected-resource/mcp": return self.out(200, {"resource": B + "/mcp", "authorization_servers": [B + "/tenant"], "scopes_supported": ["a", "b"]})
        if p == "/.well-known/openid-configuration/tenant":
            return self.out(200, {"issuer": S["issuer"] or B + "/tenant", "authorization_endpoint": B + "/authorize?x=1", "token_endpoint": B + "/token", "revocation_endpoint": B + "/revoke",
                                  "code_challenge_methods_supported": S["pkce"], "authorization_response_iss_parameter_supported": S["iss"], "scopes_supported": ["a", "offline_access"],
                                  "token_endpoint_auth_methods_supported": ["none"], "client_id_metadata_document_supported": S["doc"], **({"registration_endpoint": B + "/register"} if S["register"] else {})})
        self.out(404, {})
    def do_POST(self):
        p, body = self.path, self.rfile.read(int(self.headers.get("Content-Length") or 0)); LOG.append("POST " + p)
        if p == "/register": S["reg"] = json.loads(body); return self.out(201, {"client_id": "c-" + secrets.token_hex(3), "token_endpoint_auth_method": "none"})
        if p == "/token":
            f = dict(parse_qsl(body.decode())); S["form"] = f
            if f["grant_type"] == "authorization_code":
                want = S["codes"].pop(f["code"], None)
                if not want or base64.urlsafe_b64encode(hashlib.sha256(f["code_verifier"].encode()).digest()).decode().rstrip("=") != want: return self.out(400, {"error": "invalid_grant"})
            elif S["grant_error"] or not S["refresh"].pop(f["refresh_token"], None): return self.out(400, {"error": S["grant_error"] or "invalid_grant"})
            a, r = "acc-" + secrets.token_hex(4), "ref-" + secrets.token_hex(4); S["access"][a] = 1; S["refresh"][r] = 1; S["last"] = a
            return self.out(200, {"access_token": a, "refresh_token": r, "token_type": "Bearer", "expires_in": S["life"], "scope": f.get("scope", "a b")})
        if p == "/revoke": S["access"].clear(); return self.out(200, {})
        tok = (self.headers.get("Authorization") or "")[7:]; S.setdefault("seen", []).append(tok)
        if tok not in S["access"]: return self.out(401, {}, WWW_Authenticate='Basic realm="x", Bearer error="invalid_token", resource_metadata="' + B + '/.well-known/oauth-protected-resource/mcp"' + (', scope="a"' if S.get("scope") else ""))
        m = json.loads(body)
        if m["method"] == "tools/call" and S["need"]: return self.out(403, {}, WWW_Authenticate=f'Bearer error="insufficient_scope", scope="{S["need"]}"')
        res = {"server/discover": {"supportedVersions": ["2026-07-28"]}, "tools/list": {"tools": [{"name": "hi", "inputSchema": {"type": "object"}}]},
               "tools/call": {"content": [{"type": "text", "text": "hello"}]}}[m["method"]]
        self.out(200, {"jsonrpc": "2.0", "id": m["id"], "result": res})
srv = ThreadingHTTPServer(("127.0.0.1", 0), H); B = f"http://127.0.0.1:{srv.server_port}"; threading.Thread(target=srv.serve_forever, daemon=True).start()

import server, mcp_client, mcp_oauth as O, model_config as mc, phone_bridge
from fastapi.testclient import TestClient
c = TestClient(server.app, base_url="https://daemon.test")
ok(O.parse_challenge('Basic realm="x", Bearer resource_metadata="https://a/b", scope="r w", error=foo') == {"resource_metadata": "https://a/b", "scope": "r w", "error": "foo"} and O.parse_challenge("Basic a=b") == {}, "header")
ok(O._covers("https://A.com", "https://a.com/mcp") and O._covers("https://a.com/mcp/", "https://a.com/mcp") and not O._covers("https://a.com/mc", "https://a.com/mcp") and not O._covers("https://b.com", "https://a.com/mcp"), "covers")
c.post("/api/mcp/servers", json={"name": "s1", "url": B + "/mcp"})
def st(): return c.get("/api/mcp").json()["servers"][0]
def wait(f):
    end = time.time() + 5
    while time.time() < end:
        if f(): return True
        time.sleep(0.05)
ok(wait(lambda: st()["state"] == "error"), st()); ok(st()["login"] and not st()["signed_in"], st())
def login(**kw): return c.post("/api/mcp/servers/s1/login", json={"origin": "https://daemon.test", **kw})
def page(url):
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}; code = secrets.token_hex(8); S["codes"][code] = q["code_challenge"]; return q, code
def back(**p): return c.get("/oauth/mcp/callback", params=p)
ok(login(origin="https://evil.example").status_code == 400, "only this address")
S["pkce"] = ["plain"]; ok("PKCE" in login().json()["detail"], "no PKCE"); S["pkce"] = ["S256"]
S["issuer"] = "https://honest.example"; ok("calls itself" in login().json()["detail"], "another issuer"); S["issuer"] = None
q, code = page(login().json()["url"])
ok(S["reg"]["application_type"] == "web" and S["reg"]["redirect_uris"] == ["https://daemon.test/oauth/mcp/callback"], S["reg"])
ok(q["x"] == "1" and q["resource"] == B + "/mcp" and q["scope"] == "a b offline_access" and q["code_challenge_method"] == "S256", q)
for bad in ({"state": "nope", "code": code, "iss": B + "/tenant"}, ): ok(back(**bad).status_code == 400, bad)
for bad in ({"iss": "https://honest.example"}, {}):                    # a wrong issuer, or none although the service promises one
    q, code = page(login().json()["url"]); r = back(state=q["state"], code=code, **bad); ok(r.status_code == 400 and code in S["codes"], (bad, r.text[-200:]))
q, code = page(login().json()["url"]); r = back(state=q["state"], error="access_denied", error_description="<b>no</b>", iss=B + "/tenant"); ok("&lt;b&gt;no" in r.text, "escaped")
n = LOG.count("POST /register"); q, code = page(login().json()["url"]); ok(LOG.count("POST /register") == n == 1, "registers once")
r = back(state=q["state"], code=code, iss=B + "/tenant"); ok(r.status_code == 200 and "Signed in to s1" in r.text, r.text[-300:])
ok(back(state=q["state"], code=code, iss=B + "/tenant").status_code == 400, "only once")
ok(st()["state"] == "ready" and st()["signed_in"] and not st()["login"], st())
env = open(D + "/.env").read(); ok("DAEMON_MCP_S1_OAUTH=" in env and S["last"] not in env and "acc-" not in open(D + "/c.yaml").read(), "only in .env")
fn = mcp_client.tool_fns()[0]; ok(fn() == "hello" and S["seen"][-1] == S["last"], "used")
# the server refuses the token early: renewed, tried again, the new pair is kept
old = S["last"]; S["access"].clear(); ok(fn() == "hello" and S["last"] != old and S["form"]["grant_type"] == "refresh_token" and S["form"]["resource"] == B + "/mcp", S["form"])
# many calls at once renew once
S["access"].clear(); k = LOG.count("POST /token"); out = []; ts = [threading.Thread(target=lambda: out.append(fn())) for _ in range(6)]; [t.start() for t in ts]; [t.join() for t in ts]
ok(out == ["hello"] * 6 and LOG.count("POST /token") == k + 1, (out, LOG.count("POST /token") - k))
# more rights needed
S["need"] = "c"
try: fn(); ok(False, "should fail")
except mcp_client.McpError as e: ok("Sign in" in str(e), e)
ok(st()["login"] and st()["signed_in"], st()); q, code = page(login().json()["url"]); ok(set(q["scope"].split()) == {"a", "b", "c", "offline_access"}, q["scope"]); S["need"] = None
# another address never gets the token
ok(O.token("s1", "https://other.example/mcp") == "" and O.stored("s1", B + "/mcp")["access"], "bound to its address")
# the sign-in service is down: the sign-in stays. It says no: sign in again
S["access"].clear(); S["grant_error"] = "server_error"
try: fn(); ok(False, "fails")
except mcp_client.McpError: pass
ok(O.stored("s1", B + "/mcp").get("refresh"), "kept"); S["grant_error"] = "invalid_grant"
try: fn(); ok(False, "fails")
except mcp_client.McpError: pass
ok(not O.signed_in("s1", B + "/mcp") and O.stored("s1", B + "/mcp")["client"]["id"] and st()["login"], "signed out, the client id stays"); S["grant_error"] = None
# a public description instead of registering
S["register"] = False
O._store("s1", None); ok("callback address" in login().json()["need_client"], "a client id is needed")
q, code = page(login(client_id="mine", client_secret="x").json()["url"]); ok(q["client_id"] == "mine", q)
S["doc"] = True; mc.phone_cfg.update(enabled=True, public_url="https://me.ts.net:8443")
S["register"] = True; q, code = page(login().json()["url"]); ok(q["client_id"].startswith("c-"), "registering goes first"); S["register"] = False
q, code = page(login().json()["url"]); ok(q["client_id"] == "https://me.ts.net:8443/mcp-client.json", q["client_id"])
d = TestClient(phone_bridge.app).get("/mcp-client.json").json(); ok(d["client_id"] == q["client_id"] and "https://daemon.test/oauth/mcp/callback" in d["redirect_uris"], d)
mc.phone_cfg.update(enabled=False); ok(TestClient(phone_bridge.app).get("/mcp-client.json").status_code == 404, "not public")
r = back(state=q["state"], code=code, iss=B + "/tenant"); ok(r.status_code == 200, r.text[-200:])
# the PIN lock does not get in the way of coming back, but of everything else
import auth
auth.set_pin("1234"); ok(back(state="x").status_code == 400 and login().status_code == 401, "callback is open, the rest is not"); auth.disable()
c.delete("/api/mcp/servers/s1"); ok("POST /revoke" in LOG and "OAUTH" not in open(D + "/.env").read(), "deleted: revoked and gone")
print("ALL OK"); os._exit(0)
