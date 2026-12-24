"""Telling you something in the middle of a call: a background job is done, a timer rang.

While a call is on (web page or phone), such news waits here until nobody has talked for a moment. Then the page (or
phone_bridge.py) starts a turn for it (conversation.news_turn) and Daemon says it in its own words. When no call is on, or the
right moment does not come within WAIT seconds, it goes out the usual way (`later`: a Signal message).
"""
import collections
import threading
import time

WAIT = 120                                  # seconds news waits for a pause
HERE = 8                                    # a call that has not reported for this long is over
_lock = threading.Lock()
_seen = {}                                  # "web" / "phone" -> when that call last reported
_items = collections.deque()
_thread = [None]


def present(where):
    _seen[where] = time.time()


def gone(where):
    _seen.pop(where, None)


def live():
    """A call is on right now."""
    return any(time.time() - t < HERE for t in list(_seen.values()))


def offer(title, text, later, kind="job"):
    """True: it will be told in the call (or `later` is called). False: no call is on, send it yourself."""
    if not live():
        return False
    with _lock:
        _items.append({"kind": kind, "title": title, "text": text, "later": later, "at": time.time(), "tries": 0})
        if _thread[0] is None:
            _thread[0] = threading.Thread(target=_watch, daemon=True, name="announce")
            _thread[0].start()
    return True


def waiting():
    return bool(_items)


def take():
    with _lock:
        return _items.popleft() if _items else None


def back(item):
    """It was not said (you started talking first): once more, then the usual way."""
    item["tries"] += 1
    if item["tries"] >= 3:
        return _later(item)
    with _lock:
        _items.appendleft(item)
        if _thread[0] is None:
            _thread[0] = threading.Thread(target=_watch, daemon=True, name="announce")
            _thread[0].start()


def _later(item):
    try:
        item["later"]()
    except Exception as e:
        print("[news] could not send:", e)


def _watch():
    while True:
        time.sleep(1)
        with _lock:
            over = not live()
            old = [i for i in _items if over or time.time() - i["at"] > WAIT]
            for i in old:
                _items.remove(i)
            if not _items and not old:
                _thread[0] = None
                return
        for i in old:
            _later(i)
