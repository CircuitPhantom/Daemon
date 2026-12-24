"""Chat + tool-calling loop shared by the voice server and the scheduled tasks."""
import contextvars
import threading
import time


import outside
import tools
import toolguard

NUDGE = "Briefly tell me the result in one or two short sentences."
CARRIED = ("\n[The user has hung up and cannot hear you any more. Finish what they asked. Your final answer is sent to their phone as a "
           "message: write it complete, in a few plain sentences, and ask nothing.]")
TOOL_TIMEOUT = None     # seconds a tool may take before it is abandoned; None = limits.tool_timeout in config.yaml


def _limits():
    try:
        import model_config
        return model_config.limits
    except Exception:
        return {}


def _tool_timeout(fn, args):
    t = TOOL_TIMEOUT or int(_limits().get("tool_timeout", 90))
    if getattr(fn, "__name__", "").startswith(("make_tool", "my_")):      # Daemon's own tools stop by themselves after 60 s
        t = max(t, 100)
    if getattr(fn, "__name__", "") == "browser":                 # it waits while you have the browser yourself (workspace.hold)
        import workspace
        t = max(t, 900 if workspace.hold["on"] else 0)
    if getattr(fn, "__name__", "") == "ws_run":                  # a long workspace command has its own time limit
        try:
            s = int((args or {}).get("seconds") or 0)
        except (TypeError, ValueError, AttributeError):
            s = 0
        if not s:
            try:
                import model_config
                s = int(model_config.workspace_cfg.get("cmd_timeout", 60))
            except Exception:
                s = 60
        t = max(t, min(s, 600) + 45)
    return t


def call_tool(fn, args):
    """Runs a tool in a helper thread. Never raises, never blocks longer than the tool time limit.

    The thread gets a copy of the caller's context (contextvars), so a tool knows which turn it belongs to
    (where it came from, whether it may ask for approval...).
    """
    box = {}
    ctx = contextvars.copy_context()

    def work():
        try:
            box["out"] = ctx.run(fn, **(args if isinstance(args, dict) else {}))
        except Exception as e:
            box["out"] = f"Error: {e}"

    t = threading.Thread(target=work, daemon=True, name=f"tool-{getattr(fn, '__name__', 'fn')}")
    t.start()
    limit = _tool_timeout(fn, args)
    try:
        cancel = (toolguard.current.get() or {}).get("cancel")
    except Exception:
        cancel = None
    if cancel is None:
        t.join(limit)
    else:
        end = time.monotonic() + limit
        while t.is_alive() and time.monotonic() < end:
            t.join(0.2)
            if t.is_alive() and cancel.is_set():
                return "Stopped by the user (the tool may still finish in the background)."
    if t.is_alive():
        return f"Error: the tool did not finish within {limit} s and was abandoned"
    return box["out"]


def _show_shots(messages, shots):
    """Pictures a tool made (screenshots) go to the model as a user message right after the tool results."""
    if shots:
        messages.append({"role": "user", "content": "(The screenshot from the tool above.)", "images": list(shots), "shot": True})
        shots.clear()


KEEP_PAGES, KEEP_SHOTS = 2, 2            # in one turn: website states and screenshots the model still sees in full
OLD_PAGE = 300


def _forget_old_pages(messages, start):
    """In a long turn every request sends all earlier results again. Only the newest website states and screenshots matter
    (the numbers of the elements change after every action), so the older ones of this turn are shortened."""
    pages = pics = 0
    for m in reversed(messages[start:]):
        if not isinstance(m, dict):
            continue
        if m.get("role") == "tool" and m.get("tool_name") == "browser":
            pages += 1
            c = m.get("content") or ""
            if pages > KEEP_PAGES and len(c) > OLD_PAGE + 40:
                m["content"] = outside.cut(c, OLD_PAGE, "\n[an older page state, shortened]")
        elif m.get("shot") and m.get("images"):
            pics += 1
            if pics > KEEP_SHOTS:
                m.pop("images")
                m["content"] = "(an older screenshot, no longer shown)"


