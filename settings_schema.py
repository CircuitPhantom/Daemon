"""The settings of config.yaml as the dashboard shows them (Settings, the "More settings" cards and the search).

One line per setting: F(field, label, help, more). The type and the default come from model_config.DEFAULTS.
Left out on purpose: secrets written by the setup scripts (satellite / workspace tokens, the PIN), lists that have their
own place in the dashboard (tools, approvals), and what would let the dashboard start another program on the server
(signal.cli, workspace.engine / image / container): those stay in config.yaml.
"""
import model_config

TIME = "time"


def F(name, label, help="", lo=None, hi=None, step=None, choices=None, kind=None, unit="", restart=False):
    return {"name": name, "label": label, "help": help, "lo": lo, "hi": hi, "step": step, "choices": choices, "kind": kind, "unit": unit, "restart": restart}


# (section, tab of the settings window, title, fields)
GROUPS = [
    ("llm", "general", "Model service", [
        F("base_url", "API address", "OpenRouter: https://openrouter.ai/api/v1"),
        F("api_key", "API key"),
        F("fallback_models", "Fallback models", "Comma separated. Used when the model is overloaded or down"),
        F("voice_model", "Model for spoken turns", "Empty = the main model. On OpenRouter name:nitro = its fastest provider"),
        F("jobs_model", "Model for background jobs", "Empty = the main model"),
        F("tasks_model", "Model for scheduled tasks", "Empty = the main model"),
        F("summary_model", "Model for summaries of long chats", "Empty = the main model"),
        F("vision_model", "Model for pictures", "Used when the main model cannot look at them"),
        F("timeout", "Wait for the model", "", 5, 600, unit="s"),
        F("retries", "Tries after an overload", "", 0, 6),
        F("management_key", "OpenRouter management key", "Optional: shows the balance of the account"),
    ]),
    ("limits", "general", "Limits", [
        F("max_rounds", "Rounds per message", "How often the model may use tools for one answer", 1, 100),
        F("browser_rounds", "Rounds with the browser", "", 1, 200),
        F("tool_timeout", "Time for one tool", "", 10, 1800, unit="s"),
        F("tool_output", "Tool result the model sees", "", 500, 100000, unit="characters"),
        F("command_timeout", "Time for execute_command", "", 1, 600, unit="s"),
        F("fetch_timeout", "Time for a web page", "", 3, 120, unit="s"),
        F("spoken_sentences", "Sentences read out loud", '"continue" reads the rest', 1, 100),
        F("history_turns", "Exchanges kept word for word", "Older ones become a summary", 4, 500),
        F("history_chars", "...or at most this long", "4 characters are about 1 token", 8000, 2000000, unit="characters"),
        F("task_rounds", "Rounds of a scheduled task", "", 1, 100),
        F("task_timeout", "Time for a scheduled task", "", 30, 7200, unit="s"),
        F("task_catchup_hours", "Catch up on missed tasks", "At start, when they are at most this late. 0 = never", 0, 48, unit="h"),
    ]),
    ("stt_cloud", "voice", "Speech to text (cloud)", [
        F("enabled", "Use the cloud", "The local Whisper is the backup"),
        F("provider", "Service", "", choices=[["openai", "OpenAI-style API (Groq, OpenRouter...)"], ["elevenlabs", "ElevenLabs Scribe"]]),
        F("base_url", "API address"),
        F("api_key", "API key"),
        F("model", "Model"),
        F("elevenlabs_model", "ElevenLabs model", "Only used when the service above is ElevenLabs", choices=[["scribe_v3", "Scribe v3"], ["scribe_v2", "Scribe v2 (older)"]]),
        F("language", "Language", "tr, en... Empty = detected"),
        F("timeout", "Wait at most", "", 3, 120, unit="s"),
    ]),
    ("live_voice", "voice", "Live conversation", [
        F("enabled", "Live listening"),
        F("backchannels", "Listener sounds", '"mm-hmm" while you talk, "one sec" when a tool runs'),
        F("early", "Think ahead", "Starts the answer while you may still be talking: faster, costs some extra tokens"),
        F("match_tone", "Match my tone", "Whispers back when you whisper, keeps it short when you talk fast"),
        F("only_my_voice", "Only my voice", "Leaves out the TV and other people. Teach it your voice first (Voice recognition)"),
        F("voice_match", "Counts as my voice above", "Lower = lets more through, higher = stricter", 10, 80, unit="%"),
        F("finish", "Finish after hanging up", "When you end a call while Daemon is still working, it goes on and sends you the answer on Signal"),
        F("camera", "Live camera", "The camera button in a call: Daemon sees what you show it"),
        F("camera_px", "Camera picture size", "The longer side. Smaller = cheaper and faster, less detail", 480, 1920, unit="px"),
        F("realtime_service", "Realtime speech-to-text", "The words arrive while you talk. ElevenLabs uses its credits, and only while you talk",
          choices=[["openrouter", "OpenRouter (the address below)"], ["elevenlabs", "ElevenLabs, OpenRouter as backup"]]),
        F("turn_guess", "Log ElevenLabs' own pause guess", "Only to compare it with the model that judges pauses. Needs ElevenLabs above"),
        F("realtime_model", "Realtime model on OpenRouter", "Empty = OpenRouter is not used for this"),
        F("realtime_url", "Realtime address of OpenRouter"),
        F("realtime_api_key", "Realtime API key", "Empty = the key of a section that uses the same service"),
        F("model", "Model that judges pauses", "Empty = simple rules"),
        F("base_url", "Its API address", "Empty = the model service"),
        F("api_key", "Its API key", "Empty = the key of the same service"),
        F("done_percent", "You count as done above", "Lower = answers sooner, but interrupts more", 5, 95, unit="%"),
        F("timeout_ms", "Wait for the judgement", "", 300, 10000, unit="ms"),
        F("peek_seconds", "Length of a quick check", "", 3, 30, unit="s"),
        F("peeks_per_minute", "Quick checks per minute", "", 1, 120),
        F("stt_base_url", "Quick checks: API address", "Empty = as in Speech to text"),
        F("stt_api_key", "Quick checks: API key"),
        F("stt_model", "Quick checks: model"),
    ]),
    ("elevenlabs", "voice", "ElevenLabs voice", [
        F("enabled", "Use ElevenLabs"),
        F("api_key", "API key"),
        F("voice_id", "Voice id", "Empty = the first voice of the account"),
        F("model", "Model"),
        F("language", "Language", "Empty = detected from the text"),
        F("stream", "Stream the voice in phone calls", "Sounds sooner and flows better. Needs a v3 or v4 model"),
        F("stream_web", "Stream the voice in calls on this page", "The same for the web call. Off = sentence by sentence"),
        F("fallback", "Local voice when it fails"),
        F("monthly_chars", "Own monthly limit", "0 = only the limit of ElevenLabs", 0, 100000000, unit="characters"),
    ]),
    ("edge_tts", "voice", "Edge voice", [
        F("enabled", "Use the free Edge voice"),
        F("rate", "Speed", "+10%, -5%..."),
        F("pitch", "Pitch", "+0Hz, -10Hz..."),
        F("fallback", "Local voice when it fails"),
    ]),
    ("stt", "voice", "Local Whisper", [
        F("model", "Model", "tiny, base, small, medium, large-v3...", restart=True),
        F("device", "Device", "", choices=[["cpu", "CPU"], ["cuda", "NVIDIA GPU"], ["auto", "Automatic"]], restart=True),
        F("compute_type", "Precision", "", choices=[["int8", "int8 (fast)"], ["int8_float16", "int8 + float16"], ["float16", "float16 (GPU)"], ["float32", "float32"]], restart=True),
    ]),
    ("tts", "voice", "Local voice (Kokoro)", [
        F("voice", "Voice", "af_sarah, am_adam...", restart=True),
        F("lang", "Language", "en-us, en-gb...", restart=True),
    ]),
    ("wake", "voice", "Wake word", [
        F("aliases", "Other spellings", "What Whisper may hear instead, comma separated"),
        F("oww_model", "openwakeword model"),
        F("input_device", "Microphone", "Empty = the default one"),
        F("followup_seconds", "Listen on after a reply", "", 0, 60, unit="s"),
    ]),
    ("signal", "connections", "Signal", [
        F("enabled", "Chat over Signal", restart=True),
        F("account", "Daemon's number", "The one signal-cli is registered with", restart=True),
        F("allowed", "Who may talk to Daemon", "Numbers or Signal ids, comma separated", restart=True),
        F("max_age", "Ignore messages older than", "Sent while Daemon was off", 30, 86400, unit="s"),
    ]),
    ("notify", "connections", "Address and phone calls (Twilio)", [
        F("base_url", "Address of the dashboard", "https://... as your phone reaches it"),
        F("timezone", "Time zone", "Europe/Istanbul. Empty = the server's"),
        F("twilio_sid", "Twilio account SID"),
        F("twilio_token", "Twilio token"),
        F("twilio_from", "Twilio number"),
        F("twilio_to", "Your phone"),
        F("twilio_language", "Language of the call", "en-US, tr-TR..."),
        F("twilio_voice", "Twilio voice"),
        F("twilio_reminders", "Ring for reminders"),
        F("twilio_fallback", "Ring when Signal does not work", "For reminders, events and alerts"),
        F("twilio_max_per_hour", "Calls per hour at most", "", 1, 3600),
        F("twilio_ring_seconds", "Let it ring", "", 1, 3600, unit="s"),
    ]),
    ("phone", "connections", "Conversations on the phone", [
        F("enabled", "Talk to Daemon in a call", restart=True),
        F("public_url", "Public address", "https://...ts.net:8443, only for Twilio and webhooks"),
        F("port", "Local port", "", 1, 65535, restart=True),
        F("live", "Realtime speech-to-text", "Uses the model of Live conversation"),
        F("cues", "Listener sounds"),
        F("answer_wait_ms", "Wait after you pick up", "When Daemon calls you. It starts sooner when you say hello", 300, 10000, unit="ms"),
        F("max_talk_seconds", "Longest you may talk at once", "", 10, 600, unit="s"),
        F("max_minutes", "Longest call", "", 1, 240, unit="min"),
        F("silence_seconds", "Hang up after silence", "", 5, 600, unit="s"),
    ]),
    ("spotify", "connections", "Spotify", [
        F("client_id", "Client id", "developer.spotify.com/dashboard"),
        F("client_secret", "Client secret"),
    ]),
    ("spotify_aliases", "connections", "Spotify names", [
        F("", "Your names for playlists", "One per line: my favorites = https://open.spotify.com/playlist/...", kind="map")]),
    ("app_aliases", "connections", "App names", [
        F("", "Your names for open_app", "One per line: browser = firefox", kind="map")]),
    ("satellite", "connections", "Laptop agent", [
        F("enabled", "The laptop does microphone and desktop", restart=True),
        F("tools", "Tools that run on the laptop", "Comma separated", kind="list"),
    ]),
    ("search", "tools", "Web search", [
        F("provider", "Search engine", "", choices=[["auto", "Automatic"], ["brave", "Brave"], ["searxng", "SearXNG"], ["ddg", "DuckDuckGo"]]),
        F("brave_key", "Brave API key"),
        F("searxng_url", "SearXNG address"),
        F("results", "Results for the model", "", 1, 10),
        F("region", "DuckDuckGo region", "tr-tr, us-en..."),
    ]),
    ("workspace", "tools", "Workspace and browser", [
        F("enabled", "Daemon's own container", "Needs python workspace_setup.py once"),
        F("block_lan", "Close the home network to it"),
        F("cmd_timeout", "Time for a command", "", 5, 600, unit="s"),
    ]),
    ("computer", "tools", "Mouse and keyboard", [
        F("max_actions", "Actions per answer", "", 1, 200),
        F("settle_seconds", "Longest wait after an action", "It goes on as soon as the screen stops changing", 0, 10, 0.1, unit="s"),
        F("approval_delay", "Wait after your OK", "", 0, 10, 0.1, unit="s"),
        F("coords", "Positions", "", choices=[["auto", "Automatic"], ["pixels", "Pixels"], ["1000", "0-1000 grid"]]),
        F("blocked_keys", "Keys it may not press", "Comma separated", kind="list"),
        F("live_model", "Model of control mode", "Empty = the main model. Has to see pictures and be fast"),
        F("live_early", "Start before the sentence is over", "Only what can be undone"),
        F("live_idle_minutes", "Control mode ends after", "Without a word or an action", 0.5, 120, 0.5, unit="min"),
        F("live_max_actions", "Actions for one order", "", 1, 500),
        F("live_px", "Size of its pictures", "Smaller = faster", 640, 2560, unit="px"),
        F("live_coords", "Positions of that model", "", choices=[["auto", "Automatic"], ["pixels", "Pixels"], ["1000", "0-1000 grid"]]),
        F("live_shift", "Correction of its clicks", "right,down in thousandths. python control_test.py tells it"),
    ]),
    ("memory", "memory", "Learning", [
        F("learn", "Learn from finished chats", "Keeps what was missed while talking. You see it under Learned lately"),
        F("tidy", "Tidy up at night", "Doubled and outdated facts that Daemon saved move to Earlier"),
    ]),
    ("search", "memory", "Search by meaning", [
        F("embedding_model", "Model", "auto = Qwen3 Embedding on OpenRouter, off = search by words"),
        F("embedding_base_url", "API address", "Empty = the model service"),
        F("embedding_api_key", "API key", "Empty = the key of the model service"),
    ]),
    ("uploads", "files", "Files you send", [
        F("dir", "Folder", "Empty = ~/Documents/Daemon/uploads"),
        F("max_chars", "Text of a file for the model", "", 1, 1000000, unit="characters"),
    ]),
    ("jobs", "care", "Background jobs", [
        F("enabled", "Background jobs"),
        F("max_running", "At the same time", "", 1, 6),
        F("timeout_minutes", "Stop a job after", "", 1, 240, unit="min"),
        F("max_steps", "Rounds per job", "", 1, 60),
        F("tools", "Tools of jobs", "Comma separated. Tools that ask first are left out", kind="tools"),
    ]),
    ("triggers", "care", "Event triggers", [
        F("enabled", "Event triggers", "Make them under Tasks"),
        F("max_per_hour", "Events per hour at most", "", 1, 1000),
        F("public_hooks", "Webhooks from the internet", "Also on the public address of the phone calls"),
        F("github_token", "GitHub token", "Optional: private repositories, more requests"),
    ]),
    ("calendar", "care", "Morning plan", [
        F("briefing", "Send the plan of the day"),
        F("briefing_time", "Time", kind=TIME),
        F("briefing_call", "Ring and read it to me"),
        F("briefing_skip_empty", "Not on empty days"),
    ]),
    ("care", "care", "Alerts", [
        F("watch_minutes", "Look every", "", 1, 1440, unit="min"),
        F("laptop_grace_minutes", "Laptop agent may be away", "", 1, 1440, unit="min"),
        F("credit_alert_usd", "Low OpenRouter balance", "Alert below this", 0, 1000, unit="$"),
        F("daily_spend_usd", "Cost of one day", "Alert above this. 0 = off", 0, 1000, unit="$"),
        F("alert_repeat_hours", "Repeat an alert after", "", 1, 336, unit="h"),
    ]),
    ("care", "care", "What you said you would do", [
        F("promises", "Ask about it", "\"I'll look at it tomorrow\": Daemon asks once, that evening. The list is in Tasks"),
        F("promise_time", "Ask at", "", kind=TIME),
    ]),
    ("care", "care", "Speaks up by itself", [
        F("ideas", "Tell me what it notices", "It looks at your calendar, plans, memory and recent messages together. Every idea is in Tasks, with what it rests on",
          choices=[["off", "Off"], ["watch", "Only list it in Tasks"], ["on", "Tell me at a good moment"]]),
        F("ideas_act", "Small steps without asking", "A reminder or a calendar entry. You are told and can undo it"),
        F("ideas_quiet_time", "Quiet from", kind=TIME),
        F("ideas_morning_time", "Until", kind=TIME),
    ]),
    ("care", "care", "Evening summary", [
        F("evening", "Send a summary in the evening", "What was today, what is open, what tomorrow brings"),
        F("evening_time", "Time", kind=TIME),
        F("evening_call", "Ring and say it"),
    ]),
    ("care", "care", "Reminders until done", [
        F("nag_minutes", "Remind again after", "", 1, 720, unit="min"),
        F("nag_times", "At most", "", 1, 50, unit="times"),
        F("nag_call", "Also ring at time number", "Once. 0 = never", 0, 50),
    ]),
]

