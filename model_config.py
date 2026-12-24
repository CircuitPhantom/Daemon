"""Daemon settings, stored persistently in config.yaml.

- You can edit config.yaml by hand. Changes apply on the next message, even while the server runs
  (except the stt and tts sections, which need a restart).
- Changes made from the web UI or the terminal are written to the same file with save().
- Other modules keep using these as before:
    model_config.llm["model"], .think, .system_prompt, .available_tools
  New: .notify (timezone and phone call settings used by scheduler.py)
"""
import os
import re
import shutil
import tempfile
import threading
from pathlib import Path

import yaml

import tools

CONFIG_PATH = Path(os.environ.get("DAEMON_CONFIG") or Path(__file__).with_name("config.yaml"))
ENV_PATH = Path(os.environ.get("DAEMON_ENV") or CONFIG_PATH.with_name(".env"))     # secrets: keys, tokens (see _resolve_env)

DEFAULT_PROMPT = """You are a voice and chat assistant running on the user's Linux computer.

Rules:
- Give clear, technical and relevant answers.
- Answer the question, without leaving the topic.
- Your answers are spoken aloud. Keep them short (1-3 sentences), plain text only: no markdown, lists, tables or emoji.
- When reporting command output, summarize the key points instead of repeating it.
"""

DEFAULTS = {
    "think": True,                    # show the model's reasoning when it sends it
    "tools": [],                      # enabled tools (keys of tools.available_functions)
    "stt": {"model": "small", "device": "cpu", "compute_type": "int8"},
    "tts": {"voice": "af_sarah", "lang": "en-us"},
    # Scheduled tasks: results come as Signal messages (see "signal" below), optionally a phone call.
    "notify": {
        "base_url": "",               # how your phone reaches the dashboard, e.g. https://mypc.tailnet.ts.net
        "timezone": "",               # e.g. "Europe/Berlin"; empty = this computer's time zone
        # Phone call for [CALL] tasks (twilio_call.py). Leave empty to disable.
        "twilio_sid": "",
        "twilio_token": "",
        "twilio_from": "",            # your Twilio number, e.g. "+15551234567" (keep the quotes)
        "twilio_to": "",              # the phone to ring, e.g. "+905551234567" (keep the quotes)
        "twilio_language": "en-US",   # language of the spoken text, e.g. tr-TR
        "twilio_voice": "alice",
        "twilio_reminders": False,    # also ring for reminders
        "twilio_fallback": True,      # ring when a reminder, event or alert cannot be delivered on Signal
        "twilio_max_per_hour": 6,     # most phone calls Daemon places in an hour (guards against a runaway task)
        "twilio_ring_seconds": 30,    # how long the phone rings before Daemon gives up
    },
    # Your own names for open_app: "what you say": "command to run". Arguments are allowed.
    "app_aliases": {},                # e.g. {"spotify": "spotify-launcher", "browser": "firefox"}
    # spotify_play finds songs by name with the Spotify Web API (free app at developer.spotify.com/dashboard).
    "spotify": {"client_id": "", "client_secret": ""},
    # Your own names for spotify_play: "what you say": Spotify link or URI (Share > Copy link). No login needed.
    "spotify_aliases": {},            # e.g. {"my favorites": "https://open.spotify.com/playlist/...", "liked songs": "spotify:collection:tracks"}
    # Wake word on this computer's microphone (see wakeword.py). Replies play on this computer's speakers.
    "wake": {
        "enabled": False,
        "engine": "whisper",          # whisper: any phrase, more CPU | openwakeword: pretrained model, light
        "phrase": "hey daemon",       # whisper engine: what to say
        "aliases": "daemon, demon, damon, damian, diamond",   # other ways Whisper may write the name
        "oww_model": "hey_jarvis",    # openwakeword engine: model name or path to a .onnx file
        "input_device": "",           # empty = default microphone (see: python -m sounddevice)
        "followup_seconds": 6,        # after a reply, listen this long for a follow-up without the wake word
    },
    # Chat over Signal through signal-cli (see signal_bot.py). Needs: enabled, account, allowed.
    "signal": {
        "enabled": False,
        "account": "",                # the number signal-cli is registered with, e.g. "+15551234567"
        "allowed": "",                # who may talk to Daemon, comma separated: your number or Signal UUID
        "cli": "signal-cli",
        "max_age": 600,               # ignore messages older than this many seconds (sent while Daemon was off)
        "data_dir": "",               # where signal-cli keeps its files; empty = ~/.local/share/signal-cli
    },
    # Phone calls you can talk in (see phone_bridge.py). Needs the notify.twilio_* settings and a public address.
    "phone": {
        "enabled": False,
        "public_url": "",             # https address Twilio can reach, e.g. "https://mypc.tailnet.ts.net:8443"
        "port": 8001,                 # local port of the bridge; expose only this one, not the dashboard
        "max_minutes": 10,            # a call hangs up after this long
        "silence_seconds": 30,        # ...or after this long without anyone talking
        "speech_level": 0.020,        # how loud counts as you talking (0.01 = very sensitive, 0.03-0.05 = only clear speech)
        "noise_mult": 4.0,            # ...and at least this many times the line noise. Raise it if the line is noisy
        "min_speech_ms": 120,         # speech must last this long to count (short clicks and noise are ignored)
        "barge_ms": 500,              # how long you must talk over the reply to interrupt it
        "answer_wait_ms": 2500,       # when Daemon rings you: silence after you pick up, until the phone is at your ear. A "hello" from you
                                      # ends it sooner
        "live": True,                 # with live_voice.realtime_model set: the words arrive while you talk (no wait for the
                                      # transcription) and a pause for thought is told apart from the end of what you say
        "cues": True,                 # ...and Daemon says "mm-hmm" / "hmm, let me see" in a call too (live_voice.backchannels)
        "max_talk_seconds": 120,      # one turn of yours may be this long
    },
    # The model: any cloud API that speaks the OpenAI format (see llm.py)
    "llm": {
        "base_url": "https://api.anthropic.com/v1",   # Groq: https://api.groq.com/openai/v1, NVIDIA: https://integrate.api.nvidia.com/v1
        "api_key": "",                # keep config.yaml private
        "model": "claude-sonnet-5-5",
        "timeout": 60,                # seconds to wait for the cloud
        "retries": 2,                 # repeat a request this often after an overload (429, 503...) or a lost connection
        "fallback_models": "",        # comma separated: used when the model stays overloaded or is down (same service)
        "voice_model": "",            # own models for spoken turns, background jobs, scheduled tasks and the summaries of
        "jobs_model": "",             # long chats; empty = model. OpenRouter: "name:nitro" = its fastest provider
        "tasks_model": "",
        "summary_model": "",
        "vision_model": "",           # answers requests with pictures when the model cannot look at them
        "management_key": "",         # OpenRouter only, optional: shows the balance of the account. .env: DAEMON_LLM_MANAGEMENT_KEY
    },
    # ElevenLabs voice instead of the local Kokoro voice, with automatic fallback (see elevenlabs_tts.py)
    "elevenlabs": {
        "enabled": False,
        "api_key": "",                # elevenlabs.io > Developers > API Keys. Keep config.yaml private
        "voice_id": "",               # empty = the first voice of your account
        "model": "eleven_flash_v2_5", # fast and cheap (0.5 credit per character); eleven_multilingual_v2 = 1 credit
        "language": "",               # e.g. "tr"; empty = detected from the text
        "local_only": False,          # the dashboard switch: always use the local voice
        "fallback": True,             # when ElevenLabs fails or the credits run out use the local voice
        "stream": True,               # phone calls: the sound starts while the sentence is still being made (eleven_stream.py; needs an
                                      # eleven_v3 / eleven_v4 model). false = sentence by sentence
        "stream_web": True,           # the same for calls on the page
        "monthly_chars": 0,           # your own cap of characters per month (0 = only ElevenLabs' own limit)
        "audio_tags_use": "normal",   # how often the model uses them: "rare", "normal" or "lively"
        "audio_tags": False,          # true = the model may write [laughs], [sighs], [whispering]... and ElevenLabs acts them out. Needs a
                                      # model that understands them. Always on for models with "v3" or "v4" in the name (eleven_v4_turbo)
    },
    # Speech-to-text in the cloud (Groq, OpenAI...), local Whisper as fallback (see cloud_stt.py)
    "stt_cloud": {
        "enabled": False,
        "provider": "openai",         # openai: the API below (Groq, OpenAI...). elevenlabs: ElevenLabs Scribe (elevenlabs.api_key)
                                      # for your turns; the API below is then the backup and does the quick live checks
        "elevenlabs_model": "scribe_v3",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key": "",                # Groq: console.groq.com > API Keys. Keep config.yaml private
        "model": "whisper-large-v3-turbo",
        "language": "",               # "tr", "en"... empty = detected
        "timeout": 20,                # seconds
    },
    # Laptop agent (daemon-agent.py): when Daemon runs on a server, the laptop does the microphone/wake word and the
    # desktop tools. Turn it on with: python satellite_setup.py
    "satellite": {
        "enabled": False,             # true on the SERVER. The server's own microphone/wake word is then not used
        "token": "",                  # secret shared with the agent (written by satellite_setup.py)
        "tools": ["system_info", "media_control", "volume", "clipboard_read", "clipboard_write", "open_url", "open_app", "spotify_open",
                  "screen_grab"],              # screen_input (mouse/keyboard) is not here on purpose: add it yourself and start the agent with --allow screen_input
    },
    # How far one message may go (agent.py, tools.py, conversation.py). Jobs have their own jobs.max_steps, the computer
    # tool its computer.max_actions, ws_run its workspace.cmd_timeout.
    "limits": {
        "max_rounds": 6,              # model rounds per message (each round can call several tools)
        "browser_rounds": 30,         # rounds once the browser tool is used in the message (one round per click/type)
        "tool_timeout": 90,           # seconds a tool may take before it is abandoned (ws_run: its own time limit + 45 s)
        "tool_output": 4000,          # characters of a tool result the model sees
        "command_timeout": 20,        # seconds for execute_command
        "fetch_timeout": 15,          # seconds for fetch_url
        "spoken_sentences": 12,       # sentences of a reply read out loud; "continue" reads the rest
        "history_turns": 20,          # exchanges of a chat the model sees word for word; older ones are summarised
        "history_chars": 60000,       # ...or fewer when they are longer than this together (about 4 characters = 1 token)
        "task_rounds": 6,             # model rounds of a scheduled task (browser_rounds once it uses the browser)
        "task_timeout": 300,          # seconds a scheduled task may take (three times that when it has ws_run or browser)
        "task_catchup_hours": 6,      # a task missed while the server was off runs at start if it is at most this late (0 = never)
    },
    # Daemon's own Linux workspace on the server (workspace.py): a Podman container with Python, Node, ffmpeg... and a
    # headless browser, for the ws_run and browser tools. Set up with: python workspace_setup.py
    "workspace": {
        "enabled": False,
        "engine": "podman",
        "image": "localhost/daemon-workspace",
        "container": "daemon-ws",
        "dir": "",                    # the container's /work on the server; empty = <Daemon folder>/workspace
        "port": 8765,                 # the browser service, on 127.0.0.1 only
        "token": "",                  # written to .env as DAEMON_WORKSPACE_TOKEN by workspace_setup.py
        "memory": "2g",               # limits of the container
        "cpus": "2",
        "block_lan": True,            # the container reaches the internet but not your home network (needs nftables on the server)
        "cmd_timeout": 60,            # seconds a ws_run command may take unless the model asks for more (max 600)
    },
    # Live voice on the web call (live_voice.py): while you talk the page asks the server, at each short pause, whether you
    # are done or only thinking, and whether a "mm-hmm" fits there; a short sound said over Daemon's voice ("mm-hmm", a
    # cough) no longer cuts it off. The page has its own switches (Live listening, Listener sounds) in the settings.
    "live_voice": {
        "enabled": True,
        "backchannels": True,         # false: never say "mm-hmm" / "right" while you talk, whatever the page asks
        "model": "",                  # what judges the pauses: nvidia/nemotron-3.5-decision-8b (a decision model, on NVIDIA like llm),
                                      # or a small chat model such as llama-3.1-8b-instant (Groq).
                                      # Empty = simple rules only (works, but guesses worse when a sentence is finished)
        "base_url": "",               # empty = the llm base_url for a decision model, else the stt_cloud base_url
        "api_key": "",                # empty = the llm / stt_cloud key of the same service. .env: DAEMON_LIVE_VOICE_API_KEY
        "done_percent": 60,           # decision model: you count as done above this chance (lower = answers sooner)
        "timeout_ms": 1500,           # a slower answer is ignored (the pause is over by then)
        "peek_seconds": 10,           # only the end of what you said goes to the quick checks (saves the speech-to-text limit)
        "realtime_service": "openrouter",   # elevenlabs: Scribe straight from ElevenLabs with its credits (elevenlabs.api_key), what is set
                                      # below is then the backup. openrouter: only what is set below
        "turn_guess": False,          # Scribe v3 Live's own guess that you are done, written to the log next to the judgement of `model`
                                      # (only to compare them, it decides nothing). Needs realtime_service: elevenlabs
        "realtime_model": "",         # realtime speech-to-text while you talk (live_stt.py), e.g. elevenlabs/scribe-v3-live. Empty = off
        "realtime_url": "wss://openrouter.ai/api/alpha/realtime",
        "realtime_api_key": "",       # empty = the key of a section that already uses the same service (e.g. llm on OpenRouter)
        "stt_base_url": "",           # own speech-to-text for the quick checks (an /audio/transcriptions API, e.g. Groq for speed);
        "stt_api_key": "",            # empty = stt_cloud's. .env: DAEMON_LIVE_VOICE_STT_API_KEY, or ${DAEMON_STT_CLOUD_API_KEY}
        "stt_model": "",              # empty = stt_cloud.model
        "peeks_per_minute": 12,       # cap on the quick transcriptions; they share the speech-to-text rate limit with the real turns
        "early": True,                # start writing the answer while it is still being decided whether you are done (early.py):
                                      # answers come sooner, for some extra tokens when you go on after all
        "match_tone": True,           # whisper and it whispers back; talk fast and it keeps it short (voice_tone.py)
        "only_my_voice": False,       # leave out other voices (TV, other people) once it has learned yours (speaker.py)
        "voice_match": 40,            # ...how alike a voice must be to count as yours, in percent (lower = lets more through)
        "finish": True,               # you hang up while it is still working: it goes on, and the answer comes on Signal
        "camera": True,               # the camera button in a web call (live_camera.py)
        "camera_px": 1280,            # longer side of the pictures it sends; smaller = cheaper and faster, but less detail
    },
    # Looking after itself (routines.py, monitor.py): alerts on Signal, a weekly memory check, extras in the morning plan
    "care": {
        "watchdog": True,             # tell me on Signal when something is wrong (disk, backup, Tailscale, laptop agent, old page)
        "watch_minutes": 5,           # how often to look
        "disk_free_percent": 10,      # alert below this much free disk
        "backup_max_hours": 36,       # alert when the newest backup in ~/daemon-backups is older (only if that folder exists)
        "laptop_grace_minutes": 10,   # the laptop agent may be offline this long before it counts as a problem
        "credit_alert_usd": 1,        # alert when less than this many dollars are left on OpenRouter (see llm.management_key)
        "daily_spend_usd": 0,         # alert when the model costs more than this in one day (0 = off)
        "alert_repeat_hours": 6,      # an unsolved problem is repeated after this many hours
        "memory_review": True,        # weekly Signal message about duplicate or very old memories
        "memory_review_day": 6,       # 0 = Monday ... 6 = Sunday
        "memory_review_time": "10:00",
        "briefing_extras": True,      # the morning plan also lists today's reminders and what you saved in the inbox yesterday
        "promises": True,             # notices "I'll look at it tomorrow" and asks once, that evening, whether you did (promises.py)
        "promise_time": "19:30",
        "nag_minutes": 10,            # reminders that repeat until you say "done": every so many minutes...
        "nag_times": 6,               # ...at most this often
        "nag_call": 3,                # ...and from this time on the phone rings too, once (0 = never; needs notify.twilio_*)
        "evening": False,             # an evening message: what was today, what is open, what tomorrow brings
        "evening_time": "21:30",
        "evening_call": False,        # ring and say it
        "ideas": "off",               # Daemon speaks up by itself (initiative.py): off, watch (only lists what it would have said), on
        "ideas_act": True,            # it may set a reminder or a calendar entry by itself (you can undo it), everything else it asks
        "ideas_quiet_time": "22:30",  # from here...
        "ideas_morning_time": "08:00",  # ...to here it says nothing
        "briefing_city": "",          # a city name adds the weather to the morning plan (wttr.in), empty = no weather
    },
    # Web search for the web_search tool (see search.py)
    "search": {
        "provider": "auto",           # auto = Brave if brave_key is set, else SearXNG if searxng_url is set, else DuckDuckGo. Or: brave / searxng / ddg
        "brave_key": "",              # free key (about 2000 searches a month): brave.com/search/api
        "searxng_url": "",            # your own SearXNG, e.g. http://127.0.0.1:8080
        "results": 5,                 # results given to the model (1-10)
        "region": "",                 # DuckDuckGo region, e.g. tr-tr or us-en
        # Search by meaning in earlier chats, memories and the inbox (semsearch.py, the search_past tool)
        "embedding_model": "auto",    # auto = qwen/qwen3-embedding-8b when the llm is on OpenRouter; "off", or a model name
        "embedding_base_url": "",     # empty = llm.base_url
        "embedding_api_key": "",      # empty = llm.api_key
    },
    # Background jobs: "/job research X" runs in the background and the result comes to you on Signal (see jobs.py)
    "jobs": {
        "enabled": True,
        "max_running": 2,             # at the same time; more wait in line
        "timeout_minutes": 15,        # a job that takes longer is stopped
        "max_steps": 14,              # model calls per job
        "tools": ["web_search", "fetch_url", "read_file", "list_directory", "search_files", "search_text", "system_info",
                  "get_time", "calculate", "calendar_list", "inbox_search", "inbox_recent", "inbox_add"],
                                      # jobs never ask for approval, so tools in security.confirm_tools are left out even if listed
    },
    # The model using your mouse and keyboard through the laptop agent (see tools.computer). Off until you turn it on in two places:
    # the `computer` tool in Settings > Tools, and `--allow screen_input` when starting daemon-agent.py
    "computer": {
        "max_actions": 30,            # per turn; the first action asks for your OK for the whole turn
        "settle_seconds": 0.8,        # wait after an action before the new screenshot
        "approval_delay": 1.5,        # seconds to wait after you approve, before the first action (time to let go of the mouse)
        "blocked_keys": ["ctrl+alt+delete", "ctrl+alt+backspace", "super+l"],   # key combinations the model may not press
        "coords": "auto",             # how the model gives positions: pixels, 1000 (a 0-1000 grid: Nemotron VL, Qwen3-VL, GLM-V,
                                      # UI-TARS are trained that way) or auto (1000 for those models, pixels for the rest)
        # Control mode (control.py, hands.py): Daemon works on the laptop while you talk
        "live_model": "",             # empty = llm.model. It has to see pictures and answer fast: python control_test.py measures it
        "live_coords": "auto",        # like coords, for that model
        "live_shift": "0,0",          # correction right,down in thousandths of the picture (control_test.py tells)
        "live_px": 1280,              # longer side of the pictures: smaller = faster, but small text gets hard to read
        "live_idle_minutes": 3,       # without a word or an action it switches itself off
        "live_early": True,           # start before the sentence is over (only what can be undone)
        "live_max_actions": 60,       # for one order
    },
    # Photos and files sent from the dashboard and Signal (see uploads.py)
    "uploads": {
        "enabled": True,
        "dir": "",                    # empty = ~/Documents/Daemon/uploads
        "max_mb": 20,                 # per file
        "max_chars": 12000,           # of a file's text given to the model
        "vision": "auto",             # auto / true / false: the model can look at photos (auto: Gemini and other known vision models)
    },
    # Free Microsoft Edge neural voice, after ElevenLabs and before the local one (see edge_voice.py)
    "edge_tts": {
        "enabled": False,
        "voice": "en-US-AriaNeural",
        "rate": "+0%",
        "pitch": "+0Hz",
        "primary": False,             # true = Edge before ElevenLabs (dashboard: Voice engine)
        "fallback": True,             # false = stay silent instead of switching to the local voice
    },
    # PIN lock for the dashboard (see auth.py). Set the PIN in Settings or with set_pin.py.
    "auth": {
        "enabled": False,             # false = no PIN asked. If you are ever locked out, set this to false here
        "pin_hash": "",               # written by set_pin.py / the dashboard
        "secret": "",                 # signs the login cookie; changes with the PIN
    },
    # Calendar (calendar.json, edited in the dashboard or by the model; see agenda.py)
    "calendar": {
        "briefing": False,            # every day at briefing_time: Signal message with the plan of the day
        "briefing_time": "08:00",     # HH:MM in notify.timezone
        "briefing_call": True,        # ...and ring you so the plan is read aloud (needs notify.twilio_*)
        "briefing_skip_empty": True,  # stay quiet on days with nothing planned
    },
    # Your OK before risky tools run, and the log of every tool call (see toolguard.py)
    "security": {
        "confirm": True,              # ask before the confirm_tools run (dashboard buttons, or "yes"/"no" on Signal)
        "confirm_tools": ["execute_command", "write_file", "send_file", "screenshot"],
        "confirm_seconds": 90,        # no answer in time = not run
        "outside": True,              # text from web pages, files and other services cannot make Daemon do things by itself (outside.py)
    },
    # Tools of other programs and services (mcp_client.py, Settings > MCP). servers: name -> {url, headers} or {command, args, env}
    "mcp": {"enabled": True, "servers": {}},
    # "When this happens, do that" (triggers.py, dashboard > Tasks). The triggers themselves are in triggers.json
    "triggers": {
        "enabled": True,
        "max_per_hour": 30,           # all triggers together: more than this is not acted on (a page that changes all the time)
        "public_hooks": False,        # webhooks also answer on the public address of phone.public_url (for GitHub and others)
        "github_token": "",           # optional: more requests, and your private repositories. .env: DAEMON_TRIGGERS_GITHUB_TOKEN
    },
    # Persistent memory for chats (memory.json). Scheduled tasks never use it.
    "memory": {
        "enabled": True,              # add saved notes to the system prompt of chats
        "auto_save": True,            # let the model save/forget notes with tools
        "learn": True,                # when a chat is over, keep what was missed while talking (learn.py)
        "tidy": True,                 # at night: doubled and outdated facts that Daemon saved itself move to "Earlier"
    },
}

