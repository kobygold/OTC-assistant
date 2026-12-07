"""1-minute candles from Schwab for the chart's 1D view, read in a background thread.

Only minutes with trades have a candle, as in thinkorswim. The times are Israel time; each candle
also keeps its US market (Eastern) date, which separates the trading days on the chart."""

import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PyQt6.QtCore import QObject, pyqtSignal

from otc_chart import eastern_date

DAYS = 10       # calendar days of 1-minute candles to read
MARKET_LOG = Path(__file__).resolve().parent / "market_log"     # the stream's record (otc_recorder)
MIN_RECORDED = 1        # a recorded minute added from this volume (all: the small ones, odd lots that Schwab's
                        # history never counts, too - marked as all the recorded)


def israel_time(millis: float) -> datetime:
    """A time in milliseconds since 1970 as Israel time (without a time zone attached). Without
    time zone data, the computer's own time zone is used."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(millis / 1000, ZoneInfo("Asia/Jerusalem")).replace(tzinfo=None)
    except Exception:
        return datetime.fromtimestamp(millis / 1000)


def schwab_candles(client, ticker, days=DAYS):
    """Schwab's 1-minute candles of the last `days` calendar days (extended hours too): [{"datetime" (ms), "open",
    "high", "low", "close", "volume"}], oldest first."""
    r = client.get_price_history_every_minute(
        ticker, start_datetime=datetime.now(timezone.utc) - timedelta(days=days), need_extended_hours_data=True)
    if r.status_code != 200:
        raise RuntimeError(f"Schwab price history: HTTP {r.status_code} {r.text[:150]}")
    return r.json().get("candles", [])


def recorded_minutes(lines):
    """1-minute candles made from a day's recorded Level 1 stream (otc_recorder's lines): each rise of the day's
    volume is a trade - at its last price when the update has it, else the new high / low it made, else the last
    price so far -, at its trade time when the update has it (else the update's time). A full quote ("Q": the day's
    first, or the app started again) only sets where the volume stands (what traded before it isn't known).
    Returns ({minute's start ms: [open, high, low, close, volume, its trades [[price, shares]]]}, the day's volume
    recorded)."""
    out, vol, last, high, low = {}, None, None, None, None
    for line in lines:
        k, d = line.get("k"), line.get("d") or {}
        if k not in ("Q", "L1"):
            continue
        new = d.get("TOTAL_VOLUME")
        price = d.get("LAST_PRICE")
        if price is None and d.get("HIGH_PRICE") and (high is None or d["HIGH_PRICE"] > high):
            price = d["HIGH_PRICE"]
        elif price is None and d.get("LOW_PRICE") and (not low or d["LOW_PRICE"] < low):
            price = d["LOW_PRICE"]
        if k == "L1" and new is not None and vol is not None and new > vol and (price or last):
            t = line.get("t") or 0
            tt = d.get("TRADE_TIME_MILLIS")
            when = tt if tt and 0 <= t - tt < 120_000 else t
            px = price or last
            m = int(when // 60_000 * 60_000)
            c = out.get(m)
            if c is None:
                out[m] = [px, px, px, px, float(new - vol), [[px, float(new - vol)]]]
            else:
                c[1], c[2], c[3], c[4] = max(c[1], px), min(c[2], px), px, c[4] + new - vol
                c[5].append([px, float(new - vol)])
        if new is not None:
            vol = new
        if d.get("LAST_PRICE"):
            last = d["LAST_PRICE"]
        if d.get("HIGH_PRICE"):
            high = d["HIGH_PRICE"]
        if d.get("LOW_PRICE"):
            low = d["LOW_PRICE"]
    return out, vol or 0


def fill_from_record(candles, ticker, folder=MARKET_LOG, days=DAYS):
    """Schwab's 1-minute candles with the minutes its history left out - trades our stream recorded (some OTC
    trades never reach Schwab's history, often the open's) - added: a day's recorded minutes that Schwab has no
    candle for, when Schwab's volume of that day is short of the recorded one - those of MIN_RECORDED shares at
    least, and no more of them than the shortfall. The added candles have "recorded": True and "trades": their
    [[price, shares]] (the Histogram tab's volume at each price). Oldest first."""
    from otc_recorder import read_day
    folder = Path(folder)
    if not folder.is_dir():
        return candles
    have = {int(c["datetime"]) for c in candles}
    by_day = {}
    for c in candles:
        d = eastern_date(c["datetime"])
        by_day[d] = by_day.get(d, 0) + float(c.get("volume") or 0)
    since = (datetime.now(timezone.utc) - timedelta(days=days)).date().isoformat()
    added = []
    for day_dir in sorted(folder.iterdir()):
        name = day_dir.name
        if not day_dir.is_dir() or name < since or not (
                (day_dir / f"{ticker}.jsonl").exists() or (day_dir / f"{ticker}.jsonl.gz").exists()):
            continue
        try:
            minutes, total = recorded_minutes(read_day(folder, name, ticker))
        except (OSError, ValueError):
            continue
        day = datetime.fromisoformat(name).date()
        short = total - by_day.get(day, 0)
        for m, (o, h, l, cl, v, trades) in sorted(minutes.items()):
            if m not in have and eastern_date(m) == day and MIN_RECORDED <= v <= short:
                short -= v
                added.append({"datetime": m, "open": o, "high": h, "low": l, "close": cl, "volume": v,
                              "recorded": True, "trades": trades})
    return sorted(candles + added, key=lambda c: c["datetime"]) if added else candles


_reader = {"client": None, "lock": threading.Lock()}


def read_candles(settings, token_path, ticker, days=DAYS):
    """schwab_candles() on a client of this module's own (one call at a time) - for a thread; raises when there's
    no Schwab login."""
    key = settings.get("schwab_app_key", "").strip()
    secret = settings.get("schwab_app_secret", "").strip()
    if not (key and secret and token_path and Path(token_path).exists()):
        raise RuntimeError("log in to Schwab first (the Level II panel)")
    with _reader["lock"]:
        if _reader["client"] is None:
            from otc_server_link import make_client
            _reader["client"] = make_client(key, secret)     # on the server's token
        return schwab_candles(_reader["client"], ticker, days)


class MinuteLoader(QObject):
    """done(ticker, rows, error) arrives in the GUI thread. rows: (Israel time, open, high, low,
    close, volume, None, market date, recorded - a minute Schwab's history left out, made from our stream's
    record -, its trades [[price, shares]] when recorded), oldest first; error is "" when it worked."""
    done = pyqtSignal(str, list, str)

    def __init__(self, settings: dict, token_path: Path):
        super().__init__()
        self.settings, self.token_path = settings, token_path
        self._lock = threading.Lock()       # one Schwab call at a time
        self._client = None
        self.record = MARKET_LOG     # the stream's record: the minutes Schwab's history left out

    def request(self, ticker):
        threading.Thread(target=self._run, args=(ticker,), name="minutes", daemon=True).start()

    def _run(self, ticker):
        try:
            with self._lock:
                rows = self._fetch(ticker)
            self.done.emit(ticker, rows, "")
        except Exception as e:      # never let the thread die silently
            self.done.emit(ticker, [], f"{type(e).__name__}: {e}")

    def _fetch(self, ticker):
        key = self.settings.get("schwab_app_key", "").strip()
        secret = self.settings.get("schwab_app_secret", "").strip()
        if not (key and secret and self.token_path.exists()):
            raise RuntimeError("log in to Schwab first (the Level II panel)")
        from otc_server_link import make_client
        if self._client is None:
            self._client = make_client(key, secret)     # on the server's token
        rows = []
        for c in fill_from_record(schwab_candles(self._client, ticker), ticker, self.record):
            ms = c["datetime"]
            rows.append((israel_time(ms), c["open"], c["high"], c["low"], c["close"],
                         float(c.get("volume") or 0), None, eastern_date(ms), bool(c.get("recorded")),
                         c.get("trades")))
        return rows
