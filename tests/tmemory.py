"""Memory in pages: taking over the old list, files, tools of the model, what gets into the prompt, sorting, the screen's API, undo."""
import os, sys, json, shutil, time, types
sys.path[:0] = ["stubs", "."]
shutil.rmtree("home65", ignore_errors=True); os.makedirs("home65")
os.environ.update(DAEMON_CONFIG=os.path.abspath("home65/cfg.yaml"), DAEMON_CHATS="home65/chats", DAEMON_MEMORY="home65/memory.json", DAEMON_REMINDERS="home65/rem.json", DAEMON_CALENDAR="home65/cal.json")
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
OLD = [{"id": "aaa111", "text": "The user's name is Alex", "created": 1790000000}, {"id": "bbb222", "text": "The station uses a Pico-1", "created": 1790000100},
       {"id": "ccc333", "text": "Prefers short answers", "created": 1790000200}, {"id": "ddd444", "text": "The station gets a round display"}]
json.dump(OLD, open("home65/memory.json", "w"))
import memstore as M, model_config as mc, server, undo, conversation as conv, toolguard, agent
from fastapi.testclient import TestClient

# ---- the old list ----
ok([x["id"] for x in M.items()] == [x["id"] for x in OLD] and all(x["section"] == "Unsorted" for x in M.items()), M.items())
ok(json.load(open("home65/memory.json")) == OLD, "the old file is left alone")
ok("Pico-1" in M.prompt_block() and "open_memory(page) shows" not in M.prompt_block(), "nothing is lost before it is sorted")
ok(M.items()[0]["created"] == 1790000000, "dates stay")

# ---- how Daemon should work: followed; two notes that say the same ----
keep = M._read(); M._write([{"id": "r1", "text": "No em dashes in replies", "created": 5, "section": "Unsorted"}, {"id": "r2", "text": "Avoid em dashes", "created": 5, "section": "Unsorted"}, {"id": "r3", "text": "Has a cat", "created": 5}])
g = M.check_plan({"pages": [{"kind": "you", "title": "You", "facts": [{"id": "r1", "section": "how daemon should work"}, {"id": "r2", "section": "About"}]}], "same": [{"drop": "r2", "keep": "r1"}, {"drop": "r1", "keep": "r1"}, {"drop": "zz", "keep": "r1"}, 7]})
ok(len(g["same"]) == 1 and [f["id"] for f in g["pages"][0]["facts"]] == ["r1"] and not g["left"], g)
ok(M.sort_apply(g) == 0 and M.page("you")["sections"][0]["name"] == M.RULES and M.page("you")["earlier"][0]["id"] == "r2", M.page("you"))
b = M.prompt_block(); ok("How the user wants you to work" in b and b.count("No em dashes") == 1 and b.index("No em dashes") < b.index("Has a cat") and "Avoid" not in b, b)
M._write(keep)

# ---- a plan from the model: checked, nothing changes until it is applied ----
plan = {"pages": [{"kind": "you", "title": "x", "facts": [{"id": "aaa111", "section": "about"}, {"id": "ccc333", "section": "Preferences"}, {"id": "zzz", "section": "About"}]},
                  {"kind": "project", "title": "Weather station", "also": ["hava istasyonu", "istasyon projesi", "x"], "summary": "DIY weather station", "facts": [{"id": "bbb222", "section": "State"}, {"id": "aaa111", "section": "State"}]},
                  {"kind": "evil/..", "title": "no", "facts": [{"id": "ddd444"}]}, "junk"]}
class C:
    def chat(self, **k): self.k = k; return types.SimpleNamespace(message=types.SimpleNamespace(content="Sure:\n" + json.dumps(plan)))
