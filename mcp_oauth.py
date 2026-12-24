"""Signing in to MCP servers with OAuth in the browser (Settings > MCP > Sign in), for servers that take no fixed token.

How it goes (MCP authorization 2026-07-28, also works with the older servers):
  1. the server refuses a request (401) and says where its sign-in service is
  2. Daemon registers itself there: with the client id you typed in, or by dynamic registration, or with a public description of
     itself (/mcp-client.json on the phone app's public address, when there is one)
  3. your browser goes to the sign-in page and comes back to /oauth/mcp/callback with a code, which Daemon swaps for tokens
Tokens are renewed by themselves. They are kept in .env (DAEMON_MCP_<NAME>_OAUTH, one line per server), belong to one
address and one sign-in service, and are never sent anywhere else.
"""
import base64
import hashlib
import json
import re
import secrets
import threading
import time
from urllib.parse import urlencode, urljoin, urlsplit

import model_config

PENDING_SECONDS = 600
MAX_DOC = 300_000
CALLBACK = "/oauth/mcp/callback"
_pending = {}                                # state -> the sign-in that is going on
_redirects = []                              # addresses the browser comes back to (for the public description)
_lock = threading.RLock()
_registered = {}                             # (sign-in service, callback) -> client, until the first sign-in works
_locks = {}                                  # server name -> lock for renewing its token


class OAuthError(Exception):
    pass


class NeedClient(OAuthError):
    """The sign-in service does not let Daemon register itself: the user has to give a client id."""


# ───────────────────────── storage ─────────────────────────
def _var(name):
    return "DAEMON_MCP_" + re.sub(r"[^A-Z0-9]", "_", name.upper()) + "_OAUTH"


def stored(name, url):
    """What is saved for this server, or {}. Saved for another address counts as nothing."""
    import os
    try:
        d = json.loads(base64.urlsafe_b64decode(os.environ.get(_var(name), "")))
    except ValueError:
        return {}
    return d if isinstance(d, dict) and d.get("url") == url else {}


def _store(name, d):
    model_config.write_env(_var(name), base64.urlsafe_b64encode(json.dumps(d, separators=(",", ":")).encode()).decode() if d else None)


def forget(name):
    _store(name, None)


def signed_in(name, url):
    return bool(stored(name, url).get("access"))


# ───────────────────────── web requests ─────────────────────────
def _local(host):
    return host in ("localhost", "127.0.0.1", "::1")


def _safe(url, what):
    u = urlsplit(str(url or ""))
    if u.scheme != "https" and not (u.scheme == "http" and _local(u.hostname or "")) or not u.hostname or u.username:
        raise OAuthError(f"{what}: this is not a safe https address")
    return str(url)


def _http(method, url, **kw):
    """One request without following redirects. -> (status, headers, JSON or None)"""
    import requests
    try:
        with requests.request(method, url, timeout=(10, 20), allow_redirects=False, stream=True,
                              headers={"Accept": "application/json", "User-Agent": "daemon/1.0", **kw.pop("headers", {})}, **kw) as r:
            body = b""
            for chunk in r.iter_content(16384):
                body += chunk
                if len(body) > MAX_DOC:
                    raise OAuthError("an answer of the sign-in service is too large")
            status, headers = r.status_code, r.headers
    except requests.RequestException as e:
        raise OAuthError(f"cannot reach {urlsplit(url).hostname} ({type(e).__name__})") from None
    try:
        d = json.loads(body)
    except ValueError:
        d = None
    return status, headers, d if isinstance(d, dict) else None


def _document(url, what):
    """A metadata document, or None. A redirect inside the same host is followed once."""
    status, headers, d = _http("GET", _safe(url, what))
    if status in (301, 302, 307, 308) and headers.get("location"):
        to = urljoin(url, headers["location"])
        if urlsplit(to).netloc == urlsplit(url).netloc:
            status, headers, d = _http("GET", _safe(to, what))
    return d if status == 200 else None


# ───────────────────────── finding the sign-in service ─────────────────────────
def parse_challenge(header):
    """WWW-Authenticate: Bearer a="b", c=d  ->  {"a": "b", "c": "d"} of the Bearer part."""
    m = re.search(r"(?:^|,)\s*bearer\s+(.*)", header or "", re.I | re.S)
    out = {}
    if m:
        for k, q, plain in re.findall(r'([A-Za-z_-]+)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^\s,"]+))', m.group(1)):
            out.setdefault(k.lower(), re.sub(r"\\(.)", r"\1", q) if q else plain)
    return out


