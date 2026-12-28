"""
otc_shared.py - The shared data (ATM trades, drawings, favorites), as the server keeps it
(docs/server-design.md, 4.). No Qt: the server is a plain Python process.

The data is items, each under a key, with a version number:
  atm/<account>/<trade id>                    an ATM trade
  drawings/<account>/<ticker>/<drawing id>    a chart drawing
  drawings/<account>/_defaults/<tool>         a drawing tool's "Save as default" look
  favorites/<account>/<ticker>                a favorite: {"group", "bid", "ask", "own", "want", "notes"}
  meta/imported                               when the computer's own files were taken in

Only the server changes it, one change at a time. A change names the version it was made from
(base): applied only if the item is still at that version (compare-and-set), so a change made on an
old copy never overwrites someone else's newer one; it is refused, and the asker gets the current
item. Versions only go up (a deleted item keeps its version, data None), so "changed and changed
back" is never taken for unchanged (the ABA case). Each change has an id: one sent twice is done once.
Every applied change gets the next revision number; the whole is saved to shared.json.

Each change is stamped with the time it was made (t). When two copies meet (two main servers after the
computers lost each other, a handover, a new main server), they're merged item by item: each item's
newer change (newer(): the later t, else the higher version) is kept, so nothing changed on either side
is lost (a deletion is a change too). The main server's term is kept in the file as well.
"""

import json
import time
from pathlib import Path

KEEP_RESULTS = 1000         # the answers to the last changes, for a change sent again


FILE_TRIES, FILE_WAIT_S = 20, 0.05     # a file another process is replacing right now: tried again this often


def read_json_file(path):
    """A JSON file that another process replaces now and then (schwab_token.json: the server and the app). Windows
    refuses it for a moment while it's being replaced (PermissionError): read again a little later."""
    for i in range(FILE_TRIES):
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except PermissionError:
            if i == FILE_TRIES - 1:
                raise
            time.sleep(FILE_WAIT_S)


def replace_file(tmp, path):
    """tmp put in path's place (at once: a reader never sees half a file); Windows refuses it while another process
    has path open (reading it): tried again a little later."""
    for i in range(FILE_TRIES):
        try:
            Path(tmp).replace(path)
            return
        except PermissionError:
            if i == FILE_TRIES - 1:
                raise
            time.sleep(FILE_WAIT_S)


def newer(mine, theirs):
    """Item mine was changed after item theirs: the later change time when both have one (made by v2.7.367+),
    else the higher version (a copy only gets ahead in versions by changes the other didn't see)."""
    if not isinstance(mine, dict):
        return False
    if not isinstance(theirs, dict):
        return mine.get("data") is not None
    if mine.get("t") and theirs.get("t"):
        return float(mine["t"]) > float(theirs["t"])
    return int(mine.get("v") or 0) > int(theirs.get("v") or 0)


class SharedStore:
    def __init__(self, path: Path, log=lambda text: None):
        self.path = Path(path)
        self.log = log
        self.rev = 0
        self.term = 0           # the last main server's term this computer knew (kept across restarts)
        self.items = {}         # key -> {"v": version, "data": ... or None (deleted), "t": when changed}
        self.results = {}       # change id -> its answer
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            self.rev = int(saved.get("rev", 0))
            self.term = int(saved.get("term", 0))
            self.items = saved.get("items", {})
        except FileNotFoundError:
            pass
        except (ValueError, AttributeError, TypeError) as e:
            # kept aside, not overwritten: a new one starts (the apps take their files in again)
            bad = self.path.with_suffix(f".bad-{int(time.time())}.json")
            self.path.replace(bad)
            self.log(f"Shared data: {self.path.name} unreadable ({e}); kept as {bad.name}, starting empty")

    def snapshot(self):
        return {"rev": self.rev, "items": self.items}

    def apply(self, change):
        """change: {"id", "key", "base", "data"} (data None: delete). The answer: {"type": "changed",
        ...} (for everyone) or {"type": "refused", ...} (for the asker), and whether it is new."""
        cid, key = str(change.get("id", "")), change.get("key")
        if cid in self.results:
            return self.results[cid], False
        if not isinstance(key, str) or not key or "/" not in key:
            return {"type": "refused", "id": cid, "key": key, "v": 0, "data": None, "why": "bad key"}, False
        item = self.items.get(key) or {"v": 0, "data": None}
        base = change.get("base")
        if base != item["v"]:
            answer = {"type": "refused", "id": cid, "key": key, "v": item["v"], "data": item["data"],
                      "why": "changed meanwhile"}
        else:
            self.rev += 1
            item = {"v": item["v"] + 1, "data": change.get("data"), "t": round(time.time(), 3)}
            self.items[key] = item
            answer = {"type": "changed", "id": cid, "key": key, "v": item["v"], "data": item["data"],
                      "t": item["t"], "rev": self.rev, "by": change.get("by", "")}
            self.save()
        self.results[cid] = answer
        if len(self.results) > KEEP_RESULTS:
            for old in list(self.results)[:len(self.results) - KEEP_RESULTS]:
                del self.results[old]
        return answer, True

    def replace(self, snapshot):
        """(a client) The main server's whole copy."""
        self.rev = int(snapshot.get("rev", 0))
        self.items = dict(snapshot.get("items") or {})
        self.save()

    def newer_than(self, other, skip=()):
        """{key: item} of this copy's items changed after the other copy's (other: a snapshot's items)."""
        return {k: item for k, item in self.items.items() if k not in skip and newer(item, other.get(k))}

    def merge(self, snapshot, skip=()):
        """(a computer becoming the main server) Another copy's items that are newer than this one's,
        taken in (this one's newer ones kept): the keys taken. A taken item's version goes past both."""
        theirs = dict(snapshot.get("items") or {})
        taken = []
        for k, item in theirs.items():
            mine = self.items.get(k)
            if k in skip or not isinstance(item, dict) or not newer(item, mine):
                continue
            v = max(int(item.get("v") or 0), int((mine or {}).get("v") or 0) + (1 if mine else 0))
            self.items[k] = dict(item, v=v)
            taken.append(k)
        self.rev = max(self.rev, int(snapshot.get("rev") or 0)) + (1 if taken else 0)
        if taken:
            self.save()
        return taken

    def set_term(self, term):
        if term != self.term:
            self.term = term
            self.save()

    def take(self, changed):
        """(a client) A change the main server applied."""
        self.items[changed["key"]] = {"v": changed["v"], "data": changed["data"]}
        if changed.get("t"):
            self.items[changed["key"]]["t"] = changed["t"]
        self.rev = max(self.rev, int(changed.get("rev") or 0))
        self.save()

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"rev": self.rev, "term": self.term, "items": self.items}, separators=(",", ":")), encoding="utf-8")
        tmp.replace(self.path)
