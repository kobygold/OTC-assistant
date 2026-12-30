"""
otc_ask_lines.py - The Ask side of Level II over the 1-minute chart (the 1D view): each market maker's ask
price, minute by minute, from the record (market_log, otc_recorder: the tickers streamed - the favorites,
the ATM trades, the chart's), as a line of its own color, with a legend on the chart.

ask_events(folder, ticker, day): [(millis, {market maker: its lowest ask price})], one each time the asks
changed (the record's "L2" lines; the books of each service merged).
ask_slots(events, times): the asks at the end of each candle's minute (the 1D view's Israel times).
money_events(folder, ticker, day): [(millis, bid $, ask $)]: the L2 Total Money - the sum of price x size of
every offer on each side (an ask far above the others - a placeholder offer, like OTCN's at 1.00 - left out).
money_slots(events, times): (bid $, ask $) at the end of each candle's minute.
AskLinesLoader: reads them in a thread (the days before today read once).
"""

import gzip
import json
import threading
from datetime import timedelta
from pathlib import Path

from PyQt6.QtCore import QObject, pyqtSignal

from otc_intraday import israel_time

# distinct colors on black (one blue, one cyan: not two alike), none of them the candles' green / red first
PALETTE = ["#2979ff", "#ff9800", "#e040fb", "#ffeb3b", "#00e5ff", "#ff80ab", "#b2ff59", "#7c4dff",
           "#ffffff", "#a1887f", "#ff5252", "#1de9b6", "#bdbdbd", "#ffd180", "#c51162", "#9e9d24",
           "#8c9eff", "#ff6e40", "#00c853", "#8d6e63"]


# an ask priced more than this many times the lowest ask isn't a real offer (a placeholder: OTCN at 1.00 when the
# others are at 0.0013): left out of the L2 Total Money
FAR_ASK = 10


def l2_lines(folder, ticker, day):
    """The record's "L2" lines of the ticker on a market day (YYYY-MM-DD), oldest first."""
    base = Path(folder) / day / f"{ticker}.jsonl"
    lines = []
    for path, opener in ((base.with_suffix(".jsonl.gz"), gzip.open), (base, open)):
        if not path.exists():
            continue
        try:
            with opener(path, "rt", encoding="utf-8") as f:
                for line in f:
                    if '"L2"' not in line:
                        continue
                    try:
                        x = json.loads(line)
                    except ValueError:
                        continue            # (a line being written)
                    if x.get("k") == "L2":
                        lines.append(x)
        except OSError:
            continue
    lines.sort(key=lambda x: x.get("t", 0))
    return lines


def ask_events(folder, ticker, day, lines=None):
    """The ticker's asks through a market day (YYYY-MM-DD) from the record: [(millis, {mm: lowest ask})],
    oldest first, only when they changed."""
    lines = l2_lines(folder, ticker, day) if lines is None else lines
    books = {}          # service -> {mm: price}
    out, last = [], None
    for x in lines:
        d = x.get("d") or {}
        asks = {}
        for level in d.get("a") or []:
            try:
                price, makers = float(level[0]), level[1]
            except (TypeError, ValueError, IndexError):
                continue
            for m in makers or []:
                if m and m[0] and (m[0] not in asks or price < asks[m[0]]):
                    asks[m[0]] = price
        books[d.get("s", "")] = asks
        merged = {}
        for book in books.values():
            for mm, price in book.items():
                if mm not in merged or price < merged[mm]:
                    merged[mm] = price
        if merged != last:
            out.append((int(x.get("t", 0)), merged))
            last = merged
    return out


def side_money(levels, far=None):
    """The sum of price x size of a book side's levels ([[price, [[mm, size], ...]], ...]); far: levels priced
    more than far x the lowest left out."""
    rows = []
    for level in levels or []:
        try:
            price = float(level[0])
            size = sum(float(m[1] or 0) for m in level[1] or [] if len(m) > 1)
        except (TypeError, ValueError, IndexError):
            continue
        if price > 0 and size > 0:
            rows.append((price, size))
    if far and rows:
        low = min(price for price, _ in rows)
        rows = [(price, size) for price, size in rows if price <= low * far]
    return sum(price * size for price, size in rows)