# section -> the dictionary the rest of Daemon reads
LIVE = {"signal": "signal_cfg", "phone": "phone_cfg", "calendar": "calendar_cfg", "workspace": "workspace_cfg"}


def live(section):
    return getattr(model_config, LIVE.get(section, section))


def kind_of(section, f):
    if f["kind"]:
        return f["kind"]
    if model_config.is_private_field(section, f["name"]):
        return "secret"
    d = model_config.DEFAULTS[section][f["name"]]
    return "choice" if f["choices"] else "bool" if isinstance(d, bool) else "int" if isinstance(d, int) else "float" if isinstance(d, float) else "text"


def find(section, name):
    for s, _tab, _title, fields in GROUPS:
        for f in fields:
            if s == section and f["name"] == name:
                return f
    return None


def view():
    out = []
    for section, tab, title, fields in GROUPS:
        rows = []
        for f in fields:
            k = kind_of(section, f)
            r = {**{a: b for a, b in f.items() if b not in (None, "", False)}, "name": f["name"], "kind": k}
            if k == "map":
                r["value"] = dict(live(section))
            else:
                v = live(section)[f["name"]]
                r["value"] = bool(v) if k == "secret" else list(v) if isinstance(v, list) else v      # a secret is never sent: only whether it is set
                d = model_config.DEFAULTS[section][f["name"]]
                if k != "secret":
                    r["default"] = d
            rows.append(r)
        out.append({"section": section, "tab": tab, "title": title, "fields": rows})
    return out


