import os, sys, json, time, socket, threading, shutil, pathlib
sys.path[:0] = ["stubs", "."]
RT = os.path.abspath("rt50"); shutil.rmtree(RT, ignore_errors=True); os.makedirs(RT + "/hypr/sig")
HOME = os.path.abspath("home50"); shutil.rmtree(HOME, ignore_errors=True); os.makedirs(HOME)
os.environ.update(XDG_RUNTIME_DIR=RT, HYPRLAND_INSTANCE_SIGNATURE="sig", WAYLAND_DISPLAY="wayland-1", XDG_SESSION_TYPE="wayland", HOME=HOME,
                  DAEMON_CONFIG="cfg50.yaml", DAEMON_FILES=HOME)
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
from PIL import Image, ImageDraw
import hands, tools, screeninput as si

# ── the language ──
P = hands.parse
ok(P("click 512 340 Search field") == {"op": "click", "x": 512, "y": 340, "what": "Search field"}, P("click 512 340 Search field"))
ok(P("- click (12, 34): OK")["what"] == "OK" and P("1. double 5 6 file")["op"] == "double" and P("`right 7 8 icon`")["op"] == "right", "forms")
ok(P("type hello, world 5")["text"] == "hello, world 5" and P('type "a b"')["text"] == "a b" and P("type a\\nb")["text"] == "a\nb", "type")
ok(P("key ctrl+l") == {"op": "key", "keys": "ctrl+l", "what": ""} and P("key ctrl+a, ctrl+c")["keys"] == "ctrl+a,ctrl+c" and P("key enter send message")["what"] == "send message", P("key ctrl+a, ctrl+c"))
ok(P("scroll up 3")["amount"] == -3 and P("scroll down 5 100 200")["x"] == 100 and P("scroll")["amount"] == 5, "scroll")
ok(P("open Firefox.")["name"] == "Firefox" and P("workspace 3")["n"] == 3 and P("wait 300")["ms"] == 300 and P("drag 1 2 3 4")["y2"] == 4, "rest")
ok(P("I will click the button") is None and P("") is None and P("done") is None and P("click the button") is None, "not actions")

# ── Hyprland over its socket: a small fake (Lua only, as 0.55+) ──
W = {"cur": [10, 10], "lua": "abs", "front": "0x1", "calls": [], "clients": [
    {"address": "0x1", "class": "firefox", "title": "Example - Firefox", "monitor": 0, "workspace": {"id": 1}, "focusHistoryID": 0, "mapped": True},
    {"address": "0x2", "class": "kitty", "title": "~", "monitor": 0, "workspace": {"id": 1}, "focusHistoryID": 1, "mapped": True}]}