def _canonical(url):
    u = urlsplit(url)
    return f"{u.scheme.lower()}://{u.netloc.lower()}{u.path.rstrip('/')}" + (f"?{u.query}" if u.query else "")


def _covers(resource, url):
    """Is `resource` this server, or the site it is on?"""
    a, b = urlsplit(_canonical(resource)), urlsplit(_canonical(url))
    return (a.scheme, a.netloc) == (b.scheme, b.netloc) and (b.path + "/").startswith(a.path.rstrip("/") + "/")


def discover(url, challenge):
    """-> {"issuer", "meta", "resource", "scopes"}"""
    u = urlsplit(url)
    root = f"{u.scheme}://{u.netloc}"
    tries = [challenge["resource_metadata"]] if challenge.get("resource_metadata") else \
        list(dict.fromkeys([f"{root}/.well-known/oauth-protected-resource{u.path.rstrip('/')}", f"{root}/.well-known/oauth-protected-resource"]))
    prm = next((d for d in (_document(t, "the description of the sign-in service") for t in tries) if d), None)
    resource, scopes = _canonical(url), None
    if prm:
        if prm.get("resource"):
            if not _covers(str(prm["resource"]), url):
                raise OAuthError("the server's description belongs to another address")
            resource = str(prm["resource"])
        issuers = prm.get("authorization_servers") or []
        if not issuers:
            raise OAuthError("the server does not say where to sign in")
        issuer, scopes = str(issuers[0]), prm.get("scopes_supported")
    else:
        issuer = root                        # servers from before mid-2025 are their own sign-in service
    i = urlsplit(_safe(issuer, "the sign-in service"))
    base, path = f"{i.scheme}://{i.netloc}", i.path.rstrip("/")
    places = [f"{base}/.well-known/oauth-authorization-server{path}", f"{base}/.well-known/openid-configuration{path}"] + \
        ([f"{base}{path}/.well-known/openid-configuration"] if path else [])
    wrong = ""
    for p in places:
        meta = _document(p, "the description of the sign-in service")
        if not meta or not meta.get("authorization_endpoint") or not meta.get("token_endpoint"):
            continue
        if meta.get("issuer") != issuer and not (prm is None and str(meta.get("issuer") or "").rstrip("/") == issuer):
            wrong = str(meta.get("issuer"))
            continue
        if "S256" not in (meta.get("code_challenge_methods_supported") or []):
            raise OAuthError("the sign-in service does not support PKCE, so signing in would not be safe")
        for k in ("authorization_endpoint", "token_endpoint", "registration_endpoint", "revocation_endpoint"):
            if meta.get(k):
                _safe(meta[k], "the " + k.replace("_", " "))
        return {"issuer": str(meta["issuer"]), "meta": meta, "resource": resource,
                "scopes": [str(s) for s in scopes] if isinstance(scopes, list) else None}
    raise OAuthError(f"the sign-in service calls itself {wrong[:100]}, not {issuer[:100]}" if wrong
                     else "no sign-in service found (this server may only take a token)")


# ───────────────────────── who we are ─────────────────────────
def public_doc_url():
    """Where the sign-in service can read about Daemon: the public app of the phone calls, when it runs. Else ""."""
    p = model_config.phone_cfg
    base = str(p.get("public_url") or "").strip().rstrip("/")
    return base + "/mcp-client.json" if p.get("enabled") and base.startswith("https://") else ""