def check(section, name, v):
    """The value to store. ValueError when it does not fit."""
    f = find(section, name)
    if f is None:
        raise ValueError(f"{section}.{name} cannot be changed here")
    k, label = kind_of(section, f), f["label"]
    if k == "bool":
        if not isinstance(v, bool):
            raise ValueError(f"{label}: true or false")
        return v
    if k in ("int", "float"):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or (k == "int" and v != int(v)):
            raise ValueError(f"{label}: a {'whole ' if k == 'int' else ''}number is needed")
        if not f["lo"] <= v <= f["hi"]:
            raise ValueError(f"{label}: from {f['lo']} to {f['hi']}")
        return int(v) if k == "int" else float(v)
    if k == "choice":
        if v not in [c[0] for c in f["choices"]]:
            raise ValueError(f"{label}: not one of the choices")
        return v
    if k in ("list", "tools"):
        items = [str(x).strip() for x in (v if isinstance(v, list) else str(v).split(",")) if str(x).strip()][:100]
        if k == "tools":
            import tools
            bad = [x for x in items if tools.canonical(x) not in tools.available_functions]
            if bad:
                raise ValueError(f"{label}: there is no tool called {bad[0]}")
        return items
    if k == "map":
        if not isinstance(v, dict) or len(v) > 200:
            raise ValueError(f"{label}: one name = value per line")
        return {str(a).strip().lower()[:80]: str(b).strip()[:500] for a, b in v.items() if str(a).strip() and str(b).strip()}
    if not isinstance(v, str) or len(v) > 1000 or any(ord(c) < 32 for c in v):
        raise ValueError(f"{label}: one line of text")
    v = v.strip()
    if k == TIME:
        import re
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v):
            raise ValueError(f"{label}: like 08:00")
    if v and name.endswith("_url") and not v.startswith(("http://", "https://", "ws://", "wss://")):
        raise ValueError(f"{label}: must start with https://")
    if section == "notify" and name == "timezone" and v:
        from zoneinfo import ZoneInfo
        try:
            ZoneInfo(v)
        except Exception:
            raise ValueError(f"{label}: like Europe/Istanbul") from None
    return v