def summarize(client, model, messages):
    """Asks for a short summary when the model finished with an empty reply."""
    try:
        res = client.chat(model=model, messages=messages + [{"role": "user", "content": NUDGE}])
        text = (res.message.content or "").strip()
    except Exception as e:
        text = f"Error: {e}"
    if text:
        messages.append({"role": "assistant", "content": text})
    return text


def _computer_turn():
    try:
        ctx = toolguard.current.get()
    except Exception:
        return False
    return bool(ctx and (ctx.get("computer_seen") or "computer" in ctx.get("grants", ())))


def _limit(max_turns, browsed=False):
    """Model rounds for this turn (limits.max_rounds unless the caller gives its own): more while the model is working the
    mouse and keyboard, or a website (one round per action)."""
    n = max_turns or int(_limits().get("max_rounds", 6))
    if browsed:
        n = max(n, int(_limits().get("browser_rounds", 30)))
    if _computer_turn():
        cfg = tools._hook("computer_cfg")() if tools._hook("computer_cfg") else {"max_actions": 30}
        n = max(n, int(cfg.get("max_actions", 30)) + 8)
    return n


def _out_cap(name):
    cap = int(_limits().get("tool_output", 4000))
    # the computer tool's key binding list is long, and a website state must keep its numbered elements to the end
    return max(cap, {"computer": 10000, "browser": 7000, "show_app": 60000}.get(name, 0))


def run(client, model, think, tool_fns, messages, max_turns=None, timeout=None, extra_tools=()):
    """Runs the model until it stops calling tools. Mutates `messages`.

    Only functions listed in `tool_fns` can be executed, even if the model asks for another one.
    `extra_tools`: additional functions (e.g. the memory tools) that are offered to the model and allowed too.
    `timeout` (seconds) is checked between model calls. Returns (reply, thinking, used).
    """
    if outside.trace.get() is None:                       # a task or a job: its instructions are the user's words
        token = outside.trace.set(outside.for_prompt(messages))
        try:
            return run(client, model, think, tool_fns, messages, max_turns, timeout, extra_tools)
        finally:
            outside.trace.reset(token)
    allowed = {n: fn for n, fn in tools.available_functions.items() if fn in tool_fns}
    for fn in extra_tools:
        allowed[fn.__name__] = fn
    offered = list(tool_fns) + list(extra_tools)
    deadline = time.monotonic() + timeout if timeout else None
    used, thinking_all = [], ""
    shots = []
    tools.shots.set(shots)

    rounds, browsed, first = 0, False, len(messages)
    while rounds < _limit(max_turns, browsed):
        rounds += 1
        _forget_old_pages(messages, first)
        if deadline and time.monotonic() > deadline:
            raise TimeoutError(f"exceeded the {timeout} s limit")
        res = client.chat(model=model, messages=messages, tools=offered or None, think=think)
        msg = res.message
        messages.append(msg)
        thinking_all = (msg.thinking or thinking_all).strip()

        if not msg.tool_calls:
            reply = (msg.content or "").strip()
            if not reply:
                print("[warn] empty reply, asking for a summary")
                reply = summarize(client, model, messages)
            return reply, thinking_all, used

        for call in msg.tool_calls:
            name = call.function.name
            args = call.function.arguments
            fn = allowed.get(name)
            if fn is None:
                out = f"Tool '{name}' is not enabled."
                toolguard.record(name, args, out, "not enabled", 0)
            else:
                out = toolguard.run(name, fn, args, call_tool)
            browsed = browsed or name == "browser"
            print(f"[tool] {name}({args}) -> {str(out)[:200]}")
            used.append({"name": name, "args": args, "output": str(out)[:1500]})
            messages.append({"role": "tool", "content": outside.wrap(name, args, str(out)[:_out_cap(name)]), "tool_name": name})
        _show_shots(messages, shots)

    print("[warn] tool loop limit reached")
    return summarize(client, model, messages), thinking_all, used


