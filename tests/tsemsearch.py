"""Search by meaning: index, tool, chat list, and the search by words without it."""
import os, sys, json, threading, http.server, shutil
sys.path[:0] = ["stubs", "."]
os.environ.update(DAEMON_CONFIG="cfg51.yaml", DAEMON_ENV=os.path.abspath(".env51"), DAEMON_CHATS="chats51", DAEMON_MEMORY="mem51.json",
                  DAEMON_INBOX=os.path.abspath("ib51"), DAEMON_SEMINDEX=os.path.abspath("sem51.db"), DAEMON_LLM_USAGE=os.path.abspath("use51.json"))
for f in ("cfg51.yaml", ".env51", "mem51.json", "ib51", "sem51.db", "use51.json"):
    if os.path.exists(f): os.remove(f)
shutil.rmtree("chats51", ignore_errors=True)
def ok(c, m=""):
    if not c: print("FAIL line", sys._getframe(1).f_lineno, m); sys.exit(1)
import model_config as mc, semsearch as S, memstore, inbox, chats, tools
TOPICS = [("brake", "v-brake", "bike", "72 mm"), ("kernel", "grub", "boot"), ("cake", "sugar", "bake")]
SEEN = []; FAIL = [False]
class H(http.server.BaseHTTPRequestHandler):
    def log_message(s, *a): pass
    def do_POST(s):
        b = json.loads(s.rfile.read(int(s.headers["content-length"]))); SEEN.append(b["input"])
        if FAIL[0]: s.send_response(500); s.end_headers(); return
        vec = lambda t: [float(any(w in t.lower() for w in ws)) for ws in TOPICS] + [0.2] + [0.0] * 996
        out = json.dumps({"data": [{"index": i, "embedding": vec(t)} for i, t in enumerate(b["input"])], "usage": {"prompt_tokens": 9, "cost": 0.00001}}).encode()
        s.send_response(200); s.send_header("content-length", str(len(out))); s.end_headers(); s.wfile.write(out)
v = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=v.serve_forever, daemon=True).start()
mc.llm.update(base_url=f"http://127.0.0.1:{v.server_port}/v1", api_key="k")
memstore.add("The user's bike uses V-brake pads, 72 mm"); inbox.add("Sugar free recipe")
c = chats.new("Boot trouble"); chats.add_turn(c, "my computer stops at grub after the update, what now", "Reinstall it from a live USB.", "", []); chats.add_turn(c, "ok", "Fine.", "", []); chats.save(c)
ok(S.service() is None and S.find("x") is None, "auto is off on another service")
ok("V-brake" in S.search_past("bike") and "grub" in S.search_past("grub"), "by words"); ok(not SEEN, "nothing was sent")
mc.search["embedding_model"] = "test/embed"
ok(S.sync() == 3 and S.sync() == 0, "3 texts, once"); ok(S.status()["items"] == 3, S.status())
r = S.search_past("which brake do I need"); ok("72 mm" in r and "grub" not in r and "Sugar" not in r, r)
r = S.search_past("the kernel problem"); ok("Reinstall it" in r and "Boot trouble" in r, r)
ok([x["id"] for x in S.chat_hits("kernel panic")] == [c["id"]], "chat list")
ok("Sugar" in inbox.tool_search("cake"), "inbox")
memstore.clear(); S.sync(); ok("72 mm" not in S.search_past("brake") and S.status()["items"] == 2, "what you delete is gone")
FAIL[0] = True; ok("grub" in S.search_past("grub"), "words when the service fails"); chats.add_turn(c, "another long question about the boot loader menu", "x", "", []); chats.save(c); ok(S.sync() == 0 and "500" in S.status()["error"], S.status())
FAIL[0] = False; ok(S.sync() == 1, "again later")
ok("search_past" in tools.available_functions, "registered")
print("ok")