got = M.sort_plan(C())
ok([len(p["facts"]) for p in got["pages"]] == [2, 1] and [x["id"] for x in got["left"]] == ["ddd444"] and len(M.unsorted()) == 4, got)
ok(M.sort_apply(got) == 1 and os.path.exists("home65/memory/project/weather-station.md"), "applied")
w = M.find_page("Hava İstasyonu"); ok(w == "project/weather-station" and M.page(w)["also"] == ["hava istasyonu", "istasyon projesi"], M.page(w))
M.update("ddd444", page=w); ok(not M.unsorted() and M.page(w)["sections"][0]["facts"][1]["id"] == "ddd444", "moved by hand")

# ---- the prompt: you, one line for each page, the page that comes up ----
b = M.prompt_block()
ok("Alex" in b and "- Weather station (project): DIY weather station" in b and "round display" not in b, b)
for said in ("istasyon projesine dönelim", "How is the weather station going?", "HAVA İSTASYONU nasıl"):
    ok("round display" in M.prompt_block([said]), said)
ok("round display" not in M.prompt_block(["what time is it on my station, weather one?"]), "only its name")
conv.messages[:] = [{"role": "system", "content": ""}, {"role": "user", "content": "the weather station"}, {"role": "assistant", "content": "ok"}]
ok("round display" in conv.system_msg(False, "and the battery?")["content"], "it stays open for the next questions")
M.new_page("project", "Daemon", hand=True); M.add("Runs on a Dell", "project/daemon"); ok("Runs on a Dell" not in M.prompt_block(["Hey Daemon, hi"]).split("because it came up")[-1] or "because it came up" not in M.prompt_block(["Hey Daemon, hi"]), "its own name opens nothing")

# ---- tools ----
M.where = lambda: "chat1"
r = M.remember("The station uses a Pico-2 because it needs USB", "Weather station", "Decisions", replaces="uses a Pico-1")
ok(r == 'Saved. Moved to earlier: "The station uses a Pico-1"', r)
p = M.page(w); ok([x["text"] for x in p["earlier"]] == ["The station uses a Pico-1"] and "Pico-1" not in json.dumps(M.items()) and p["sections"][1]["name"] == "Decisions", p)
x = p["sections"][1]["facts"][0]; ok(x["by"] == "daemon" and x["chat"] == "chat1" and M.recent()[0]["id"] == x["id"] and M.recent()[0]["title"] == "Weather station", x)
ok("No longer true" in M.open_memory("project: weather station") and "no such page" in M.open_memory("bike"), M.open_memory("weather station"))
ok("no page" in M.remember("x y z", "Bicycle") and M.find_page("Bicycle") is None, "an unknown name makes no page by accident")
ok(M.remember("The brakes need new pads", "project: Bicycle") == "Saved." and M.find_page("bicycle") == "project/bicycle", "a new page")
ok(M.remember("The brakes need new pads", "topic: Other") == "Already remembered." and M.find_page("Other") is None, "no empty page is left")
for bad in ("My password is hunter22", "The api key is sk-or-v1-0123456789abcdef", "card 4111 1111 1111 1111", "wifi şifresi 12345678"):
    ok("never kept" in M.remember(bad), bad)
for fine in ("The LED is on pin 21", "The display uses SPI on pins 5, 6 and 7", "Serial runs at 115200 baud", "Signal is on +90 555"):
    ok(M.remember(fine, "Weather station").startswith("Saved"), fine)
ok("Not saved" in M.remember("  "), "empty")
ok(M.forget("brakes new pads").startswith("Forgot") and M.find_page("bicycle") is None, "an empty page Daemon made goes away")

# ---- undo in the chat ----
ctx = {"source": "web", "emit": lambda e: None, "out": [], "cards": [], "cancel": None}; t = toolguard.current.set(ctx)
before = json.dumps(sorted(M._read(), key=lambda x: x["id"]), sort_keys=True)
toolguard.run("remember", M.remember, {"fact": "The station gets a square display", "page": "Weather station", "replaces": "round display"}, agent.call_tool)
ok("square" in json.dumps(M.items()) and "round" not in json.dumps(M.items()), "replaced")
undo.undo(); ok(json.dumps(sorted(M._read(), key=lambda x: x["id"]), sort_keys=True) == before, "as it was before")
toolguard.current.reset(t)