# ── Runtime values (other modules read and modify these) ──
think = DEFAULTS["think"]
system_prompt = {"role": "system", "content": DEFAULT_PROMPT.strip()}   # same dict, updated in place
available_tools = []                                                    # same list, updated in place
stt = dict(DEFAULTS["stt"])
tts = dict(DEFAULTS["tts"])
notify = dict(DEFAULTS["notify"])
memory = dict(DEFAULTS["memory"])
wake = dict(DEFAULTS["wake"])
signal_cfg = dict(DEFAULTS["signal"])
phone_cfg = dict(DEFAULTS["phone"])
calendar_cfg = dict(DEFAULTS["calendar"])
auth_cfg = dict(DEFAULTS["auth"])
elevenlabs = dict(DEFAULTS["elevenlabs"])
stt_cloud = dict(DEFAULTS["stt_cloud"])
edge_tts = dict(DEFAULTS["edge_tts"])
uploads = dict(DEFAULTS["uploads"])
care = dict(DEFAULTS["care"])
search = dict(DEFAULTS["search"])
jobs = {**DEFAULTS["jobs"], "tools": list(DEFAULTS["jobs"]["tools"])}
computer = {**DEFAULTS["computer"], "blocked_keys": list(DEFAULTS["computer"]["blocked_keys"])}
security = {**DEFAULTS["security"], "confirm_tools": list(DEFAULTS["security"]["confirm_tools"])}
satellite = {**DEFAULTS["satellite"], "tools": list(DEFAULTS["satellite"]["tools"])}
limits = dict(DEFAULTS["limits"])
workspace_cfg = dict(DEFAULTS["workspace"])
live_voice = dict(DEFAULTS["live_voice"])
mcp = {"enabled": True, "servers": {}}
triggers = dict(DEFAULTS["triggers"])
llm = dict(DEFAULTS["llm"])

