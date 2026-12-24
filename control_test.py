#!/usr/bin/env python3
"""How fast and how exact is a model for control mode (control.py)? Run it on the server, it needs no laptop:

  python control_test.py                                        the model from computer.live_model / llm.model
  python control_test.py --model a/b --model c/d                compare others
  python control_test.py --n 30 --save                          more targets; --save keeps the pictures in control-test/
  python control_test.py --gemini google/gemini-3.8-live        also try Gemini Live (OpenRouter realtime, experimental)

It draws made-up screens with buttons, fields and small icons, asks for one of them and compares the click with where it really
is. Every model is tried with pixels and with a 0-1000 grid. At the end it prints the lines for config.yaml. Costs a cent or so.
"""
import argparse
import io
import random
import re
import statistics
import sys
import time

import model_config

WORDS = ("Save Open Search Settings Profile Download History Library Export Import Preview Themes Account Network Display Sound Battery Keyboard "
         "Updates Privacy Storage Calendar Contacts Messages Photos Music Videos Notes Tasks Weather Maps Camera Terminal Printer Backup Restore").split()


def screen(rnd, w=1920, h=1080, px=1280):
    """A made-up desktop. -> (JPEG, its size, [(what to ask for, box in picture pixels)])"""
    from PIL import Image, ImageDraw, ImageFont
    dark = rnd.random() < 0.6
    bg, panel, ink = ((24, 26, 30), (42, 46, 52), (230, 232, 235)) if dark else ((240, 241, 243), (255, 255, 255), (30, 32, 36))
    im = Image.new("RGB", (w, h), bg)
    d, font = ImageDraw.Draw(im), lambda s: ImageFont.load_default(size=s)
    d.rectangle([0, 0, w, 44], fill=panel)
    names, targets, used = rnd.sample(WORDS, 24), [], [(0, 0, w, 44)]
    for name in names:
        kind = rnd.choice(["button", "button", "link", "field", "check"])
        size = rnd.choice([14, 16, 18])
        tw = int(d.textlength(name, font=font(size)))
        bw, bh = {"button": (tw + 34, size + 20), "link": (tw + 4, size + 8), "field": (240, size + 20), "check": (tw + 30, size + 8)}[kind]
        for _ in range(60):
            x, y = rnd.randint(16, w - bw - 16), rnd.randint(60, h - bh - 16)
            if all(x > a + c + 16 or x + bw + 16 < a or y > b + e + 14 or y + bh + 14 < b for a, b, c, e in used):
                break
        else:
            continue
        used.append((x, y, bw, bh))
        if kind == "button":
            d.rounded_rectangle([x, y, x + bw, y + bh], 6, fill=rnd.choice([(70, 110, 170), (90, 95, 102), panel]), outline=(120, 125, 130))
            d.text((x + 17, y + 8), name, fill=(255, 255, 255) if dark else ink, font=font(size))
        elif kind == "field":
            d.rectangle([x, y, x + bw, y + bh], fill=panel, outline=(130, 135, 140))
            d.text((x + 10, y + 8), name + "...", fill=(140, 145, 150), font=font(size))
        elif kind == "check":
            d.rectangle([x, y + 3, x + 18, y + 21], outline=ink, width=2)
            d.text((x + 28, y + 2), name, fill=ink, font=font(size))
        else:
            d.text((x + 2, y + 3), name, fill=(100, 150, 230), font=font(size))
        targets.append((f"{name} {dict(button='button', link='link', field='text field', check='checkbox')[kind]}", (x, y, bw, bh)))
    im.thumbnail((px, px))
    k = im.width / w
    out = io.BytesIO()
    im.save(out, "JPEG", quality=72)
    return out.getvalue(), im.size, [(n, tuple(v * k for v in b)) for n, b in targets]


def score(shots):
    """shots: [(dx, dy, half width, half height)] from the middle of the target, in picture pixels."""
    return sum(abs(dx) <= hw and abs(dy) <= hh for dx, dy, hw, hh in shots)


def one(fast, control, hands, model, kind, jpg, size, name):
    t0, first, got = time.monotonic(), 0, None
    for line in fast.lines(control.request(f'The user says: "Click the {name}."\n\nNext actions:', jpg, size, kind, model), lambda: time.monotonic() - t0 > 30):
        first = first or time.monotonic() - t0
        o = hands.parse(line)
        if o and "x" in o:
            x, y = (o["x"] * size[0] / 1000, o["y"] * size[1] / 1000) if kind == "1000" else (o["x"], o["y"])
            got = got or (x, y)                      # read to the end: the connection stays open, as in real use
    return first, *(got or (None, None))


