# Live voice (web call)

With **Live listening** on (Settings → Voice, on by default), Daemon listens while you talk instead of only after you stop:

- **End of turn.** At each short pause (300 ms) the page sends what it heard so far to the server. If you are clearly done
  ("What's the weather tomorrow?") Daemon answers sooner; if you are only thinking ("So I was going to…") it waits longer
  instead of cutting you off. When nothing new was said after that check, its text is reused, so the turn skips one
  speech-to-text call.
- **Listener sounds.** While you tell something longer, Daemon reacts at the pauses where it fits: the decision model
  sorts what you said (bad news, good news, something surprising, an explanation, a plan, a story) and the sound follows
  ("oh no", "wow", "huh", "I see", "okay", "mm-hmm"…). Each sound has several recordings, played a little faster or
  slower; plain "mm-hmm"s come at most every 7 s, and the same strong reaction is not repeated. When an answer is slow
  to start (a tool, a long think), it says "Hmm." or "Let me see." once. The sounds are made once in the voice of the
  replies and kept in `sound/live/`; your own recordings can go in `sound/live/custom/NAME.wav` or `NAME-1.wav`,
  `NAME-2.wav`… (names: mm-hmm, uh-huh, yeah, right, okay, got-it, i-see, oh, oh-wow, oh-no, thinking).
  Turn them off with **Listener sounds**.
- **Softer barge-in.** A sound made over Daemon's voice first only makes the voice quieter. A quick "mm-hmm", "okay" or a
  cough lets the reply go on; about a second of talking, or real words ("wait, no…"), stops it, and what you said becomes
  your turn. Needs **Barge-in** on.

It needs the cloud speech-to-text (`stt_cloud`); the local Whisper is never used for these quick checks, only the last
`peek_seconds` of what you said are sent, and a failed or rate-limited check never switches the real turns to another
service. Without it the call works as before.

Free speech-to-text tiers (Groq) have tight limits. To keep them for the checks, let ElevenLabs Scribe transcribe your
turns (uses the `elevenlabs.api_key` and its credits; Groq stays as the backup):

```yaml
stt_cloud:
  provider: elevenlabs        # your turns: ElevenLabs Scribe. The checks: the API below (Groq)
  elevenlabs_model: scribe_v3 # when your account cannot use it, scribe_v2 is used
```

```yaml
live_voice:
  enabled: true
  backchannels: true          # false: never say "mm-hmm" while you talk
  model: nvidia/nemotron-3.5-decision-8b
                              # what judges the pauses. A decision model (name has "decision") is asked on its own
                              # endpoint (/systemone) for the chance you are done and the sound that fits; same NVIDIA
                              # key as llm. Any other name is a small chat model (e.g. llama-3.1-8b-instant on Groq).
                              # Empty = simple rules (fine, but worse at telling a finished sentence)
  base_url: ''                # empty = the llm base_url for a decision model, else the stt_cloud base_url
  api_key: ''                 # empty = the key of that service; else DAEMON_LIVE_VOICE_API_KEY in .env
  done_percent: 60            # decision model: you count as done above this chance (lower = answers sooner)
  timeout_ms: 1500
  peeks_per_minute: 12        # the checks share the speech-to-text rate limit with the real turns
  peek_seconds: 10            # only the end of what you said goes to the checks
  stt_base_url: ''            # own speech-to-text for the checks, e.g. https://api.groq.com/openai/v1 (fast) while your
  stt_api_key: ''             #   turns go through stt_cloud (e.g. OpenRouter, no free-tier limits). Empty = stt_cloud's
  stt_model: ''
```

Perplexity's decision model on OpenRouter works the same way (its `/decisions` endpoint is used):

```yaml
live_voice:
  model: perplexity/pplx-decider-flash-v1.3:free
  base_url: https://openrouter.ai/api/v1
  # key: DAEMON_LIVE_VOICE_API_KEY=sk-or-... in .env
```

## Thinking ahead

At a pause that could be the end of your sentence, Daemon already asks the model for the answer, before it is known
whether you are done. If your turn then has the same words, that answer is used and the wait gets shorter; if you go on, it
is stopped and thrown away. Nothing else happens early: no tool runs and nothing is spoken or saved until it is really
your turn. Answers that are thrown away cost some extra tokens (at most 20 starts a minute). Works on the web call and on phone
calls with realtime speech-to-text. Switch it off with **Think ahead** in Settings → Voice, or:

```yaml
live_voice:
  early: false
```

The log shows `[early] the answer was started 0.6 s before your turn` when it helped.

## Matching your tone

- **You whisper:** Daemon answers in short, calm sentences and at half the volume. ElevenLabs voices that act out effects
  (v3, v4) really whisper; the other voices are only quieter.
- **You talk fast:** the answer is one or two sentences, without small talk. "Fast" is compared with how you usually speak
  (it learns that from your last 30 longer turns, until the server restarts).

It is worked out on the server from the sound itself: a whisper has no pitch. No service is asked and nothing is stored. The
chat shows a small "whispering" or "in a hurry" under your message, so you can see when it was wrong. If a whisper is not
heard at all, raise **Mic sensitivity**. Switch: **Match my tone**, `live_voice.match_tone`.

## Only my voice

With **Only my voice** on (Settings → Voice), a call does not react to the TV or to other people: what they say never reaches
the model and does not cut Daemon off. Press **Teach it my voice** and read the text out loud (at least 10 seconds of
talking, on the device you call from).