READ_ONLY = ["read_file", "list_directory", "search_files", "search_text", "fetch_url", "web_search",
             "system_info", "get_time", "calculate", "calendar_list", "inbox_search", "inbox_recent", "search_past"]
DEFAULT_PROFILES = {
    "Off": [],
    "Read only": READ_ONLY,
    "Assistant": READ_ONLY + ["remind_me", "list_reminders", "cancel_reminder", "send_message", "call_me", "calendar_add",
                                  "calendar_update", "calendar_delete", "write_file", "send_file", "inbox_add", "inbox_search", "inbox_recent",
                                  "inbox_delete", "start_job", "show_card", "show_app", "undo", "make_tool", "add_trigger", "list_triggers", "remove_trigger", "scheduled_task"],
    "Desktop": READ_ONLY + ["remind_me", "list_reminders", "cancel_reminder", "media_control", "volume",
                            "clipboard_read", "clipboard_write", "open_url", "open_app", "spotify_play", "spotify_devices",
                            "spotify_transfer"],
    "Full": None,                     # None = every tool
}
app_aliases = {}                      # name -> command, used by open_app
spotify = dict(DEFAULTS["spotify"])
spotify_aliases = {}                  # name -> Spotify link or URI, used by spotify_play
tool_profiles = {}                    # name -> list of tool names, see DEFAULT_PROFILES