def run_stream(client, model, think, tool_fns, messages, on_event, cancel=None,
               max_turns=None, extra_tools=(), early=None):
    """Streaming version of run(): calls on_event(kind, data) while the model writes.

    kinds: "thinking" (text piece), "delta" (reply text piece), "tool_start" (its name, right before it runs),
           "tool" (dict with name/args/output),
           "reset" (the text streamed so far was a preamble before tool calls; the reply starts again).
    early: an answer that is already being written for exactly these messages (early.py), used as the first request.
    Stops early when `cancel` (threading.Event) is set. Mutates `messages`. Returns (reply, thinking, used).
    """
    allowed = {n: fn for n, fn in tools.available_functions.items() if fn in tool_fns}
    for fn in extra_tools:
        allowed[fn.__name__] = fn
    offered = list(tool_fns) + list(extra_tools)
    used, thinking_all = [], ""
    shots = []
    tools.shots.set(shots)

    rounds, browsed, first, carried = 0, False, len(messages), False
    while rounds < _limit(max_turns, browsed):
        rounds += 1
        _forget_old_pages(messages, first)
        content, thinking, calls = "", "", []
        def ask():
            return client.chat(model=model, messages=messages, tools=offered or None, stream=True, think=think)
        stream = early.stream(ask) if early is not None and rounds == 1 else ask()
        for chunk in stream:
            if cancel is not None and cancel.is_set():
                break
            m = chunk.message
            if getattr(m, "thinking", None):
                thinking += m.thinking
                on_event("thinking", m.thinking)
            if m.content:
                content += m.content
                on_event("delta", m.content)
            if m.tool_calls:
                calls.extend(m.tool_calls)
        thinking_all = (thinking or thinking_all).strip()
        stopped = cancel is not None and cancel.is_set()
        msg = {"role": "assistant", "content": content}
        if calls and not stopped:                       # a call that will never run must not stay in the history
            msg["tool_calls"] = calls
        messages.append(msg)

        if stopped:
            return content.strip(), thinking_all, used

        if not calls:
            reply = content.strip()
            if not reply:
                print("[warn] empty reply, asking for a summary")
                reply = summarize(client, model, messages)
                if reply:
                    on_event("delta", reply)
            return reply, thinking_all, used

        before = content.strip()
        if before:
            on_event("reset", None)                     # text before tool calls is not the answer (the page keeps it above the tools)
        for call in calls:
            name = call.function.name
            args = call.function.arguments
            fn = allowed.get(name)
            on_event("tool_start", name)
            if fn is None:
                out = f"Tool '{name}' is not enabled."
                toolguard.record(name, args, out, "not enabled", 0)
            else:
                out = toolguard.run(name, fn, args, call_tool, cancel)
            browsed = browsed or name == "browser"
            print(f"[tool] {name}({args}) -> {str(out)[:200]}")
            item = {"name": name, "args": args, "output": str(out)[:1500]}
            undo = (toolguard.current.get() or {}).pop("undo", "")
            if undo:
                item["undo"] = undo
            if before:
                item["before"] = before[:2000]          # what the model said before these tool calls (shown, saved with the chat)
                before = ""
            used.append(item)
            on_event("tool", item)
            messages.append({"role": "tool", "content": outside.wrap(name, args, str(out)[:_out_cap(name)]), "tool_name": name})
            if getattr(cancel, "carry", False) and not carried:
                carried = True
                messages[-1]["content"] += CARRIED
            if cancel is not None and cancel.is_set():
                for rest in calls[calls.index(call) + 1:]:     # every call needs a result, or cloud APIs refuse the history
                    messages.append({"role": "tool", "content": "Not run: the user stopped the reply.",
                                     "tool_name": rest.function.name})
                return "", thinking_all, used
        _show_shots(messages, shots)

    print("[warn] tool loop limit reached")
    reply = summarize(client, model, messages)
    if reply:
        on_event("delta", reply)
    return reply, thinking_all, used