def money_events(folder, ticker, day, lines=None):
    """The L2 Total Money through a market day: [(millis, bid $, ask $)] oldest first, only when it changed (the
    services' books added up; on the Ask side an offer far above the others left out: FAR_ASK)."""
    lines = l2_lines(folder, ticker, day) if lines is None else lines
    books = {}          # service -> (bid $, ask $)
    out, last = [], None
    for x in lines:
        d = x.get("d") or {}
        if not d.get("b") and not d.get("a"):
            continue            # (an empty book - Schwab's after the close -: not none offered, none told)
        books[d.get("s", "")] = (side_money(d.get("b")), side_money(d.get("a"), FAR_ASK))
        now = (sum(b for b, _ in books.values()), sum(a for _, a in books.values()))
        if now != last:
            out.append((int(x.get("t", 0)), *now))
            last = now
    return out


def money_slots(events, times):
    """(bid $, ask $) for each candle (times: its minute's Israel time, oldest first): as the minute ended; None before
    the record has any."""
    stamped = [(israel_time(t), b, a) for t, b, a in events]
    out, j, now = [], 0, None
    for start in times:
        end = start + timedelta(minutes=1)
        while j < len(stamped) and stamped[j][0] < end:
            now = stamped[j][1:]
            j += 1
        out.append(now)
    return out


def ask_slots(events, times):
    """{mm: price} for each candle (times: its minute's Israel time, oldest first): each market maker's lowest ask
    during its minute - the ask it had as the minute started, and each one it had in it (an offer taken or pulled
    within the minute is still seen: where it could be bought from); None before the record has any."""
    stamped = [(israel_time(t), asks) for t, asks in events]
    out, j, now = [], 0, None
    for start in times:
        end = start + timedelta(minutes=1)
        while j < len(stamped) and stamped[j][0] < start:      # (the asks as the minute starts)
            now = stamped[j][1]
            j += 1
        low = dict(now) if now else {}
        while j < len(stamped) and stamped[j][0] < end:
            now = stamped[j][1]
            for mm, price in now.items():
                if mm not in low or price < low[mm]:
                    low[mm] = price
            j += 1
        out.append(low or None)
    return out


def colors_for(slots, known=None):
    """{mm: color}: the ones known keep theirs; new ones the next colors (by name), so a color doesn't move."""
    colors = dict(known or {})
    names = sorted({mm for s in slots if s for mm in s} - set(colors))
    for mm in names:
        colors[mm] = PALETTE[len(colors) % len(PALETTE)]
    return colors


class AskLinesLoader(QObject):
    """done(kind, ticker, times, slots) in the GUI thread: kind "asks": the asks of each of the 1D view's candles
    (ask_slots); "money": the L2 Total Money of each (money_slots)."""
    done = pyqtSignal(str, str, list, list)

    def __init__(self, folder, parent=None):
        super().__init__(parent)
        self.folder = folder
        self.cache = {}         # (ticker, day) -> events, for the days before the newest one (they don't change)
        self.lock = threading.Lock()

    def request(self, ticker, times, days, kind="asks"):
        """days: the market days of the candles (YYYY-MM-DD), oldest first; kind: "asks" or "money"."""
        threading.Thread(target=self._run, args=(kind, ticker, list(times), list(days)), daemon=True).start()

    def _run(self, kind, ticker, times, days):
        events_of, slots_of = (money_events, money_slots) if kind == "money" else (ask_events, ask_slots)
        try:
            events = []
            for n, day in enumerate(days):
                with self.lock:
                    cached = self.cache.get((kind, ticker, day))
                if cached is None:
                    cached = events_of(self.folder, ticker, day)
                    if n < len(days) - 1:
                        with self.lock:
                            self.cache[(kind, ticker, day)] = cached
                events += cached
            self.done.emit(kind, ticker, times, slots_of(events, times))
        except Exception:
            self.done.emit(kind, ticker, times, [])