# ---- files: by hand, round trip, nothing outside the folder ----
f = "home65/memory/project/weather-station.md"; s = open(f, encoding="utf8").read()
open(f, "w", encoding="utf8").write(s.replace("## Decisions", "## Pinout\n- MOSI <b>is</b> 11\n\n## Decisions"))
h = next(x for x in M.items() if "MOSI" in x["text"]); ok(h["section"] == "Pinout" and next(x for x in M.items() if "MOSI" in x["text"])["id"] == h["id"], h)
M.update(h["id"], "MOSI is 12"); ok("## Pinout\n- MOSI is 12 <!-- id=" in open(f, encoding="utf8").read(), "your own headings stay")
a = M._read(); M._write([dict(x) for x in a]); ok(M._read() == a, "round trip")
for bad in ("../cfg", "project/../../x", "you/x", "project/", "/etc/passwd"):
    try: M.page(bad); ok(False, bad)
    except KeyError: pass
M.add("A fact --> with <!-- marks\n## and lines", "you"); ok(any(x["text"] == "A fact with marks ## and lines" for x in M.items()), [x["text"] for x in M.items()])

# ---- the screen ----
c = TestClient(server.app)
d = c.get("/api/memory").json(); ok({"items", "pages", "recent", "unsorted", "kinds"} <= set(d) and d["pages"][0]["id"] == "you", d.keys())
pid = c.post("/api/memory/pages", json={"kind": "person", "title": "Işıl Öztürk"}).json()["id"]; ok(pid == "person/isil-ozturk", pid)
fid = c.post("/api/memory", json={"text": "Coach of the team", "page": pid}).json()["id"]
ok(c.put(f"/api/memory/{fid}", json={"old": True}).json()["old"] and c.get("/api/memory/page", params={"id": pid}).json()["earlier"][0]["id"] == fid, "outdated")
c.put(f"/api/memory/{fid}", json={"old": False}); c.delete(f"/api/memory/{fid}"); ok(c.get("/api/memory/page", params={"id": pid}).json()["sections"] == [], "deleted; a page made by hand stays")
ok(c.post(f"/api/memory/restore?id={fid}").json()["page"] == pid and any(x["id"] == fid for x in M.items()), "undo of delete")
c.put("/api/memory/page", params={"id": pid}, json={"title": "Işıl", "also": ["koç"], "summary": "Coach"}); ok(M.find_page("koç") == pid and c.put("/api/memory/page", params={"id": pid}, json={"title": "Weather station"}).status_code == 400, "renamed")
tr = c.delete("/api/memory/page", params={"id": pid}).json()["trash"]; ok(M.find_page("Işıl") is None and c.post("/api/memory/restore", params={"trash": tr}).json()["page"] == pid and M.find_page("Işıl") == pid, tr)
ok(c.post("/api/memory/restore", params={"trash": "../memory.json"}).status_code == 404 and c.get("/api/memory/page", params={"id": "../cfg"}).status_code == 404 and c.delete("/api/memory/page", params={"id": "you"}).status_code == 404, "guards")
ok(c.post("/api/memory", json={"text": "password: abc123"}).status_code == 400 and c.post("/api/memory", json={"text": "x", "page": "project/none"}).status_code == 404, "errors")

# ---- Signal ----
m = conv.signal_memory(); ok("Weather station (" in m and "/memory <name>" in m, m)
ok("[" in conv.signal_memory("weather station") and "Pico-2" in conv.signal_memory("hava istasyonu") and "No page" in conv.signal_memory("zzz"), "one page")
n = len(M.items()); M.clear(); ok(n and not M.items() and any(os.scandir("home65/memory/.trash")), "clear keeps a copy")
mc.memory["enabled"] = False; ok(M.prompt_block() == "" and M.tool_fns() == [], "off")
print("memory ok")