import re
def answer(q):
    W["calls"].append(q)
    flags, _, cmd = q.partition("/")
    if cmd == "monitors": return json.dumps([{"name": "DP-1", "id": 0, "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1, "focused": True, "activeWorkspace": {"id": 1}}])
    if cmd == "clients": return json.dumps(W["clients"])
    if cmd == "activewindow": return json.dumps(next((c for c in W["clients"] if c["address"] == W["front"]), {}))
    if cmd == "cursorpos": return "%d, %d" % tuple(W["cur"])
    m = re.match(r"dispatch hl\.dsp\.cursor\.move\(\{ x = (-?\d+), y = (-?\d+) \}\)", cmd)
    if m:
        x, y = int(m[1]), int(m[2])
        W["cur"] = [x, y] if W["lua"] == "abs" else [W["cur"][0] + x, W["cur"][1] + y]
        return "ok"
    m = re.match(r'dispatch hl\.dsp\.focus\(\{ window = "address:(\w+)" \}\)', cmd)
    if m: W["front"] = m[1]; return "ok"
    if cmd.startswith("dispatch hl.dsp.focus({ workspace"): return "ok"
    if cmd.startswith("dispatch"): return "error: lua: '(' expected near 'x'"
    return "{}"
srv = socket.socket(socket.AF_UNIX); srv.bind(RT + "/hypr/sig/.socket.sock"); srv.listen(20)
def serve():
    while True:
        c, _ = srv.accept(); q = c.recv(4096).decode(); c.sendall(answer(q).encode()); c.close()
threading.Thread(target=serve, daemon=True).start()
os.makedirs("bin50", exist_ok=True)
for n in ("hyprctl", "ydotool", "wtype", "grim"):
    open("bin50/" + n, "w").write('#!/bin/sh\necho "$(basename $0) $*" >> %s/log\n' % RT); os.chmod("bin50/" + n, 0o755)
os.environ["PATH"] = os.path.abspath("bin50") + ":" + os.environ["PATH"]
done = lambda: open(RT + "/log").read().splitlines() if os.path.exists(RT + "/log") else []
def clear():
    if os.path.exists(RT + "/log"): os.remove(RT + "/log")
    W["calls"].clear()

d = si.detect(); ok(d["compositor"] == "hyprland" and si.pointer_position(d) == (10, 10), d)
si.move_to(d, 300, 200); ok(W["cur"] == [300, 200] and si._hypr["lua"] == "abs" and not done(), (W["cur"], si._hypr, done()))
si._hypr["lua"] = None; W["lua"] = "rel"; W["cur"] = [10, 10]
si.move_to(d, 300, 200); ok(W["cur"] == [300, 200] and si._hypr["lua"] == "rel", (W["cur"], si._hypr))
si.move_to(d, 50, 60); ok(W["cur"] == [50, 60] and not done(), "the learned way")
W["lua"] = "abs"; si._hypr["lua"] = None

# ── looking and doing, with a made-up screen ──
SCREEN = {"im": Image.new("RGB", (1920, 1080), (30, 30, 30))}
ImageDraw.Draw(SCREEN["im"]).rectangle([900, 500, 1000, 540], fill=(200, 200, 200))
def grab(box, scale=0.0):
    x, y, w, h = (int(v) for v in box); im = SCREEN["im"].crop((x, y, x + w, y + h))
    return im.resize((max(1, int(w * scale)), max(1, int(h * scale)))) if scale else im
hands._grab = grab
tools._desktop_entries = lambda: [{"stem": "org.mozilla.firefox", "name": "Firefox", "exec": "firefox"}, {"stem": "gimp", "name": "GIMP", "exec": "gimp"}]
J = lambda r: json.loads(r[0])
r = hands.screen_hands("begin"); i = J(r)
ok(i["size"] == [1280, 720] and i["window"].startswith("firefox") and "gimp" in i["apps"] and i["screen"] == "DP-1" and i["screens"]["DP-1"] == ["firefox", "kitty"] and r[1][:2] == b"\xff\xd8", i)
clear(); r = J(hands.screen_hands("ops", [P("click 640 360 box")]))
ok(r["done"] == 1 and W["cur"] == [960, 540] and done() == ["ydotool click 0xc0"] and r["size"], (r, W["cur"], done()))
clear(); r = J(hands.screen_hands("ops", [P("type " + "x" * 130)], look_=False)); ok(len(done()) == 3 and all("wtype -d 5" in x for x in done()) and "size" not in r and si.TYPE_DELAY == 12, done())
# a second click where the screen has changed since the picture is not done
hands.screen_hands("look"); keep = SCREEN["im"].copy()
clear(); SCREEN["im"] = Image.new("RGB", (1920, 1080), (240, 240, 240))
r = J(hands.screen_hands("ops", [{**P("click 640 350 box"), "after": True}], look_=False)); ok(r == {**r, "done": 0, "changed": True} and not done(), r)
SCREEN["im"] = keep; r = J(hands.screen_hands("ops", [{**P("click 640 350 box"), "after": True}], look_=False)); ok(r["done"] == 1 and "changed" not in r, r)
# opening: a window that is there gets the focus, an app is started, anything else is refused
started = []; tools.open_app = lambda n: started.append(n) or W["clients"].append({"address": "0x9", "class": "gimp", "title": "GIMP", "monitor": 0, "workspace": {"id": 1}, "mapped": True}) or W.update(front="0x9") or "Started"
r = J(hands.screen_hands("ops", [P("open kitty")], look_=False)); ok(r["done"] == 1 and W["front"] == "0x2" and not started, (r, W["front"]))
r = J(hands.screen_hands("ops", [P("open Gimp")], look_=False)); ok(r["done"] == 1 and started == ["gimp"], (r, started))
W["clients"].pop(); W["front"] = "0x1"; keep_open = tools.open_app                # a slow start: asked again, it is not started twice
slow = []; tools.open_app = lambda n: slow.append(n) or threading.Timer(0.6, lambda: W["clients"].append({"address": "0x9", "class": "gimp", "title": "GIMP", "monitor": 0, "workspace": {"id": 1}, "mapped": True})).start() or "Started"
hands._s["starting"]["gimp"] = time.monotonic(); threading.Timer(0.4, lambda: W["clients"].append({"address": "0x9", "class": "gimp", "title": "GIMP", "monitor": 0, "workspace": {"id": 1}, "mapped": True})).start()
r = J(hands.screen_hands("ops", [P("open gimp")], look_=False)); ok(r["done"] == 1 and not slow and "gimp" not in hands._s["starting"], (r, slow)); tools.open_app = keep_open
# the picture says when nothing has changed, and a late change is waited for
hands.screen_hands("look"); t0 = time.time(); r = J(hands.screen_hands("look", changed=True)); ok(r.get("same") and 1.0 < time.time() - t0 < 2.0, r)
threading.Timer(0.4, lambda: SCREEN.update(im=Image.new("RGB", (1920, 1080), (200, 0, 0)))).start()
t0 = time.time(); r = J(hands.screen_hands("look", changed=True)); ok(not r.get("same") and 0.4 < time.time() - t0 < 1.1, (r, time.time() - t0)); SCREEN["im"] = keep; hands.screen_hands("look")
r = J(hands.screen_hands("ops", [P("open reboot")], look_=False)); ok(r["done"] == 0 and "no app called reboot" in r["error"] and len(started) == 1, r)
r = J(hands.screen_hands("ops", [P("focus nothing")], look_=False)); ok("no window nothing" in r["error"] and "kitty" in r["error"], r)
# enter in a terminal and in a chat needs a yes; after the yes the window from before is in front again
hands.screen_hands("ops", [P("focus kitty")], look_=False); clear()
r = J(hands.screen_hands("ops", [P("type rm -r x"), P("key enter")], look_=False)); ok(r["done"] == 1 and "rm -r x" in r["need"] and len(done()) == 1, (r, done()))
W["front"] = "0x1"; hands._s["user"] = time.monotonic(); clear()                     # you clicked Yes on the page, with the mouse
r = J(hands.screen_hands("ops", [P("key enter")], look_=False, ok=True)); ok(r["done"] == 1 and W["front"] == "0x2" and done() == ["ydotool key 28:1 28:0"], (r, W["front"], done()))
W["front"] = "0x1"; clear(); r = J(hands.screen_hands("ops", [P("key enter")], look_=False)); ok(r["done"] == 1 and "need" not in r, r)
W["clients"][0]["title"] = "Direct message / X - Firefox"; r = J(hands.screen_hands("ops", [P("key enter")], look_=False)); ok("need" in r, r); W["clients"][0]["title"] = "Example"
# private windows: no picture
W["clients"].append({"address": "0x7", "class": "org.keepassxc.KeePassXC", "title": "db", "monitor": 0, "workspace": {"id": 1}, "mapped": True})
r = hands.screen_hands("look"); ok(J(r)["private"] and r[1] == b"", J(r)); W["clients"].pop()
# your hand on the mouse, a jump of the pointer, the stop key, the brake
time.sleep(0.4); W["cur"] = [700, 700]; time.sleep(0.3); ok(not hands._halt.is_set(), "a jump is not a hand")
for k in range(10): W["cur"] = [700 + k * 5, 700]; time.sleep(0.05)
clear(); r = J(hands.screen_hands("ops", [P("click 5 5 x")])); ok(r.get("stopped") == "mouse" and not done(), r)
time.sleep(1.1); r = J(hands.screen_hands("ops", [P("move 5 5")], look_=False)); ok(r["done"] == 1, r)
hands.PAUSE_FILE = pathlib.Path(HOME + "/.daemon-pause"); hands.STOP_FILE = pathlib.Path(HOME + "/.daemon-stop")
hands.PAUSE_FILE.touch(); r = J(hands.screen_hands("ops", [P("move 5 5")])); ok(r["stopped"] == "key" and not hands.PAUSE_FILE.exists(), r)
hands.STOP_FILE.touch(); r = J(hands.screen_hands("ops", [P("move 5 5")])); ok(r["stopped"] == "brake", r); hands.STOP_FILE.unlink()
# stop while it types
clear(); t = threading.Thread(target=lambda: W.update(r=J(hands.screen_hands("ops", [P("wait 4000"), P("type a")])))); t0 = time.time(); t.start(); time.sleep(0.2); hands.screen_hands("stop"); t.join()
ok(time.time() - t0 < 1 and W["r"]["stopped"] == "stop" and not done(), W["r"])
hands.screen_hands("end"); time.sleep(0.1); ok(not hands._s["watch"].is_alive(), "the watcher ends")
print("hands ok")