_lock = threading.RLock()
_mtime = None
_broken = False          # the last read of config.yaml failed (invalid YAML)

_HEADER = (
    "# Daemon settings. You can edit this by hand; the server reloads it on the next message.\n"
    "# tools: enabled tools (execute_command, read_file, fetch_url)\n"
    "# memory: persistent notes for chats (enabled, auto_save). Tasks never use them.\n"
    "# search: web search (provider, brave_key, searxng_url, results, region). jobs: background jobs started with /job (max_running, timeout_minutes, tools). computer: mouse and keyboard control through the laptop agent (max_actions, blocked_keys).\n"
    "# llm: the cloud model (base_url, api_key, model; Anthropic, Groq, NVIDIA...). elevenlabs: cloud voice with fallback to the local one (api_key, voice_id, local_only...). edge_tts: free Edge voice (enabled, voice, rate, pitch, fallback). uploads: photos and files sent from the dashboard and Signal (enabled, dir, max_mb, max_chars, vision). security: ask before risky tools (confirm, confirm_tools, confirm_seconds; outside: text from web pages and files cannot make Daemon act by itself). care: Signal alerts when something breaks, weekly memory check, morning plan extras (watchdog, memory_review, briefing_extras, briefing_city...). stt_cloud: speech-to-text in the cloud with local fallback (api_key, base_url, model). live_voice: live listening on the web call (model for judging pauses, backchannels). workspace: Daemon's own container on the server for ws_run and browser (workspace_setup.py). limits: rounds per message, browser rounds, tool timeouts and output size. satellite: laptop agent for the microphone and desktop tools (satellite_setup.py). auth: PIN lock for the dashboard (enabled: false turns it off). calendar: daily plan call (briefing, briefing_time). wake: wake word on this computer's microphone. signal: chat over Signal (signal_bot.py). tool_profiles: named tool sets for the web UI.\n"
    "# app_aliases: names for open_app, e.g. spotify: spotify-launcher\n"
    "# spotify / spotify_aliases: for the spotify_play tool (client_id + client_secret from developer.spotify.com, and your own names for links)\n"
    "# Restart the server after changing stt/tts.\n"
    "# notify: timezone, dashboard address and phone call (Twilio) settings. Keep this file private. Keys and tokens can live in .env instead: write api_key: ${NAME} here, NAME=value in .env.\n"
    "# Note: when a setting changes from the web UI the file is rewritten, so your own comments are lost.\n\n"
)


class _Dumper(yaml.SafeDumper):
    pass


def _str_repr(dumper, data):
    if "\n" in data:                                   # write multi-line text as a | block
        data = "\n".join(l.rstrip() for l in data.split("\n"))   # trailing spaces break the | style
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


_Dumper.add_representer(str, _str_repr)


def _stat():
    out = []
    for p in (CONFIG_PATH, ENV_PATH):
        try:
            out.append(p.stat().st_mtime_ns)
        except OSError:
            out.append(None)
    return tuple(out)


# ── secrets in .env ──
# .env (next to config.yaml; DAEMON_ENV picks another file) holds lines like  NAME=value  (quotes, "export NAME=..." and # comments
# are fine). Two ways to use it:
#   1. in config.yaml write  api_key: ${NAME}  (or ${NAME:-default}) in any value
#   2. leave a key / token / secret / password field (or a phone number / account id: notify.twilio_sid, twilio_from, twilio_to,
#      spotify.client_id, signal.account, signal.allowed) empty and set  DAEMON_<SECTION>_<FIELD>  (llm.api_key = DAEMON_LLM_API_KEY,
#      search.brave_key = DAEMON_SEARCH_BRAVE_KEY, notify.twilio_to = DAEMON_NOTIFY_TWILIO_TO ...)
# Settings changed in the dashboard are written back with the ${NAME} (or the empty value) kept, so a key from .env never lands in
# config.yaml. A real environment variable beats the same name in .env. `python secrets_to_env.py` moves the keys of an existing
# config.yaml into .env.
_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_SECRET_FIELD = re.compile(r"(key|token|secret|password)", re.I)
# private values that are not called key / token: phone numbers, account ids (kept out of config.yaml the same way)
_PRIVATE_FIELDS = {("notify", "twilio_sid"), ("notify", "twilio_from"), ("notify", "twilio_to"), ("spotify", "client_id"),
                   ("signal", "account"), ("signal", "allowed")}


