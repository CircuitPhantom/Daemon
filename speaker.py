"""Whose voice is it? With "Only my voice" on, a web call does not listen to the TV or to someone else in the room.

You read something out loud for about 20 seconds once (Settings > Voice). Daemon keeps a list of numbers that describes how you
sound (voiceprint.json, only on the server, not in the backup), not the recording. In a call every sentence is compared with it:
another voice is left out, before the model sees it, and does not cut Daemon off. What is too short to tell (under about a
second) always counts as you.

It runs on the server with a small model (CAM++ from WeSpeaker, 28 MB, downloaded once from the sherpa-onnx project and
checked). It keeps noise out. It is not a lock: a good recording of you would pass.
config.yaml: live_voice.only_my_voice (default false), live_voice.voice_match (percent, lower = lets more through).
"""
import collections
import hashlib
import json
import os
import threading
import time
import urllib.request
import uuid
from pathlib import Path

import numpy as np
from fastapi import APIRouter, Body, HTTPException, Request

import model_config
import voice_tone

router = APIRouter()
RATE = 16000
URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/wespeaker_en_voxceleb_CAM%2B%2B.onnx"
SHA = "00eddc01af58afef93d870df1138e41711619b4b7c1c505b48106ee003daa833"
SIZE = 29_281_675
MIN_TALK = 1.0                               # seconds of talking needed to tell
LEARN_TALK = 10.0                            # ...and to learn a voice
MAX_AUDIO = 8 * RATE                         # more does not help, and costs time
KEEP = 24                                    # pieces of your voice that are kept
_lock = threading.Lock()
_net = {"s": None}
_prof = {"at": None, "vecs": None, "mean": None}
_left_out = collections.OrderedDict()        # id -> (vector, time): voices that were left out, for "That was me"


def _cfg():
    return model_config.live_voice


def _path():
    return Path(os.environ.get("DAEMON_VOICEPRINT") or model_config.CONFIG_PATH.with_name("voiceprint.json"))


def _model_path():
    return Path(os.environ.get("DAEMON_SPEAKER_MODEL") or model_config.CONFIG_PATH.with_name("models") / "speaker-campplus.onnx")


