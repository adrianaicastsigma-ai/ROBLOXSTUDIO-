"""PocketStudio backend: runs Luau and publishes places via Roblox Open Cloud."""
import json, os, re, subprocess, tempfile, urllib.request, urllib.error
import base64, hashlib, secrets, time, urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from math import cos, sin
from xml.sax.saxutils import escape

HERE = os.path.dirname(os.path.abspath(__file__))
LUAU = os.environ.get("LUAU_BIN") or os.path.join(HERE, "bin", "luau")

def run(d, s=None):
    code = d.get("code", "")
    if len(code) > 100_000: return {"error": "Skrip terlalu besar."}
    if not os.path.exists(LUAU): return {"error": "Luau belum terpasang. Jalankan: bash setup.sh"}
    with tempfile.NamedTemporaryFile("w", suffix=".luau", delete=False) as f:
        f.write(code); path = f.name
    try:
        r = subprocess.run([LUAU, path], capture_output=True, text=True, timeout=10)
        return {"stdout": r.stdout[-20000:], "stderr": r.stderr[-20000:]}
    except subprocess.TimeoutExpired:
        return {"error": "Waktu habis setelah 10 detik."}
    finally:
        os.unlink(path)

def rbxlx(parts, script):
    n = [0]
    def ref():
        n[0] += 1; return f"RBX{n[0]}"
    x = ['<roblox version="4">',
         f'<Item class="Workspace" referent="{ref()}"><Properties><string name="Name">Workspace</string></Properties>']
    for p in parts:
        sx, sy, sz = p["size"]; px, py, pz = p["pos"]; a = p.get("ry", 0)
        c, s = cos(a), sin(a)
        shape = {"Ball": 0, "Block": 1, "Cylinder": 2}.get(p["type"], 1)
        if p["type"] == "Cylinder":   # Roblox cylinders run along X
            sx, sy = sy, sx
            R = [0, -c, s, 1, 0, 0, 0, s, c]
        else:
            R = [c, 0, s, 0, 1, 0, -s, 0, c]
        r = "".join(f"<R{i//3}{i%3}>{v}</R{i//3}{i%3}>" for i, v in enumerate(R))
        x.append(
            f'<Item class="Part" referent="{ref()}"><Properties>'
            f'<string name="Name">{escape(str(p["name"]))}</string>'
            f'<Vector3 name="size"><X>{sx}</X><Y>{sy}</Y><Z>{sz}</Z></Vector3>'
            f'<CoordinateFrame name="CFrame"><X>{px}</X><Y>{py}</Y><Z>{pz}</Z>{r}</CoordinateFrame>'
            f'<Color3uint8 name="Color3uint8">{0xFF000000 | int(p["color"])}</Color3uint8>'
            f'<bool name="Anchored">{str(bool(p["anchored"])).lower()}</bool>'
            f'<token name="shape">{shape}</token></Properties></Item>')
    x.append("</Item>")
    src = (script or "").replace("]]>", "]]]]><![CDATA[>")
    x.append(f'<Item class="ServerScriptService" referent="{ref()}"><Properties><string name="Name">ServerScriptService</string></Properties>'
             f'<Item class="Script" referent="{ref()}"><Properties><string name="Name">Main</string>'
             f'<ProtectedString name="Source"><![CDATA[{src}]]></ProtectedString></Properties></Item></Item>')
    x.append("</roblox>")
    return "".join(x).encode()

CID, CSEC = os.environ.get("ROBLOX_CLIENT_ID"), os.environ.get("ROBLOX_CLIENT_SECRET")
SCOPES = os.environ.get("ROBLOX_SCOPES", "openid profile universe-places:write universe.place.luau-execution-session:write")
AUTH_URL = "https://apis.roblox.com/oauth/v1/authorize"
TOKEN_URL = "https://apis.roblox.com/oauth/v1/token"
SESS, PEND = {}, {}   # in-memory only: sessions and pending logins