- It runs on the server. The first time it downloads a 28 MB model. Kept are numbers that describe your voice
  (`voiceprint.json`, only readable by you, not in the backup), not the recording. **Forget my voice** deletes them.
- The chat shows what was left out. **That was me** adds that way of speaking and sends the sentence after all.
- Under about a second of talking it cannot tell and counts it as you; a whisper too. Similar voices can be mixed up: raise
  `live_voice.voice_match` (default 40 %) if others get through, lower it if you are left out.
- Somebody who talks at the same time as you cannot be separated from you. Phone calls are not checked.
- It keeps noise out, it is not a lock: a recording of you would pass.

## Jobs and timers during a call

Say "look that up while we go on": Daemon starts a [background job](tasks.md) (the `start_job` tool has to be on) and keeps
talking with you. When it is done, it tells you at the next pause. If the call ends first, or there is no pause within two
minutes, the result comes on Signal as usual. The same on phone calls.

## Hanging up while it works

Hang up while Daemon is still working on your question and it finishes: the answer comes on Signal. The same on phone calls. Stop it with
the Stop button before you hang up, or switch it off with `live_voice.finish: false`.

## Live cards

With the `show_card` tool on, Daemon puts what is easier to see than to hear next to what it says: timers, lists, tables, bar
and line charts, code, notes. Using a title again updates that card ("add eggs"). Cards can have buttons to tap, and Daemon knows what you ticked on a list. A timer runs on the server: in a call
Daemon tells you when it ends, else you get a Signal message. A restart of the server forgets it; use a reminder for
anything important.

## Live camera

During a web call a camera button appears next to the text field. With it on, Daemon sees what you show it: "what is this
part?", "is this soldered right?", "read this label". While you talk the page sends a picture about once a second, and the
newest one goes to the model with what you said (typed messages during a call too). ⟲ switches between the front and the
back camera, a tap on the preview makes it larger.

- The model has to be able to look at pictures; if it cannot, set `llm.vision_model` to one that can.
- Pictures stay in the server's memory for at most two minutes and are not written to disk. Each one goes to the model
  only once, so a later question about something you showed earlier needs it in view again.
- One picture per turn: it sees moments, not movement.
- Like the microphone it needs HTTPS (Tailscale).

```yaml
live_voice:
  camera: true
  camera_px: 1280             # longer side; smaller = cheaper and faster, but small print gets hard to read
```

## Realtime speech-to-text

With a realtime model the words arrive while you talk: the pause checks judge them directly (no audio is sent again)
and your turn starts the moment you stop (no upload, no transcription wait). Two services can do it (Settings > Voice >
Live conversation, *Realtime speech-to-text*).

**ElevenLabs**, with the credits of your plan (`elevenlabs.api_key`; the key needs the *Speech to Text* permission):

```yaml
live_voice:
  realtime_service: elevenlabs
  turn_guess: false           # true: write Scribe's own guess that you are done to the log
```

Only the audio that is sent counts, so mostly the time you talk (a tenth of a second of silence every 8 s keeps the
session open). When it fails, it rests (an hour when the credits are used up, 10 minutes for a refused key, else a
minute) and OpenRouter takes over if it is set up as below, even in the middle of a sentence; otherwise the recording
is transcribed. The log says so: `[live-stt] elevenlabs: quota_exceeded; using openrouter for 3600 s`.

With `turn_guess`, each pause line ends with `elevenlabs 87% done`. It decides nothing: it is there to compare Scribe's
guess with the model that judges the pauses.

**OpenRouter**, which relays the same model for about $0.22 per hour of open call:

```yaml
live_voice:
  realtime_model: elevenlabs/scribe-v3-live
  # realtime_url: wss://openrouter.ai/api/alpha/realtime   (the default)
  # realtime_api_key: ''   empty = the key of a section already on openrouter.ai (llm, live_voice...)
```

The session is open only while a call is on (OpenRouter bills from connect, silence included, and holds $0.50 per
session); a new one starts after 29 minutes or when it was idle. If it fails or is slow, the call falls back to the
recording + `stt_cloud`. The log shows `You: ... (realtime)` for turns that used it.

## Streamed voice

With an ElevenLabs v3 or v4 voice (`eleven_v4_turbo`) the reply in a call is played while it is still being made: it starts sooner, and all
sentences go through one connection, so the tone carries over. `elevenlabs.stream_web` is the switch for calls on the page,
`elevenlabs.stream` the one for the phone. Typed messages and the other voices are spoken sentence by sentence. At most about 6 seconds are made in advance.

## Phone calls

With realtime speech-to-text set up, phone calls (`phone_bridge.py`) use it too (`phone.live: true`, the default):
your words stream to the realtime model while you talk, so the answer starts without a transcription wait, and at
each short pause the words so far are judged: a clear question ends your turn after 0.5 s of quiet instead of 0.9 s,
a pause for thought gets up to 1.8 s. The log shows `[phone] you (realtime): ...` and `[phone] pause: ...`. Listener
sounds and the softer barge-in are web-only for now.

The server log shows each check: `[live] pause: '…' -> going on, mm-hmm (stt 0.31 s, judged 0.18 s)`.

Notes: on iPhone the voice cannot be made quieter (Safari ignores the volume), so it keeps its volume until the decision.
Use headphones or the phone's earpiece if the listener sounds or the replies are picked up by the microphone.