async def gemini(model, tests):
    """Function calls of a Gemini Live session. The picture goes in as an input_image part, as in OpenAI's realtime API."""
    import asyncio
    import base64
    import json
    import websockets
    url, hdr = "wss://openrouter.ai/api/alpha/realtime?model=" + model, {"Authorization": "Bearer " + model_config.llm["api_key"]}
    try:
        conn = websockets.connect(url, additional_headers=hdr, max_size=2 ** 24)
    except TypeError:
        conn = websockets.connect(url, extra_headers=hdr, max_size=2 ** 24)
    got = []
    async with conn as ws:
        await ws.send(json.dumps({"type": "session.update", "session": {
            "type": "realtime", "output_modalities": ["audio"], "tool_choice": "auto", "audio": {"input": {"turn_detection": None}},
            "instructions": "You click things on the user's screen. Always call click, never just talk. x and y are on a 0-1000 grid over the picture.",
            "tools": [{"type": "function", "name": "click", "description": "Click at a place of the picture", "parameters": {
                "type": "object", "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}}, "required": ["x", "y"]}}]}}))
        for jpg, size, name, box in tests:
            await ws.send(json.dumps({"type": "conversation.item.create", "item": {"type": "message", "role": "user", "content": [
                {"type": "input_image", "image_url": "data:image/jpeg;base64," + base64.b64encode(jpg).decode()},
                {"type": "input_text", "text": f"Click the {name}."}]}}))
            await ws.send(json.dumps({"type": "response.create"}))
            t0 = time.monotonic()
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), 20))
                if m.get("type") == "error":
                    raise RuntimeError(json.dumps(m.get("error"))[:300])
                if m.get("type") == "response.function_call_arguments.done":
                    a = json.loads(m.get("arguments") or "{}")
                    got.append((time.monotonic() - t0, a.get("x", 0) * size[0] / 1000, a.get("y", 0) * size[1] / 1000, box))
                    await ws.send(json.dumps({"type": "conversation.item.create", "item": {
                        "type": "function_call_output", "call_id": m.get("call_id"), "output": "clicked"}}))
                    break
    return got


def report(label, rows, n):
    times = [r[0] for r in rows]
    shots = [(x - (b[0] + b[2] / 2), y - (b[1] + b[3] / 2), b[2] / 2 + 2, b[3] / 2 + 2) for _t, x, y, b in rows if x is not None]
    if not shots:
        print(f"  {label}: no usable click")
        return None
    dx, dy = statistics.median(s[0] for s in shots), statistics.median(s[1] for s in shots)
    fixed = score([(a - dx, b - dy, c, e) for a, b, c, e in shots])
    print(f"  {label}: hit {score(shots)} of {n}, first action after {statistics.median(times):.2f} s (slowest {max(times):.2f} s), "
          f"usually off by {dx:+.0f}, {dy:+.0f} px")
    return {"hit": score(shots), "fixed": fixed, "dx": dx, "dy": dy, "t": statistics.median(times)}


def main():
    ap = argparse.ArgumentParser(description="Measures models for control mode")
    ap.add_argument("--model", action="append", default=[])
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--gemini", default="")
    a = ap.parse_args()
    model_config.load()
    import control
    import hands
    if not model_config.llm.get("api_key"):
        sys.exit("llm.api_key is missing")
    rnd, tests = random.Random(7), []
    px = int(model_config.computer["live_px"])
    for i in range(a.n):
        jpg, size, targets = screen(rnd, px=px)
        name, box = rnd.choice(targets)
        tests.append((jpg, size, name, box))
        if a.save:
            import pathlib
            pathlib.Path("control-test").mkdir(exist_ok=True)
            pathlib.Path(f"control-test/{i:02d} {name}.jpg").write_bytes(jpg)
    best, size = None, tests[0][1]
    for model in a.model or [control.model_name()]:
        print(f"\n{model}  ({a.n} targets, picture {size[0]}x{size[1]}, about {len(tests[0][0]) // 1024} KB)")
        for kind in ("pixels", "1000"):
            fast, rows, err = control.Fast(), [], ""
            for jpg, sz, name, box in tests:
                try:
                    t, x, y = one(fast, control, hands, model, kind, jpg, sz, name)
                    rows.append((t, x, y, box))
                except Exception as e:
                    err = f"{type(e).__name__}: {e}"
                    if len(rows) < 2:
                        break
            r = report(f"{kind:6}", rows, a.n) if rows else print(f"  {kind:6}: {err[:200]}")
            if r:
                r.update(model=model, kind=kind)
                key = lambda q: (round(max(q["hit"], q["fixed"]) / a.n, 1), -q["t"])
                best = r if best is None or key(r) > key(best) else best
    if a.gemini:
        import asyncio
        print(f"\n{a.gemini}  (realtime, experimental)")
        try:
            report("1000  ", asyncio.run(gemini(a.gemini, tests)), a.n)
        except Exception as e:
            print(f"  did not work: {type(e).__name__}: {str(e)[:300]}")
    if best:
        shift = "0,0"
        if best["fixed"] >= best["hit"] + max(2, a.n * 0.1):                       # a steady error can be taken out
            shift = f"{-best['dx'] * 1000 / size[0]:.0f},{-best['dy'] * 1000 / size[1]:.0f}"
        print("\nBest for config.yaml:\ncomputer:\n  live_model: %s\n  live_coords: '%s'\n  live_shift: '%s'" % (best["model"], best["kind"], shift))
        hit = max(best["hit"], best["fixed"] if shift != "0,0" else 0)
        if hit < a.n * 0.8:
            print(f"\nOnly {hit} of {a.n}: too few to rely on. Try another model with --model, or live_px: 1600.")


if __name__ == "__main__":
    main()
