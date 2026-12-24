"""Thinking ahead: the answer is already being written while you may still be finishing your sentence.

At a pause that could be the end of what you say, conversation.think_early() asks the model right away, before it is
known whether you are done. When your turn then starts with the same words, the answer (or what there is of it) is used;
when you go on, it is thrown away. Nothing else happens early: no tool runs, nothing is spoken, shown or saved.

It costs some extra tokens for the answers that are thrown away (they are stopped at once).
config.yaml: live_voice.early (default true).
"""
import collections
import re
import threading
import time

import llm

MAX_AGE = 30                                 # seconds an answer waits for its turn
PER_MINUTE = 20
_lock = threading.Lock()
_starts = collections.deque()
_now = [None]                                # the one that is being written


def words(text):
    return re.findall(r"[\w']+", (text or "").lower())


def same(early, final):
    """The same words. A sentence that turned out to be a question is not the same as the statement."""
    return words(early) == words(final) and not (final.rstrip().endswith("?") and early.rstrip().endswith((".", "!")))


class Answer:
    def __init__(self, client, model, think, tools, messages, text, key):
        self.text, self.key, self.at = text, key, time.time()
        self.chunks, self.done, self.error = [], False, None
        self.stop, self.taken = threading.Event(), False
        self.cond = threading.Condition()
        self.args = (client, model, think, tools, messages)
        threading.Thread(target=self._write, daemon=True, name="early").start()

    def _write(self):
        client, model, think, tools, messages = self.args
        token, stream = llm.kind.set("voice"), None
        try:
            stream = client.chat(model=model, messages=messages, tools=tools or None, stream=True, think=think, once=True)
            for chunk in stream:
                if self.stop.is_set() or (not self.taken and time.time() - self.at > MAX_AGE):
                    break
                with self.cond:
                    self.chunks.append(chunk)
                    self.cond.notify_all()
            else:
                llm._ok()
        except Exception as e:
            self.error = e
        finally:
            if hasattr(stream, "close"):
                try:
                    stream.close()                # ends the request: nothing more is written (or paid for)
                except Exception:
                    pass
            llm.kind.reset(token)
            with self.cond:
                self.done = True
                self.cond.notify_all()

    def stream(self, ask):
        """The chunks, first those that are already there. ask(): the usual request, when this one failed before its first word."""
        i = 0
        try:
            while True:
                with self.cond:
                    while i >= len(self.chunks) and not self.done:
                        self.cond.wait(0.5)
                    if i >= len(self.chunks):
                        break
                    chunk = self.chunks[i]
                i += 1
                yield chunk
            if self.error is not None and i == 0:
                print(f"[early] failed ({self.error}), asking again")
                yield from ask()
            elif self.error is not None:                 # what was said stays, and you see that it is not all
                llm._failed(self.error)
                yield llm._msg(llm.CUT_NOTE)
        finally:
            self.stop.set()


def start(client, model, think, tools, messages, text, key):
    """Begins an answer, unless the same one is already being written. `messages` must be a copy."""
    with _lock:
        a = _now[0]
        if a and not a.taken and not a.stop.is_set() and a.key == key and same(a.text, text) and time.time() - a.at < MAX_AGE:
            return
        now = time.time()
        while _starts and now - _starts[0] > 60:
            _starts.popleft()
        if a and not a.taken:
            a.stop.set()
        _now[0] = None
        if len(_starts) >= PER_MINUTE:
            return
        _starts.append(now)
        _now[0] = Answer(client, model, think, tools, messages, text, key)


def drop():
    """You went on talking: the answer is not wanted any more."""
    with _lock:
        a, _now[0] = _now[0], None
        if a and not a.taken:
            a.stop.set()


def take(text, key):
    """The answer for this turn, or None when there is none that fits."""
    with _lock:
        a, _now[0] = _now[0], None
        if a is None:
            return None
        if a.stop.is_set() or time.time() - a.at > MAX_AGE or a.key != key or not same(a.text, text) or a.error is not None:
            a.stop.set()
            return None
        a.taken = True
        return a