def is_private_field(section, field):
    """True for the settings that belong in .env: keys, tokens, secrets, passwords, phone numbers, client / account ids."""
    return section not in ("auth", "system_prompt", "tool_profiles") and (bool(_SECRET_FIELD.search(field)) or (section, field) in _PRIVATE_FIELDS)
_env_set = {}            # names that came from .env (so a changed .env replaces them, a real environment variable is never touched)
_env_refs = {}           # path in config -> (text as written in config.yaml, text after substitution)
_env_missing = set()


def _parse_env(text):
    out = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("export "):
            s = s[7:].lstrip()
        name, eq, val = s.partition("=")
        name, val = name.strip(), val.strip()
        if not eq or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
            if s.split("=", 1)[1].strip()[0] == '"':
                val = val.replace("\\n", "\n")
        else:
            val = re.sub(r"\s+#.*$", "", val)
        out[name] = val
    return out


def load_env():
    """Reads .env into os.environ (real environment variables win). Safe to call again after the file changed."""
    try:
        text = ENV_PATH.read_text(encoding="utf-8")
        if ENV_PATH.stat().st_mode & 0o077:
            print(f"[config] {ENV_PATH.name} can be read by other users: run chmod 600 {ENV_PATH}")
    except OSError:
        text = ""
    new = _parse_env(text)
    for name in list(_env_set):
        if name not in new and os.environ.get(name) == _env_set[name]:
            del os.environ[name]
        if name not in new:
            _env_set.pop(name, None)
    for name, val in new.items():
        if name in os.environ and os.environ[name] != _env_set.get(name):
            continue                                   # the real environment wins
        os.environ[name] = val
        _env_set[name] = val
    return len(new)


def _expand(value, path):
    if isinstance(value, dict):
        return {k: _expand(v, path + (k,)) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v, path + (i,)) for i, v in enumerate(value)]
    if isinstance(value, str) and "${" in value:
        def sub(m):
            got = os.environ.get(m.group(1))
            if got is None:
                if m.group(2) is not None:
                    return m.group(2)
                _env_missing.add(m.group(1))
                return ""
            return got
        out = _ENV_REF.sub(sub, value)
        _env_refs[path] = (value, out)
        return out
    return value


def _resolve_env(raw):
    """config.yaml as read -> with ${NAME} replaced and empty secret fields filled from DAEMON_<SECTION>_<FIELD>."""
    _env_refs.clear()
    _env_missing.clear()
    out = {k: (v if k in ("system_prompt", "tool_profiles") else _expand(v, (k,))) for k, v in raw.items()}
    for section, fields in DEFAULTS.items():
        if section == "auth" or not isinstance(fields, dict):
            continue
        for field, default in fields.items():
            if not isinstance(default, str) or not is_private_field(section, field):
                continue
            val = os.environ.get(f"DAEMON_{section}_{field}".upper())
            sect = out.get(section)
            if val and (sect is None or isinstance(sect, dict)) and not (sect or {}).get(field):
                out.setdefault(section, {})[field] = val
                _env_refs[(section, field)] = ("", val)
    for name in sorted(_env_missing):
        print(f"[config] config.yaml uses ${{{name}}} but {name} is not set (add it to {ENV_PATH.name})")
    return out


def _restore_env(data):
    """Settings about to be written: values that came from .env go back as they were written (${NAME} or empty)."""
    for path, (written, expanded) in _env_refs.items():
        node = data
        for key in path[:-1]:
            try:
                node = node[key]
            except (KeyError, IndexError, TypeError):
                node = None
                break
        if node is None:
            continue
        try:
            if node[path[-1]] == expanded:
                node[path[-1]] = written
        except (KeyError, IndexError, TypeError):
            pass
    return data


def write_env(name, value):
    """Sets one line of .env (None removes it) and keeps the rest as it is."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise ValueError(f"{name} is not a name for .env")
    if value is not None and any(ord(c) < 32 for c in value):
        raise ValueError("a key must be one line")
    with _lock:
        if name in os.environ and os.environ[name] != _env_set.get(name):
            raise ValueError(f"{name} is set in the environment of the service: change it there")
        try:
            lines = ENV_PATH.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            lines = []
        mine = re.compile(rf"\s*(?:export\s+)?{re.escape(name)}\s*=")
        at = next((i for i, l in enumerate(lines) if mine.match(l)), len(lines))
        lines = [l for l in lines if not mine.match(l)]
        if value:
            quoted = value if re.fullmatch(r"[A-Za-z0-9_./:+=@,-]+", value) else "'" + value + "'"
            if quoted[0] == "'" and _parse_env(f"{name}={quoted}").get(name) != value:
                raise ValueError("this value cannot be stored in .env")
            lines.insert(at, f"{name}={quoted}")
        atomic_write(ENV_PATH, "\n".join(lines) + "\n" if lines else "")
        load_env()


def set_secret(section, field, value):
    """A key typed in the dashboard goes to .env as DAEMON_<SECTION>_<FIELD>, never into config.yaml. "" removes it.
    When config.yaml points at a name that other settings share (${NAME}), only this setting gets its own value."""
    with _lock:
        write_env(f"DAEMON_{section}_{field}".upper(), value or None)
        _env_refs.pop((section, field), None)
        globals()[{"signal": "signal_cfg", "phone": "phone_cfg"}.get(section, section)][field] = ""
        save()
        load()


def env_status():
    """For doctor.py: (.env found, names in it, ${NAME} missing, fields filled by DAEMON_<SECTION>_<FIELD>)."""
    return {"found": ENV_PATH.exists(), "names": len(_env_set), "missing": sorted(_env_missing),
            "refs": sum(1 for w, _e in _env_refs.values() if w), "auto": sum(1 for w, _e in _env_refs.values() if not w)}


def _clean(text):
    # trailing spaces break YAML's | block style
    return "\n".join(l.rstrip() for l in str(text).strip().splitlines()) + "\n"


def clean_mcp_server(name, s):
    """One entry of mcp.servers as it is used, or ValueError with what is wrong."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,23}", str(name)):
        raise ValueError("the name may have letters, digits, - and _ (at most 24)")
    if not isinstance(s, dict):
        raise ValueError("needs url or command")
    out = {}
    if s.get("url"):
        if not re.match(r"https?://[^\s/]+", str(s["url"])):
            raise ValueError("the url must start with https:// or http://")
        out["url"] = str(s["url"]).strip()
        out["headers"] = {str(k): str(v) for k, v in (s.get("headers") or {}).items()} if isinstance(s.get("headers") or {}, dict) else {}
    elif s.get("command"):
        out["command"] = str(s["command"]).strip()
        out["args"] = [str(a) for a in s.get("args") or []] if isinstance(s.get("args") or [], list) else []
        out["env"] = {str(k): str(v) for k, v in (s.get("env") or {}).items()} if isinstance(s.get("env") or {}, dict) else {}
        out["in_workspace"] = s.get("in_workspace") is True
    else:
        raise ValueError("needs url or command")
    out["enabled"] = s.get("enabled") is not False
    out["confirm"] = s.get("confirm") if s.get("confirm") in ("auto", "always", "never") else "auto"
    out["background"] = s.get("background") is True
    out["off"] = [str(t) for t in s.get("off") or []] if isinstance(s.get("off") or [], list) else []
    return out