def redirect_uri():
    if os.environ.get("REDIRECT_URI"): return os.environ["REDIRECT_URI"]
    cn = os.environ.get("CODESPACE_NAME")
    if cn:
        dom = os.environ.get("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "app.github.dev")
        return f"https://{cn}-8080.{dom}/auth/callback"
    return "http://localhost:8080/auth/callback"

def form_post(url, data):
    req = urllib.request.Request(url, urllib.parse.urlencode(data).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"{}")

def store_tokens(s, t):
    s["access"], s["exp"] = t["access_token"], time.time() + int(t.get("expires_in", 900))
    if t.get("refresh_token"): s["refresh"] = t["refresh_token"]

def bearer(s):
    if s["exp"] - time.time() < 60:
        store_tokens(s, form_post(TOKEN_URL, {"grant_type": "refresh_token", "refresh_token": s["refresh"],
                                              "client_id": CID, "client_secret": CSEC}))
    return s["access"]

def auth_headers(d, s):
    if s and s.get("access"): return {"Authorization": "Bearer " + bearer(s)}
    if d.get("apiKey"): return {"x-api-key": d["apiKey"]}
    return None

def api_json(method, url, h, body=None):
    req = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={**h, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Roblox mengembalikan {e.code}: {e.read().decode(errors='replace')[:300]}")

def ids(d):
    u, p = str(d.get("universeId", "")), str(d.get("placeId", ""))
    return (u, p) if re.fullmatch(r"\d+", u) and re.fullmatch(r"\d+", p) else (None, None)

def publish(d, s=None):
    u, p = ids(d); h = auth_headers(d, s)
    if not u or not h: return {"error": "Universe ID dan Place ID (angka) serta login Roblox atau kunci API wajib diisi."}
    url = f"https://apis.roblox.com/universes/v1/universes/{u}/places/{p}/versions?versionType=Published"
    req = urllib.request.Request(url, data=rbxlx(d.get("parts", []), d.get("script", "")), method="POST",
                                 headers={**h, "Content-Type": "application/xml"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return {"error": f"Roblox mengembalikan {e.code}: {e.read().decode(errors='replace')[:300]}"}

def cloudrun(d, s=None):
    """Runs the script inside Roblox against the latest PUBLISHED version of the place."""
    u, p = ids(d); h = auth_headers(d, s); code = d.get("code", "")
    if not u or not h: return {"error": "Universe ID dan Place ID (angka) serta login Roblox atau kunci API wajib diisi."}
    if len(code) > 100_000: return {"error": "Skrip terlalu besar."}
    t = api_json("POST", f"https://apis.roblox.com/cloud/v2/universes/{u}/places/{p}/luau-execution-session-tasks",
                 h, {"script": code, "timeout": "60s"})
    path = t["path"]
    for _ in range(45):
        if t.get("state") in ("COMPLETE", "FAILED", "CANCELLED"): break
        time.sleep(1.5)
        t = api_json("GET", f"https://apis.roblox.com/cloud/v2/{path}", h)
    logs = []
    try:
        for g in api_json("GET", f"https://apis.roblox.com/cloud/v2/{path}/logs", h).get("luauExecutionSessionTaskLogs", []):
            logs += [m if isinstance(m, str) else m.get("message", "") for m in g.get("messages", []) + g.get("structuredMessages", [])]
    except RuntimeError as e:
        logs.append(str(e))
    return {"state": t.get("state"), "results": (t.get("output") or {}).get("results", []),
            "error": (t.get("error") or {}).get("message"), "logs": logs}

def logout(d, s=None):
    if s and s.get("refresh"):
        try: form_post("https://apis.roblox.com/oauth/v1/token/revoke", {"token": s["refresh"], "client_id": CID, "client_secret": CSEC})
        except Exception: pass
    if s: s.clear()
    return {"ok": True}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass          # keep OAuth codes out of logs
    def sess(self):
        c = SimpleCookie(self.headers.get("Cookie", ""))
        sid = c["ps_sid"].value if "ps_sid" in c else None
        return sid, SESS.get(sid)
    def reply(self, code, body=b"", ctype="application/json", extra=()):
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in extra: self.send_header(k, v)
        self.end_headers(); self.wfile.write(body)
    def go(self, to, extra=()):
        self.send_response(302); self.send_header("Location", to)
        for k, v in extra: self.send_header(k, v)
        self.end_headers()
    def do_GET(self):
        u = urllib.parse.urlparse(self.path); q = urllib.parse.parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            return self.reply(200, open(os.path.join(HERE, "index.html"), "rb").read(), "text/html; charset=utf-8")
        if u.path == "/api/me":
            _, s = self.sess(); s = s or {}
            return self.reply(200, json.dumps({"configured": bool(CID and CSEC), "signedIn": bool(s.get("access")),
                                               "name": s.get("name", "")}).encode())
        if u.path == "/auth/login":
            if not (CID and CSEC):
                return self.reply(400, b"Isi ROBLOX_CLIENT_ID dan ROBLOX_CLIENT_SECRET, lalu restart server.", "text/plain")
            ver, st, sid = secrets.token_urlsafe(48), secrets.token_urlsafe(16), secrets.token_urlsafe(24)
            ch = base64.urlsafe_b64encode(hashlib.sha256(ver.encode()).digest()).rstrip(b"=").decode()
            SESS[sid] = {}; PEND[st] = (sid, ver)
            secure = "; Secure" if redirect_uri().startswith("https") else ""
            url = AUTH_URL + "?" + urllib.parse.urlencode({"client_id": CID, "redirect_uri": redirect_uri(), "scope": SCOPES,
                  "response_type": "code", "code_challenge": ch, "code_challenge_method": "S256", "state": st})
            return self.go(url, [("Set-Cookie", f"ps_sid={sid}; HttpOnly; SameSite=Lax; Path=/{secure}")])
        if u.path == "/auth/callback":
            sid, ver = PEND.pop(q.get("state", [""])[0], (None, None))
            cs, s = self.sess()
            if not sid or sid != cs or s is None or "code" not in q:
                return self.reply(400, b"Login gagal atau kedaluwarsa. Kembali dan coba lagi.", "text/plain")
            try:
                store_tokens(s, form_post(TOKEN_URL, {"grant_type": "authorization_code", "code": q["code"][0], "code_verifier": ver,
                                                      "client_id": CID, "client_secret": CSEC, "redirect_uri": redirect_uri()}))
                info = api_json("GET", "https://apis.roblox.com/oauth/v1/userinfo", {"Authorization": "Bearer " + s["access"]})
                s["name"] = info.get("preferred_username") or info.get("name") or info.get("sub", "")
            except Exception as e:
                SESS.pop(sid, None)
                return self.reply(400, f"Pertukaran token gagal: {e}".encode(), "text/plain")
            return self.go("/#publish")
        self.reply(404, b"Tidak ditemukan", "text/plain")
    def do_POST(self):
        if self.headers.get("X-PS") != "1":      # blocks cross-site POSTs
            return self.reply(403, b'{"error":"Forbidden"}')
        _, s = self.sess()
        routes = {"/api/run": run, "/api/publish": publish, "/api/cloudrun": cloudrun, "/auth/logout": logout}
        try:
            d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            out = routes[self.path](d, s) if self.path in routes else {"error": "Tidak ditemukan"}
        except Exception as e:
            out = {"error": str(e)}
        self.reply(200, json.dumps(out).encode())

if __name__ == "__main__":
    print("PocketStudio on http://localhost:8080  |  OAuth redirect URI:", redirect_uri())
    ThreadingHTTPServer(("0.0.0.0", 8080), H).serve_forever()