def public_doc():
    with _lock:
        back = list(_redirects)
    home = str(model_config.notify.get("base_url") or "").rstrip("/")
    if home:
        back.append(home + CALLBACK)
    return {"client_id": public_doc_url(), "client_name": "Daemon", "redirect_uris": list(dict.fromkeys(back)),
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"], "token_endpoint_auth_method": "none"}


def _register(meta, redirect):
    host = urlsplit(redirect).hostname or ""
    body = {"client_name": "Daemon", "redirect_uris": [redirect], "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none", "application_type": "native" if _local(host) else "web"}
    methods = meta.get("token_endpoint_auth_methods_supported")
    if isinstance(methods, list) and methods and "none" not in methods:
        body["token_endpoint_auth_method"] = next((m for m in ("client_secret_post", "client_secret_basic") if m in methods), "none")
    status, _h, d = _http("POST", meta["registration_endpoint"], json=body)
    if status not in (200, 201) or not d or not d.get("client_id"):
        why = (d or {}).get("error_description") or (d or {}).get("error") or f"HTTP {status}"
        raise NeedClient(f"the sign-in service did not accept Daemon ({str(why)[:200]}). Register an app there yourself, with this "
                         f"callback address: {redirect} , and enter its client id")
    return {"id": str(d["client_id"]), "secret": str(d.get("client_secret") or ""), "how": "dynamic",
            "method": str(d.get("token_endpoint_auth_method") or body["token_endpoint_auth_method"]), "redirect": redirect}


def _client(name, old, found, redirect, typed):
    meta = found["meta"]
    methods = meta.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
    if typed and typed.get("id"):
        method = "none" if not typed.get("secret") else "client_secret_basic" if "client_secret_basic" in methods else "client_secret_post"
        return {"id": typed["id"], "secret": typed.get("secret") or "", "how": "typed", "method": method, "redirect": redirect}
    c = old.get("client") if old.get("issuer") == found["issuer"] else None          # a client id is only valid where it was made
    if c and (c["how"] == "typed" or (c["how"] == "dynamic" and c["redirect"] == redirect)):
        return {**c, "redirect": redirect}
    # The protocol prefers the public description, but the service has to be able to load it from this computer's address
    # and a refusal is only shown to you, in the browser. Registering tells us at once whether it worked: that goes first.
    doc, refused = public_doc_url() if meta.get("client_id_metadata_document_supported") else "", None
    if meta.get("registration_endpoint"):
        key = (found["issuer"], redirect)
        try:
            if key not in _registered:
                _registered[key] = _register(meta, redirect)
            return _registered[key]
        except OAuthError as e:
            refused = e
    if doc:
        return {"id": doc, "secret": "", "how": "document", "method": "none", "redirect": redirect}
    if refused:
        raise refused
    raise NeedClient(f"the sign-in service does not let Daemon register itself. Make an app (OAuth client) there, with this "
                     f"callback address: {redirect} , and enter its client id")


# ───────────────────────── signing in ─────────────────────────
def begin(name, url, origin, challenge, typed=None):
    """-> the address of the sign-in page. challenge: from the server's 401 (parse_challenge)."""
    _safe(url, "the server")
    redirect = _safe(origin.rstrip("/"), "to sign in, open Daemon over https (for example with Tailscale)") + CALLBACK
    with _lock:
        if redirect not in _redirects:
            _redirects.append(redirect)
            del _redirects[:-5]
    found = discover(url, challenge)
    old = stored(name, url)
    client = _client(name, old, found, redirect, typed)
    # what was granted before is asked for again, so a new sign-in never loses rights
    asked = str(challenge.get("scope") or "").split() or list(found["scopes"] or [])
    before = str(old.get("scope") or "").split() if old.get("issuer") == found["issuer"] else []
    scopes = list(dict.fromkeys(before + asked))
    if "offline_access" in (found["meta"].get("scopes_supported") or []) and "offline_access" not in scopes:
        scopes.append("offline_access")
    verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
    q = {"response_type": "code", "client_id": client["id"], "redirect_uri": redirect, "state": state,
         "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="),
         "code_challenge_method": "S256", "resource": found["resource"], **({"scope": " ".join(scopes)} if scopes else {})}
    with _lock:
        for s in [s for s, p in _pending.items() if time.time() - p["at"] > PENDING_SECONDS or p["name"] == name]:
            del _pending[s]
        _pending[state] = {"name": name, "url": url, "at": time.time(), "verifier": verifier, "client": client, "scope": " ".join(scopes), **found}
    page = found["meta"]["authorization_endpoint"]
    return page + ("&" if "?" in page else "?") + urlencode(q)