# ───────────────────────── the model ─────────────────────────
def _mel_bank(bins=80, n_fft=512, lo=20.0):
    mel = lambda f: 1127.0 * np.log1p(np.asarray(f, dtype=np.float64) / 700.0)
    edges = np.linspace(mel(lo), mel(RATE / 2), bins + 2)
    m = mel(np.arange(n_fft // 2) * RATE / n_fft)
    up = (m - edges[:-2, None]) / (edges[1:-1] - edges[:-2])[:, None]
    down = (edges[2:, None] - m) / (edges[2:] - edges[1:-1])[:, None]
    return np.maximum(0.0, np.minimum(up, down)).astype(np.float32)


_BANK = _mel_bank()
_WIN = np.hamming(400).astype(np.float32)


def features(x):
    """80 log-mel values every 10 ms, computed as the model was trained (Kaldi style), minus their mean."""
    x = np.asarray(x, dtype=np.float32) * 32768
    n = 1 + (x.size - 400) // 160
    f = np.lib.stride_tricks.sliding_window_view(x, 400)[::160][:n].copy()
    f -= f.mean(axis=1, keepdims=True)
    f = np.concatenate([f[:, :1] * 0.03, f[:, 1:] - 0.97 * f[:, :-1]], axis=1) * _WIN
    power = np.abs(np.fft.rfft(f, 512, axis=1))[:, :256] ** 2
    out = np.log(np.maximum(power.astype(np.float32) @ _BANK.T, np.finfo(np.float32).eps))
    return out - out.mean(axis=0)


def _download(to):
    print("[speaker] downloading the voice model (28 MB)")
    to.parent.mkdir(parents=True, exist_ok=True)
    tmp, h, n = to.with_suffix(".part"), hashlib.sha256(), 0
    with urllib.request.urlopen(urllib.request.Request(URL, headers={"User-Agent": "daemon/1.0"}), timeout=60) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 16):
            n += len(chunk)
            if n > SIZE:
                break
            h.update(chunk)
            f.write(chunk)
    if h.hexdigest() != SHA:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("the downloaded voice model is not the expected file")
    os.replace(tmp, to)


def _session():
    with _lock:
        if _net["s"] is None:
            import onnxruntime as ort                      # comes with faster-whisper
            p = _model_path()
            if not p.exists():
                _download(p)
            o = ort.SessionOptions()
            o.intra_op_num_threads, o.inter_op_num_threads = 2, 1
            _net["s"] = ort.InferenceSession(str(p), o, providers=["CPUExecutionProvider"])
        return _net["s"]


def _talk(audio):
    """The part of a recording where someone talks: quiet stretches are cut out."""
    x = np.asarray(audio, dtype=np.float32)
    n = x.size // 320
    if not n:
        return x[:0]
    f = x[: n * 320].reshape(n, 320)
    level = np.sqrt((f ** 2).mean(axis=1))
    top, floor = np.percentile(level, 95), np.percentile(level, 10)
    on = voice_tone._runs(level > max(0.002, top * 0.12, min(floor * 2.5, top * 0.5)), 10)
    return f[on].reshape(-1)


def vector(audio):
    """512 numbers for how a voice sounds (length 1), or None when there is too little talking."""
    x = _talk(audio)
    if x.size < MIN_TALK * RATE:
        return None
    v = _session().run(None, {"feats": features(x[:MAX_AUDIO])[None]})[0][0]
    return (v / max(1e-9, float(np.linalg.norm(v)))).astype(np.float32)


# ───────────────────────── your voice ─────────────────────────
def _profile():
    try:
        at = _path().stat().st_mtime_ns
    except OSError:
        _prof.update(at=None, vecs=None, mean=None)
        return None
    if _prof["at"] != at:
        try:
            v = np.array(json.loads(_path().read_text())["vecs"], dtype=np.float32)
            m = v.mean(axis=0)
            _prof.update(at=at, vecs=v, mean=m / np.linalg.norm(m))
        except Exception as e:
            print("[speaker] cannot read the voiceprint:", e)
            _prof.update(at=at, vecs=None, mean=None)
    return _prof["mean"]


def _save(vecs):
    p = _path()
    model_config.atomic_write(p, json.dumps({"model": SHA[:12], "vecs": [[round(float(x), 5) for x in v] for v in vecs[-KEEP:]]}))
    os.chmod(p, 0o600)


def on():
    return bool(_cfg()["enabled"] and _cfg()["only_my_voice"] and _profile() is not None)


def learn(audio):
    """Replaces the voiceprint. Returns how well the pieces fit together (0 to 1)."""
    x = _talk(audio)
    if x.size < LEARN_TALK * RATE:
        raise ValueError(f"only {x.size / RATE:.0f} s of talking was heard, at least {LEARN_TALK:.0f} s are needed: read on a little longer, closer to the microphone")
    vecs = []
    for secs in (2, 4):                                    # short and long pieces: calls have both
        for i in range(0, x.size - secs * RATE + 1, secs * RATE):
            vecs.append(vector_of_talk(x[i:i + secs * RATE]))
    v = np.array(vecs)
    m = v.mean(axis=0)
    fit = float((v @ (m / np.linalg.norm(m))).mean())
    if fit < 0.5:
        raise ValueError("this did not sound like one voice: try again in a quiet place, alone")
    _save(vecs)
    print(f"[speaker] learned your voice from {x.size / RATE:.0f} s (fit {fit:.2f})")
    return fit


def vector_of_talk(x):
    v = _session().run(None, {"feats": features(x)[None]})[0][0]
    return (v / max(1e-9, float(np.linalg.norm(v)))).astype(np.float32)


def who(audio):
    """("me" | "other" | "", id). "": off, too short, or it could not be worked out. The id is for mine()."""
    if not on():
        return "", ""
    t0 = time.time()
    try:
        v = vector(audio)
    except Exception as e:
        print("[speaker]", type(e).__name__, e)
        return "", ""
    if v is None:
        return "", ""
    score = float(v @ _profile())
    me = score >= _cfg()["voice_match"] / 100
    print(f"[speaker] {'you' if me else 'another voice'} ({score * 100:.0f} %, {time.time() - t0:.2f} s)")
    if me:
        return "me", ""
    vid = uuid.uuid4().hex[:12]
    with _lock:
        _left_out[vid] = (v, time.time())
        while len(_left_out) > 10:
            _left_out.popitem(last=False)
    return "other", vid


def warm_up():
    """Loads the model before the first sentence of a call."""
    if on():
        try:
            vector_of_talk(np.random.default_rng(0).normal(0, 0.01, RATE).astype(np.float32))
        except Exception as e:
            print("[speaker] could not load the voice model:", type(e).__name__, e)


# ───────────────────────── dashboard ─────────────────────────
def status():
    p = _profile()
    return {"learned": p is not None, "pieces": 0 if _prof["vecs"] is None else len(_prof["vecs"]), "on": bool(_cfg()["only_my_voice"]),
            "match": _cfg()["voice_match"]}


def _own(request):
    import api_config
    api_config._own_page(request)


@router.get("/api/speaker")
def speaker_get():
    return status()


@router.post("/api/speaker/learn")
def speaker_learn(request: Request, data: bytes = Body(..., media_type="application/octet-stream")):
    """Raw float32 samples, 16 kHz."""
    _own(request)
    if len(data) > RATE * 4 * 90:
        raise HTTPException(status_code=413, detail="at most 90 seconds")
    try:
        fit = learn(np.frombuffer(data[: len(data) // 4 * 4], dtype=np.float32))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"the voice model could not be loaded ({type(e).__name__}: {str(e)[:120]})")
    return {**status(), "fit": round(fit, 2)}


@router.delete("/api/speaker")
def speaker_forget(request: Request):
    _own(request)
    _path().unlink(missing_ok=True)
    with _lock:
        _left_out.clear()
    return status()


@router.post("/api/speaker/check")
def speaker_check(data: bytes = Body(..., media_type="application/octet-stream")):
    """A sound over Daemon's voice: is it you?"""
    return {"who": who(np.frombuffer(data[: len(data) // 4 * 4], dtype=np.float32))[0]}


@router.post("/api/speaker/mine/{vid}")
def speaker_mine(request: Request, vid: str):
    """"That was me": this way of speaking is added to your voiceprint."""
    _own(request)
    with _lock:
        e = _left_out.pop(vid, None)
    if e is None or _profile() is None:
        raise HTTPException(status_code=404, detail="too long ago")
    _save([*_prof["vecs"], e[0]])
    return status()