def _apply(data):
    """Applies the values from the file. Keys missing from the file fall back to defaults."""
    global think

    t = data.get("think", DEFAULTS["think"])
    think = t if isinstance(t, bool) else DEFAULTS["think"]

    p = data.get("system_prompt")
    system_prompt["content"] = p.strip() if isinstance(p, str) and p.strip() else DEFAULT_PROMPT.strip()

    names = data.get("tools", DEFAULTS["tools"])
    funcs = []
    for n in (names if isinstance(names, list) else []):
        n = tools.canonical(n)
        fn = tools.available_functions.get(n)
        if fn:
            funcs.append(fn)
        else:
            print(f"[config] unknown tool skipped: {n}")
    available_tools[:] = funcs

    for key, target in (("stt", stt), ("tts", tts)):
        v = data.get(key) if isinstance(data.get(key), dict) else {}
        for k, default in DEFAULTS[key].items():
            x = v.get(k, default)
            target[k] = x if isinstance(x, str) and x.strip() else default

    v = data.get("notify") if isinstance(data.get("notify"), dict) else {}
    for k, default in DEFAULTS["notify"].items():
        x = v.get(k, default)
        if isinstance(default, bool):
            notify[k] = x if isinstance(x, bool) else default
            continue
        if isinstance(default, int):
            notify[k] = x if isinstance(x, int) and not isinstance(x, bool) and 1 <= x <= 3600 else default
            continue
        ok = isinstance(x, (str, int)) and not isinstance(x, bool)
        notify[k] = str(x).strip() if ok else default
    if not notify["twilio_to"] and v.get("callmebot_phone"):      # older config: reuse the phone number
        notify["twilio_to"] = str(v["callmebot_phone"]).strip()

    v = data.get("spotify") if isinstance(data.get("spotify"), dict) else {}
    for k, default in DEFAULTS["spotify"].items():
        x = v.get(k, default)
        spotify[k] = str(x).strip() if isinstance(x, (str, int)) and not isinstance(x, bool) else default

    v = data.get("spotify_aliases")
    spotify_aliases.clear()
    if isinstance(v, dict):
        for k, link in v.items():
            if isinstance(k, (str, int)) and isinstance(link, str) and link.strip():
                spotify_aliases[str(k).strip().lower()] = link.strip()

    v = data.get("app_aliases")
    app_aliases.clear()
    if isinstance(v, dict):
        for k, cmd in v.items():
            if isinstance(k, (str, int)) and isinstance(cmd, str) and cmd.strip():
                app_aliases[str(k).strip().lower()] = cmd.strip()

    v = data.get("wake") if isinstance(data.get("wake"), dict) else {}
    for k, default in DEFAULTS["wake"].items():
        x = v.get(k, default)
        if isinstance(default, bool):
            wake[k] = x if isinstance(x, bool) else default
        elif isinstance(default, int):
            wake[k] = x if isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= 60 else default
        else:
            wake[k] = str(x).strip() if isinstance(x, (str, int)) and not isinstance(x, bool) else default

    v = data.get("signal") if isinstance(data.get("signal"), dict) else {}
    for k, default in DEFAULTS["signal"].items():
        x = v.get(k, default)
        if isinstance(default, bool):
            signal_cfg[k] = x if isinstance(x, bool) else default
        elif isinstance(default, int):
            signal_cfg[k] = x if isinstance(x, int) and not isinstance(x, bool) and 30 <= x <= 86400 else default
        else:
            signal_cfg[k] = str(x).strip() if isinstance(x, (str, int)) and not isinstance(x, bool) else default

    v = data.get("phone") if isinstance(data.get("phone"), dict) else {}
    for k, default in DEFAULTS["phone"].items():
        x = v.get(k, default)
        if isinstance(default, bool):
            phone_cfg[k] = x if isinstance(x, bool) else default
        elif isinstance(default, float):
            phone_cfg[k] = float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and 0.001 <= x <= 100 else default
        elif isinstance(default, int):
            phone_cfg[k] = x if isinstance(x, int) and not isinstance(x, bool) and 1 <= x <= 65535 else default
        else:
            phone_cfg[k] = str(x).strip() if isinstance(x, (str, int)) and not isinstance(x, bool) else default

    v = data.get("llm") if isinstance(data.get("llm"), dict) else {}
    for k, default in DEFAULTS["llm"].items():
        x = v.get(k, default)
        if isinstance(default, bool):
            llm[k] = x if isinstance(x, bool) else default
        elif isinstance(default, int):
            lo, hi = (0, 6) if k == "retries" else (5, 600)
            llm[k] = x if isinstance(x, int) and not isinstance(x, bool) and lo <= x <= hi else default
        elif k == "fallback_models" and isinstance(x, list):
            llm[k] = ", ".join(str(m).strip() for m in x if str(m).strip())
        else:
            llm[k] = str(x).strip() if isinstance(x, (str, int)) and not isinstance(x, bool) else default

    v = data.get("elevenlabs") if isinstance(data.get("elevenlabs"), dict) else {}
    for k, default in DEFAULTS["elevenlabs"].items():
        x = v.get(k, default)
        if isinstance(default, bool):
            elevenlabs[k] = x if isinstance(x, bool) else default
        elif isinstance(default, int):
            elevenlabs[k] = x if isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= 100_000_000 else default
        else:
            elevenlabs[k] = str(x).strip() if isinstance(x, (str, int)) and not isinstance(x, bool) else default
    if not elevenlabs["model"]:
        elevenlabs["model"] = DEFAULTS["elevenlabs"]["model"]

    v = data.get("edge_tts") if isinstance(data.get("edge_tts"), dict) else {}
    for k, default in DEFAULTS["edge_tts"].items():
        x = v.get(k, default)
        if isinstance(default, bool):
            edge_tts[k] = x if isinstance(x, bool) else default
        else:
            edge_tts[k] = str(x).strip() if isinstance(x, (str, int)) and not isinstance(x, bool) else default
            if not edge_tts[k]:
                edge_tts[k] = default

    v = data.get("care") if isinstance(data.get("care"), dict) else {}
    for k, default in DEFAULTS["care"].items():
        x = v.get(k, default)
        if k == "ideas":                                     # on and off without quotes are true and false in YAML
            x = {True: "on", False: "off"}.get(x, x) if isinstance(x, bool) else x
            care[k] = x if x in ("off", "watch", "on") else default
        elif isinstance(default, bool):
            care[k] = x if isinstance(x, bool) else default
        elif isinstance(default, int):
            hi = {"memory_review_day": 6, "disk_free_percent": 100, "nag_minutes": 720, "nag_times": 50, "nag_call": 50}.get(k, 100_000)
            care[k] = x if isinstance(x, int) and not isinstance(x, bool) and (0 if k in ("memory_review_day", "credit_alert_usd", "daily_spend_usd", "nag_call") else 1) <= x <= hi else default
        elif k.endswith("_time"):
            care[k] = x if isinstance(x, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", x.strip()) else default
        else:
            care[k] = str(x).strip()[:60] if isinstance(x, (str, int, float)) and not isinstance(x, bool) else default

    v = data.get("search") if isinstance(data.get("search"), dict) else {}
    for k, default in DEFAULTS["search"].items():
        x = v.get(k, default)
        if isinstance(default, int):
            search[k] = x if isinstance(x, int) and not isinstance(x, bool) and 1 <= x <= 10 else default
        else:
            search[k] = str(x).strip() if isinstance(x, (str, int)) and not isinstance(x, bool) else default
    if search["provider"] not in ("auto", "brave", "searxng", "ddg"):
        search["provider"] = "auto"

    v = data.get("jobs") if isinstance(data.get("jobs"), dict) else {}
    for k, default in DEFAULTS["jobs"].items():
        x = v.get(k, default)
        if isinstance(default, bool):
            jobs[k] = x if isinstance(x, bool) else default
        elif isinstance(default, list):
            jobs[k] = [tools.canonical(str(t)) for t in x if str(t).strip()] if isinstance(x, list) else list(default)
        else:
            hi = {"max_running": 6, "timeout_minutes": 240, "max_steps": 60}[k]
            jobs[k] = x if isinstance(x, int) and not isinstance(x, bool) and 1 <= x <= hi else default

    v = data.get("computer") if isinstance(data.get("computer"), dict) else {}
    x = v.get("max_actions")
    computer["max_actions"] = x if isinstance(x, int) and not isinstance(x, bool) and 1 <= x <= 200 else DEFAULTS["computer"]["max_actions"]
    x = v.get("settle_seconds")
    computer["settle_seconds"] = float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x <= 10 else DEFAULTS["computer"]["settle_seconds"]
    x = v.get("blocked_keys")
    computer["blocked_keys"] = ([str(k).strip().lower().replace(" ", "") for k in x if str(k).strip()] if isinstance(x, list)
                                else list(DEFAULTS["computer"]["blocked_keys"]))
    x = v.get("approval_delay")
    computer["approval_delay"] = float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x <= 10 else DEFAULTS["computer"]["approval_delay"]
    x = str(v.get("coords", "auto")).strip().lower()
    computer["coords"] = x if x in ("auto", "pixels", "1000") else "auto"
    d = DEFAULTS["computer"]
    x = str(v.get("live_coords", "auto")).strip().lower()
    computer["live_coords"] = x if x in ("auto", "pixels", "1000") else "auto"
    computer["live_model"] = str(v.get("live_model") or "").strip()
    x = str(v.get("live_shift") or "0,0").strip()
    computer["live_shift"] = x if re.fullmatch(r"-?\d+(\.\d+)?\s*,\s*-?\d+(\.\d+)?", x) else "0,0"
    computer["live_early"] = v["live_early"] if isinstance(v.get("live_early"), bool) else d["live_early"]
    for k, lo, hi in (("live_px", 640, 2560), ("live_idle_minutes", 0.5, 120), ("live_max_actions", 1, 500)):
        x = v.get(k, d[k])
        computer[k] = x if isinstance(x, (int, float)) and not isinstance(x, bool) and lo <= x <= hi else d[k]

    v = data.get("uploads") if isinstance(data.get("uploads"), dict) else {}
    for k, default in DEFAULTS["uploads"].items():
        x = v.get(k, default)
        if isinstance(default, bool):
            uploads[k] = x if isinstance(x, bool) else default
        elif isinstance(default, int):
            uploads[k] = x if isinstance(x, int) and not isinstance(x, bool) and 1 <= x <= 1_000_000 else default
        else:
            uploads[k] = str(x).strip() if isinstance(x, (str, int, float, bool)) else default

    v = data.get("security") if isinstance(data.get("security"), dict) else {}
    security["outside"] = v["outside"] if isinstance(v.get("outside"), bool) else DEFAULTS["security"]["outside"]
    security["confirm"] = v["confirm"] if isinstance(v.get("confirm"), bool) else DEFAULTS["security"]["confirm"]
    t = v.get("confirm_tools")
    security["confirm_tools"] = ([tools.canonical(str(x)) for x in t if str(x).strip()] if isinstance(t, list)
                                 else list(DEFAULTS["security"]["confirm_tools"]))
    x = v.get("confirm_seconds")
    security["confirm_seconds"] = x if isinstance(x, int) and not isinstance(x, bool) and 15 <= x <= 600 else DEFAULTS["security"]["confirm_seconds"]

    v = data.get("stt_cloud") if isinstance(data.get("stt_cloud"), dict) else {}
    for k, default in DEFAULTS["stt_cloud"].items():
        x = v.get(k, default)
        if isinstance(default, bool):
            stt_cloud[k] = x if isinstance(x, bool) else default
        elif isinstance(default, int):
            stt_cloud[k] = x if isinstance(x, int) and not isinstance(x, bool) and 3 <= x <= 120 else default
        else:
            stt_cloud[k] = str(x).strip() if isinstance(x, (str, int)) and not isinstance(x, bool) else default
    if not stt_cloud["model"]:
        stt_cloud["model"] = DEFAULTS["stt_cloud"]["model"]
    if stt_cloud["provider"] not in ("openai", "elevenlabs"):
        print(f"[config] stt_cloud.provider must be openai or elevenlabs, not {stt_cloud['provider']!r}")
        stt_cloud["provider"] = "openai"

    v = data.get("satellite") if isinstance(data.get("satellite"), dict) else {}
    satellite["enabled"] = v.get("enabled") if isinstance(v.get("enabled"), bool) else False
    satellite["token"] = v["token"].strip() if isinstance(v.get("token"), str) else ""
    t = v.get("tools")
    satellite["tools"] = ([str(x).strip() for x in t if str(x).strip()] if isinstance(t, list)
                          else list(DEFAULTS["satellite"]["tools"]))
    if satellite["enabled"] and len(satellite["token"]) < 16:
        print("[config] satellite.enabled is true but satellite.token is missing or short: run python satellite_setup.py")

    v = data.get("limits") if isinstance(data.get("limits"), dict) else {}
    ranges = {"max_rounds": (1, 100), "browser_rounds": (1, 200), "tool_timeout": (10, 1800), "tool_output": (500, 100000),
              "command_timeout": (1, 600), "fetch_timeout": (3, 120), "spoken_sentences": (1, 100), "history_turns": (4, 500), "history_chars": (8000, 2000000),
              "task_rounds": (1, 100), "task_timeout": (30, 7200), "task_catchup_hours": (0, 48)}
    for k, default in DEFAULTS["limits"].items():
        x = v.get(k, default)
        lo, hi = ranges[k]
        if isinstance(x, int) and not isinstance(x, bool) and lo <= x <= hi:
            limits[k] = x
        else:
            if x != default:
                print(f"[config] limits.{k} must be a whole number from {lo} to {hi}; using {default}")
            limits[k] = default

    v = data.get("workspace") if isinstance(data.get("workspace"), dict) else {}
    for k, default in DEFAULTS["workspace"].items():
        x = v.get(k, default)
        if isinstance(default, bool):
            workspace_cfg[k] = x if isinstance(x, bool) else default
        elif isinstance(default, int):
            lo, hi = {"port": (1024, 65535), "cmd_timeout": (5, 600)}[k]
            workspace_cfg[k] = x if isinstance(x, int) and not isinstance(x, bool) and lo <= x <= hi else default
        else:
            workspace_cfg[k] = str(x).strip() if isinstance(x, (str, int, float)) and not isinstance(x, bool) else default
        if not isinstance(default, (bool, int)) and k != "dir" and k != "token" and not workspace_cfg[k]:
            workspace_cfg[k] = default
    if workspace_cfg["enabled"] and len(workspace_cfg["token"]) < 16:
        print("[config] workspace.enabled is true but its token is missing: run python workspace_setup.py")

    v = data.get("live_voice") if isinstance(data.get("live_voice"), dict) else {}
    lv_ranges = {"timeout_ms": (300, 10000), "peeks_per_minute": (1, 120), "done_percent": (5, 95), "peek_seconds": (3, 30),
                 "camera_px": (480, 1920), "voice_match": (10, 80)}
    for k, default in DEFAULTS["live_voice"].items():
        x = v.get(k, default)
        if isinstance(default, bool):
            live_voice[k] = x if isinstance(x, bool) else default
        elif isinstance(default, int):
            lo, hi = lv_ranges[k]
            live_voice[k] = x if isinstance(x, int) and not isinstance(x, bool) and lo <= x <= hi else default
        else:
            live_voice[k] = str(x).strip() if isinstance(x, (str, int)) and not isinstance(x, bool) else default

    if live_voice["realtime_service"] not in ("openrouter", "elevenlabs"):
        print(f"[config] live_voice.realtime_service must be openrouter or elevenlabs, not {live_voice['realtime_service']!r}")
        live_voice["realtime_service"] = DEFAULTS["live_voice"]["realtime_service"]

    v = data.get("auth") if isinstance(data.get("auth"), dict) else {}
    for k, default in DEFAULTS["auth"].items():
        x = v.get(k, default)
        auth_cfg[k] = (x if isinstance(x, bool) else default) if isinstance(default, bool) else (x.strip() if isinstance(x, str) else default)
    if auth_cfg["enabled"] and not auth_cfg["pin_hash"]:
        print("[config] auth.enabled is true but there is no PIN yet: the dashboard stays open. Run: python set_pin.py")

    v = data.get("calendar") if isinstance(data.get("calendar"), dict) else {}
    for k, default in DEFAULTS["calendar"].items():
        x = v.get(k, default)
        if isinstance(default, bool):
            calendar_cfg[k] = x if isinstance(x, bool) else default
        else:
            ok = isinstance(x, str) and re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", x.strip())
            calendar_cfg[k] = "{:02d}:{}".format(int(x.strip().split(":")[0]), x.strip().split(":")[1]) if ok else default

    v = data.get("mcp") if isinstance(data.get("mcp"), dict) else {}
    mcp["enabled"] = v.get("enabled") is not False
    servers = {}
    for name, s in (v.get("servers") or {}).items() if isinstance(v.get("servers") or {}, dict) else []:
        try:
            servers[str(name)] = clean_mcp_server(name, s)
        except ValueError as e:
            print(f"[config] mcp.servers.{name}: {e}")
    mcp["servers"] = servers

    v = data.get("triggers") if isinstance(data.get("triggers"), dict) else {}
    for k, default in DEFAULTS["triggers"].items():
        x = v.get(k, default)
        if isinstance(default, bool):
            triggers[k] = x if isinstance(x, bool) else default
        elif isinstance(default, int):
            triggers[k] = x if isinstance(x, int) and not isinstance(x, bool) and 1 <= x <= 1000 else default
        else:
            triggers[k] = str(x).strip() if isinstance(x, (str, int)) and not isinstance(x, bool) else default

    v = data.get("tool_profiles")
    if not isinstance(v, dict) or not v:
        v = {n: (list(tools.available_functions) if t is None else t) for n, t in DEFAULT_PROFILES.items()}
    seen = data.get("tools_seen")
    if isinstance(seen, list):
        seen = {tools.canonical(x) for x in seen}
    elif data.get("tool_profiles"):                   # written before tools_seen existed: these tools came later
        seen = set(tools.available_functions) - {"send_file", "inbox_add", "inbox_search", "inbox_recent", "inbox_delete"}
    else:
        seen = set(tools.available_functions)
    new_tools = [n for n in tools.available_functions if n not in seen]
    tool_profiles.clear()
    for name, lst in v.items():
        if isinstance(name, str) and name.strip() and isinstance(lst, list):
            name = name.strip()[:40]
            lst = [t for t in dict.fromkeys(tools.canonical(x) for x in lst) if t in tools.available_functions]
            if name in DEFAULT_PROFILES:                  # a built-in profile also gets the tools added since the last save
                want = list(tools.available_functions) if DEFAULT_PROFILES[name] is None else DEFAULT_PROFILES[name]
                lst += [t for t in new_tools if t in want and t not in lst]
            if DEFAULT_PROFILES.get(name, []) is None:    # "Full" always means every tool
                lst = list(tools.available_functions)
            tool_profiles[name] = lst

    v = data.get("memory") if isinstance(data.get("memory"), dict) else {}
    for k, default in DEFAULTS["memory"].items():
        x = v.get(k, default)
        memory[k] = x if isinstance(x, bool) else default


def load():
    """Reads config.yaml. Creates it with defaults if missing. Keeps current settings if it is invalid."""
    global _mtime, _broken
    with _lock:
        load_env()
        try:
            raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
            if not isinstance(raw, dict):
                raise ValueError("the top level of the file must be a mapping")
            raw = _resolve_env(raw)
        except FileNotFoundError:
            _apply(_resolve_env({}))
            save()
            return True
        except Exception as e:
            print(f"[config] could not read {CONFIG_PATH.name}, keeping current settings: {e}")
            _mtime = _stat()          # do not re-read the broken file on every message
            _broken = True
            return False
        _broken = False
        _apply(raw)
        _mtime = _stat()
        return True


def spotify_token_path():
    """Where spotify_login.py keeps the login that lets spotify_play see your own playlists."""
    return CONFIG_PATH.with_name("spotify_token.json")


def reload_if_changed():
    """Reloads the file if it was edited by hand. Returns True if it changed."""
    with _lock:
        if _stat() != _mtime:
            ok = load()
            if ok:
                print(f"[config] {CONFIG_PATH.name} reloaded")
            return ok
    return False


def dump_yaml(data):
    """YAML text with readable multi-line strings (shared with scheduler.py)."""
    return yaml.dump(
        data, Dumper=_Dumper, sort_keys=False, allow_unicode=True,
        default_flow_style=False, width=1000,
    )


def atomic_write(path, text):
    """Writes the file atomically; the new file is private (mode 600)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=path.suffix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def save():
    """Writes the current settings to config.yaml (atomically)."""
    global _mtime, _broken
    with _lock:
        if _broken and CONFIG_PATH.exists():     # your hand edit had an error: keep it instead of overwriting it
            keep = CONFIG_PATH.with_name(CONFIG_PATH.name + ".broken")
            shutil.copy2(CONFIG_PATH, keep)
            print(f"[config] {CONFIG_PATH.name} had an error and is being rewritten; your version is saved as {keep.name}")
            _broken = False
        name_of = {fn: n for n, fn in tools.available_functions.items()}
        data = {
            "think": bool(think),
            "system_prompt": _clean(system_prompt["content"]),
            "tools": [name_of[f] for f in available_tools if f in name_of],
            "stt": dict(stt),
            "tts": dict(tts),
            "notify": dict(notify),
            "memory": dict(memory),
            "app_aliases": dict(app_aliases),
            "spotify": dict(spotify),
            "spotify_aliases": dict(spotify_aliases),
            "wake": dict(wake),
            "signal": dict(signal_cfg),
            "phone": dict(phone_cfg),
            "calendar": dict(calendar_cfg),
            "auth": dict(auth_cfg),
            "elevenlabs": dict(elevenlabs),
            "stt_cloud": dict(stt_cloud),
            "edge_tts": dict(edge_tts),
            "uploads": dict(uploads),
            "care": dict(care),
            "search": dict(search),
            "jobs": {**jobs, "tools": list(jobs["tools"])},
            "computer": {**computer, "blocked_keys": list(computer["blocked_keys"])},
            "security": {**security, "confirm_tools": list(security["confirm_tools"])},
            "satellite": {**satellite, "tools": list(satellite["tools"])},
            "limits": dict(limits),
            "workspace": dict(workspace_cfg),
            "live_voice": dict(live_voice),
            "llm": dict(llm),
            "mcp": {"enabled": mcp["enabled"], "servers": {n: {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v)
                                                              for k, v in s.items()} for n, s in mcp["servers"].items()}},
            "triggers": dict(triggers),
            "tool_profiles": {k: list(v) for k, v in tool_profiles.items()},
            "tools_seen": list(tools.available_functions),
        }
        atomic_write(CONFIG_PATH, _HEADER + dump_yaml(_restore_env(data)))
        _mtime = _stat()


load()