def finish(params):
    """The browser came back. -> the server's name. Raises OAuthError."""
    with _lock:
        p = _pending.pop(str(params.get("state") or ""), None)
    if not p or time.time() - p["at"] > PENDING_SECONDS:
        raise OAuthError("this sign-in is not known or took too long: start it again in Settings > MCP")
    iss = params.get("iss")
    if (iss is not None and iss != p["issuer"]) or (iss is None and p["meta"].get("authorization_response_iss_parameter_supported") is True):
        raise OAuthError("the answer came from another sign-in service: nothing was accepted")
    if params.get("error"):
        raise OAuthError("not signed in: " + str(params.get("error_description") or params["error"])[:200])
    if not params.get("code"):
        raise OAuthError("the sign-in service sent no code")
    conf = model_config.mcp["servers"].get(p["name"]) or {}
    if conf.get("url") != p["url"]:
        raise OAuthError("the server was changed or deleted meanwhile")
    rec = {"url": p["url"], "issuer": p["issuer"], "client": p["client"], "resource": p["resource"], "scope": p["scope"],
           "token_endpoint": p["meta"]["token_endpoint"], "revocation_endpoint": p["meta"].get("revocation_endpoint") or ""}
    try:
        rec = _ask_token(rec, {"grant_type": "authorization_code", "code": params["code"], "redirect_uri": p["client"]["redirect"],
                               "code_verifier": p["verifier"]})
    finally:
        _registered.pop((p["issuer"], p["client"]["redirect"]), None)      # saved with the sign-in now, or not good
    _store(p["name"], rec)
    print(f"[mcp] {p['name']}: signed in at {p['issuer']}")
    return p["name"]


class _Refused(OAuthError):
    """invalid_grant: the renewal key is no longer valid."""


def _auth_fields(client):
    """(form fields, headers) that say who we are at the token endpoint."""
    if client["method"] == "client_secret_basic" and client["secret"]:
        from urllib.parse import quote
        raw = quote(client["id"], safe="") + ":" + quote(client["secret"], safe="")
        return {"client_id": client["id"]}, {"Authorization": "Basic " + base64.b64encode(raw.encode()).decode()}
    return {"client_id": client["id"], **({"client_secret": client["secret"]} if client["secret"] else {})}, {}


def _ask_token(rec, form):
    more, headers = _auth_fields(rec["client"])
    status, _h, d = _http("POST", rec["token_endpoint"], data={**form, **more, "resource": rec["resource"]}, headers=headers)
    if status != 200 or not d or not d.get("access_token"):
        err = str((d or {}).get("error") or f"HTTP {status}")
        msg = f"the sign-in service refused: {str((d or {}).get('error_description') or err)[:200]}"
        raise (_Refused if err in ("invalid_grant", "invalid_client", "unauthorized_client") else OAuthError)(msg)
    if str(d.get("token_type") or "bearer").lower() != "bearer":
        raise OAuthError("the sign-in service gives a kind of token Daemon does not know")
    try:
        lives = float(d.get("expires_in") or 0)
    except (TypeError, ValueError):
        lives = 0
    return {**rec, "access": str(d["access_token"]), "refresh": str(d.get("refresh_token") or rec.get("refresh") or ""),
            "expires": int(time.time() + lives) if lives else 0, "scope": str(d.get("scope") or rec.get("scope") or "")}


def token(name, url, renew=""):
    """The access token for this server, or "". renew: the token the server just refused, get another one."""
    rec = stored(name, url)
    if not rec.get("access"):
        return ""
    with _lock:
        mine = _locks.setdefault(name, threading.Lock())
    with mine:                                                # renewing twice at once would make the first new key invalid
        rec = stored(name, url)
        old = not rec.get("access") or rec["access"] == renew or (rec.get("expires") and rec["expires"] - time.time() < 60)
        if not old:
            return rec["access"]
        if not rec.get("refresh"):
            return "" if renew or rec.get("expires", 0) < time.time() else rec["access"]
        try:
            rec = _ask_token(rec, {"grant_type": "refresh_token", "refresh_token": rec["refresh"]})
        except _Refused:
            print(f"[mcp] {name}: the sign-in is no longer valid")
            _store(name, {k: v for k, v in rec.items() if k not in ("access", "refresh", "expires")})     # the client id stays
            return ""
        _store(name, rec)
        return rec["access"]


def sign_out(name, url):
    rec = stored(name, url)
    if rec.get("revocation_endpoint") and (rec.get("refresh") or rec.get("access")):
        more, headers = _auth_fields(rec["client"])
        try:
            _http("POST", rec["revocation_endpoint"], data={"token": rec.get("refresh") or rec["access"], **more}, headers=headers)
        except OAuthError as e:
            print(f"[mcp] {name}: could not cancel the access at the service: {e}")
    forget(name)
