"""
otc_miniapp_views.py - The Telegram Mini App's views, made by the main server's app with the desktop's own code
(docs/miniapp-plan.md, 1.): the phone draws them, it computes nothing.

The server asks for the keys its phones want ({"type": "mini_want", "keys": ["favs/159", "trades/159"]}); every
second, while some are wanted and this app is the one that decides (the main server's), each is made again and
sent when it changed ({"type": "mini_view", "key", "data"}).

  favs/<account>    the Mini Favorites in their order: star, steps, Check L1/L2, last / change, Bid / Ask (and
                    which way each moved last), the ticker's risk sign
  trades/<account>  the ATM Trades table, cell by cell (text, color, background, bold, tooltip): a copy of the
                    Monitor tab's table, for that account, with every trade's orders opened under it
  chart/<account>/<ticker>/<range>  its chart: the desktop's chart widget (a hidden copy, dressed as the desktop's:
                    the same drawings, orders, alerts, bounce range, tags), drawn at the phone's size as a picture
  orders/<account>  the Monitor tab: its All Orders and Stocks owned tables (hidden copies, every status: the phone
                    filters), cell by cell, and the account's Order Log; the account chosen on the main server's app
  alerts/<account>  the account's price / volume alerts, as the alerts' own describe() words them
  card/<account>/<ticker>  the ticker's card and checklist: the desktop's checklist panel (a hidden copy of it, fed
                    the ticker's candles, quote and book), read row by row; the bar over its chart; its Level II
                    with the market makers' signs (the Level II box's own functions)
  hist/<account>/<ticker>  its volume histogram (the desktop's, on the right of Level II): each day's volume at each
                    price, from the 1D chart's 1-minute candles (Schwab's and our stream's record), at the finest
                    step (the phone adds steps up for a bigger one)
"""

import json
import re
import threading

from PyQt6.QtCore import QObject, Qt, QTimer

import otc_checklist as checklist
from otc_trade import fmt_price, steps_score, trade_steps

TICK_MS = 1000
CANDLES_S = 300             # a card's candles (and bounce range) read again this often
RELOADS_S = 60              # its market makers caught refilling: looked for again this often (as the Level II box)
MAX_CARDS = 6               # hidden checklists kept at most (the tickers the phones show)
MINI_PRICES = "checklist_mini/"     # the shared data: checklist_mini/<account>/<ticker> - the Mini App's own typed /
                                    # pinned checklist values (the desktops' are checklist/...: the two kept apart)
# the ATM tab's filters the phone may change: (key, the tab's box, the phone's label)
SCAN_FILTERS = (("lookback", "af_lookback", "Look back (days)"), ("gap", "af_gap", "Min gap %"),
                ("tol", "af_tol", "Touch within ± %"), ("legs", "af_legs", "Min legs"),
                ("pmin", "af_pmin", "Price from"), ("pmax", "af_pmax", "Price to (0: no limit)"),
                ("dollar", "af_dollar", "Min $ volume"), ("days", "af_days", "Min days in range"),
                ("checks", "af_checks", "Min checks (0: all)"))
NEWS_S = 30                 # a card's news (the desktop's News panel's) read again this often
NEWS_ROWS = 400             # its newest ones sent (a year)
HIST_LEVELS = 1500          # a histogram day's price steps at most (a wider day: a bigger finest step)
SCAN_ROWS = 300            # the ATM scanner's rows sent to the phone (its best ones, as the table shows them)
CHART_W, CHART_H, CHART_DPR = 390, 500, 2       # the phone's chart: its size in points, drawn at twice the pixels
CLOSE_ASK_S = 20            # a ticker's last close asked of the server again (no answer yet) after this long
MINUTES_S = 60              # a 1D chart's 1-minute candles read again this often (as the desktop's)
MARK = re.compile(r"color:\s*([#\w]+)[^>]*>([^<]*)<")
COLOR = re.compile(r"(?<![-\w])color:\s*([#\w]+)")


def color_of(brush):
    """A cell's brush as "#rrggbb", or "" when it has none."""
    return brush.color().name() if brush is not None and brush.style() != Qt.BrushStyle.NoBrush else ""


def table_rows(table, columns):
    """A QTableWidget's rows as [{"cells": {title: {"t", "c", "bg", "b", "tip", "steps"}}}] (the desktop's cells)."""
    rows = []
    for r in range(table.rowCount()):
        cells = {}
        for col, (title, _tip) in enumerate(columns):
            item = table.item(r, col)
            if item is None:
                continue
            cell = {"t": item.text()}
            fg, bg = color_of(item.foreground()), color_of(item.background())
            if fg:
                cell["c"] = fg
            if bg:
                cell["bg"] = bg
            if item.font().bold():
                cell["b"] = 1
            if item.toolTip():
                cell["tip"] = item.toolTip()
            steps = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(steps, list) and len(steps) == 4 and all(isinstance(x, str) for x in steps):
                cell["steps"] = steps
                if item.data(Qt.ItemDataRole.UserRole + 2) is True:     # (a canceled trade's: its ✔ gray)
                    cell["off"] = 1
            if len(cell) > 1 or cell["t"]:
                cells[title] = cell
        rows.append({"cells": cells})
    return rows


def style_colors(sheet, name=None):
    """A button's colors {"bg", "fg"} as a Qt style sheet gives them (not its :hover / :disabled): the rules for
    QPushButton#<name> (the checklist panel's sheet), or a button's own sheet (name None)."""
    out = {}
    for sel, body in re.findall(r"([^{}]+)\{([^}]*)\}", sheet or ""):
        sels = [x.strip() for x in sel.split(",")]
        if name is not None and not any(x.endswith(f"QPushButton#{name}") for x in sels):
            continue
        if name is None and not any(x.endswith("QPushButton") or x == "" for x in sels):
            continue
        for prop, key in (("background", "bg"), ("color", "fg")):
            m = re.search(rf"(?<![-\w]){prop}:\s*([#\w]+)", body)
            if m:
                out[key] = m.group(1)
    return out


def cell_button(table, row, title, columns):
    """The desktop table's button in that cell (Change, Cancel, Sell on Bid...), or None."""
    from PyQt6.QtWidgets import QPushButton
    col = next((i for i, (t, _tip) in enumerate(columns) if t == title), None)
    w = table.cellWidget(row, col) if col is not None else None
    if w is None:
        return None
    return w if isinstance(w, QPushButton) else w.findChild(QPushButton)


def table_buttons(table, row, columns):
    """The row's buttons as the desktop shows them: {column: {"text", "enabled", "tip"}} (the phone's)."""
    out = {}
    for title, _tip in columns:
        b = cell_button(table, row, title, columns)
        if b is not None and not b.isHidden():
            out[title] = {"text": b.text(), "enabled": b.isEnabled(), "tip": b.toolTip(), **style_colors(b.styleSheet())}
    return out


class MiniViews(QObject):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.keys = set()
        self.sent = {}              # key -> the JSON last sent
        self.quotes = {}            # ticker -> its Level 1 fields so far (the stream's)
        self.moved = {}             # (ticker, field) -> +1 / -1: the way it moved last (green / red)
        self.tables = {}            # account -> the hidden ATM Trades table made for it
        self.books = {}             # ticker -> (bids, asks): the stream's Level II
        self.closes = {}            # ticker -> its market at the last close (the server's at_close), when held
        self.close_asked = {}       # ticker -> when it was asked
        self.sizes = {}             # (ticker, side, mm) -> (its last size, +1 / -1 its last change)
        self.cards = {}             # ticker -> {"panel": the hidden checklist, "candles": time read}
        self.reloads = {}           # ticker -> (time looked, {mm: its refill events}, {mm: its bid's events})
        self.charts = {}            # (ticker, range) -> {"chart": the hidden chart, "read": time its candles were read}
        self.minutes = {}           # ticker -> its 1-minute candles (the Mini App's own reader: the desktop's is its chart's)
        self.minute_loader = None
        self.msettings = None       # the Mini App checklists' settings (the desktop's, their typed prices their own)
        self.msettings_of = None    # (the account they're of)
        self.trade_sigs = {}        # ticker -> its ATM trade's orders as last seen (a new / changed one: synced)
        self.news_read = {}         # ticker -> (time read, its News section)
        self.chart_hide = {}        # account -> the labels its phone hid on the chart: q (Bid / Ask), l (Level II),
                                    # p (the price), b (the bounce range's), o (the open orders')
        self.hist_asked = {}        # ticker -> when its 1-minute candles were asked for the histogram
        self.hists = {}             # ticker -> (the minutes it was made of, the histogram view)
        self.timer = QTimer(self)
        self.timer.setInterval(TICK_MS)
        self.timer.timeout.connect(self.tick)
        win.server.message.connect(self.on_message)
        win.level2.any_quote.connect(self.on_quote)
        win.level2.any_book.connect(self.on_book)
        win.checklist.atm.changed.connect(self.on_trades_changed)

    # ---- from the server ----
    def on_message(self, msg):
        if msg.get("type") == "mini_zoom":
            self.zoom(msg)
            return
        if msg.get("type") == "at_close" and msg.get("ticker") in self.close_asked:
            self.closes[msg["ticker"]] = msg
            return
        if msg.get("type") != "mini_want":
            return
        self.keys = {str(k) for k in msg.get("keys") or []}
        self.sent = {k: v for k, v in self.sent.items() if k in self.keys}
        for account in [a for a in self.tables if isinstance(a, str) and a != "monitor" and f"trades/{a}" not in self.keys]:
            self.tables.pop(account).deleteLater()
        for key in [a for a in self.tables if isinstance(a, tuple)              # (a ticker's history: its card's)
                    and not any(k.startswith(f"card/{a[1]}/") for k in self.keys)]:
            self.tables.pop(key).deleteLater()
        if "monitor" in self.tables and not any(k.startswith("orders/") for k in self.keys):
            for t in self.tables.pop("monitor").values():
                t.deleteLater()
        wanted_charts = {tuple(k.split("/")[2:4]) for k in self.keys if k.startswith("chart/") and k.count("/") == 3}
        for c in [c for c in self.charts if c not in wanted_charts]:
            self.charts.pop(c)["chart"].deleteLater()
        tickers = {k.split("/")[2] for k in self.keys if k.startswith(("card/", "chart/")) and k.count("/") >= 2}
        for t in [t for t in self.cards if t not in tickers]:
            self.cards.pop(t)["panel"].deleteLater()
        if tickers != getattr(self.win, "mini_tickers", set()):
            self.win.mini_tickers = tickers         # (streamed: their quote and book live)
            self.win.update_tracked()
        if self.keys:
            self.timer.start()
            QTimer.singleShot(0, self.tick)
        else:
            self.timer.stop()

    def on_quote(self, ticker, q):
        old = self.quotes.setdefault(ticker, {})
        for k in ("BID_PRICE", "ASK_PRICE", "LAST_PRICE", "BID_SIZE", "ASK_SIZE"):
            v = q.get(k)
            if v is not None and old.get(k) is not None and v != old[k]:
                self.moved[(ticker, k)] = 1 if v > old[k] else -1
        old.update({k: v for k, v in q.items() if v is not None})

    def on_book(self, ticker, bids, asks):
        for side, rows in (("BID", bids), ("ASK", asks)):
            for mm, _price, size, *_ in rows:
                old = self.sizes.get((ticker, side, mm))
                trend = (1 if size > old[0] else -1) if old and size != old[0] else (old[1] if old else 0)
                self.sizes[(ticker, side, mm)] = (size, trend)
        self.books[ticker] = (list(bids), list(asks))

    # ---- the market shown: the stream's, or outside the market's hours the last close's (as the desktop) ----
    def held(self):
        """Outside the market's hours with "Hold last L1/L2 at end of day" on: the desktop's Level II shows the
        last close's market, and so does the phone."""
        return self.win.live_held()

    def close_of(self, ticker):
        """The ticker's market at the last close (from the server's record), asked once a close."""
        import time
        from otc_recorder import last_close
        day, _ = last_close()
        day = day.isoformat() if day else None
        c = self.closes.get(ticker)
        if c is not None and c.get("day") == day:
            return c
        if time.time() - self.close_asked.get(ticker, 0) > CLOSE_ASK_S:
            self.close_asked[ticker] = time.time()
            self.win.server.send({"type": "at_close", "ticker": ticker})
        return None

    def market(self, ticker):
        """(quote, bids, asks, note): what the desktop's Level II would show for the ticker now; note: its
        "Held at the close" line (empty when live)."""
        from datetime import datetime
        if not self.held():
            bids, asks = self.books.get(ticker, ([], []))
            return self.quotes.get(ticker, {}), bids, asks, ""
        c = self.close_of(ticker)
        if c is None:
            return {}, [], [], f"Held at the close · reading {ticker}'s close..."
        close, at = c.get("close"), c.get("at")
        when = datetime.fromtimestamp(close / 1000).strftime("%a %b %d, %H:%M") if close else "?"
        if c.get("q") is None:
            return {}, [], [], f"Held at the close ({when}) · {ticker} wasn't recorded before it"
        note = f"Held at the close ({when})" + (f" · last update {datetime.fromtimestamp(at / 1000):%H:%M:%S}" if at else "")
        return (c.get("q") or {}, [tuple(r) for r in c.get("bids") or []], [tuple(r) for r in c.get("asks") or []], note)

    def tick(self):
        atm = self.win.checklist.atm
        if not self.keys or not atm.decides():      # (only the main server's app answers)
            return
        for key in sorted(self.keys):
            try:
                data = self.build(key)
            except Exception as e:          # (never stops the app)
                data = {"error": f"{type(e).__name__}: {e}"}
            if data is None:
                continue
            text = json.dumps(data, sort_keys=True, default=str)
            if self.sent.get(key) != text:
                self.sent[key] = text
                self.win.server.send({"type": "mini_view", "key": key, "data": data})

    def zoom(self, msg):
        """A phone pinched or panned its chart: the hidden chart shows those candles (as the desktop's wheel and
        drag: the same limits), drawn and sent at once (even if the same: the phone waits for it). Its cursor: the
        desktop's crosshair at that point (the hidden chart's mouse: its candle's values on the info line, the price
        and date tags), until the phone takes it away."""
        from PyQt6.QtCore import QPointF
        from otc_chart import MAX_RIGHT_EMPTY_BARS
        key = str(msg.get("key") or "")
        parts = key.split("/")
        if "hide" in msg and len(parts) == 4:      # (kept before the chart is there: it's sent with the subscribing)
            self.chart_hide[parts[1]] = str(msg["hide"])
        if key not in self.keys or len(parts) != 4 or not self.win.checklist.atm.decides():
            return
        c = self.charts.get((parts[2], parts[3]))
        if c is None:
            return
        chart = c["chart"]
        if not chart.dates:
            return
        if "cursor" in msg:
            cur = msg["cursor"]
            chart.mouse = QPointF(float(cur[0]), float(cur[1])) if cur else None
            if not cur:
                chart.cursor_point = None
        if msg.get("reset"):
            chart.reset_view()
        elif "count" in msg:
            chart.count = min(max(float(msg["count"]), 12.0), len(chart.dates) + MAX_RIGHT_EMPTY_BARS)
            chart.first = chart._clamp_first(float(msg["first"]))
        self.sent.pop(key, None)
        try:
            data = self.build(key)
        except Exception as e:          # (never stops the app)
            data = {"error": f"{type(e).__name__}: {e}"}
        if data is not None:
            self.sent[key] = json.dumps(data, sort_keys=True, default=str)
            self.win.server.send({"type": "mini_view", "key": key, "data": data})

    def build(self, key):
        what, _, account = key.partition("/")
        if what == "favs":
            return self.favs(account)
        if what == "trades":
            return self.trades(account)
        if what == "orders":
            return self.orders(account)
        if what == "alerts":
            return self.alerts(account)
        if what == "news":
            return self.news(account)
        if what == "scan":
            return self.scan()
        if what == "card":
            account, _, ticker = account.partition("/")
            return self.card(account, ticker)
        if what == "hist":
            account, _, ticker = account.partition("/")
            return self.histogram(ticker)
        if what == "chart":
            account, ticker, rng = account.split("/")
            return self.chart(account, ticker, rng)
        return None

    # ---- the views ----
    def favs_of(self, account):
        """The account's favorites: the chosen account's as the app has them, another's from the shared data."""
        w = self.win
        if account == w.settings.get("schwab_account") or not getattr(w, "shared_imported", False):
            return dict(w.favs)
        from otc_daily_gui import FAV_GROUPS
        return {t: f for t, f in w.shared.get(f"favorites/{account}/").items()
                if isinstance(f, dict) and f.get("group") in FAV_GROUPS}

    def favs(self, account):
        from otc_daily_gui import FAV_GROUPS, RISK_COLORS, ticker_risk
        w = self.win
        favs = self.favs_of(account)
        rows = []
        for t in sorted(favs, key=lambda t: w.fav_order(t, favs, account)):
            g = favs[t].get("group")
            e = w.fav_atm_trade(t, account)
            q = self.quotes.get(t, {})
            m = w.checklist.atm.market.get(t, {})
            close, change, name = w.fav_side_info.get(t, (None, None, ""))
            last = q.get("LAST_PRICE") or close
            if q.get("LAST_PRICE") and q.get("CLOSE_PRICE"):
                change = q["LAST_PRICE"] / q["CLOSE_PRICE"] - 1
            bid = q.get("BID_PRICE") or (m.get("bid") or [None])[0]
            ask = q.get("ASK_PRICE") or (m.get("ask") or [None])[0]
            c = w.atm_checks.get(t) if account == w.settings.get("schwab_account") else None
            risk = ticker_risk(t)
            rows.append({
                "ticker": t, "name": name, "group": g, "group_name": FAV_GROUPS.get(g, ("", ""))[0],
                "group_color": FAV_GROUPS.get(g, ("", "#888888"))[1],
                "steps": trade_steps(e) if e else None, "score": steps_score(e) if e else None,
                "state": e.get("state") if e else None,
                "checks": None if c is None else c.get("passed"), "total": len(checklist.SCAN_CHECKS),
                "last": last, "change": change, "bid": bid, "ask": ask,
                "bid_moved": self.moved.get((t, "BID_PRICE"), 0), "ask_moved": self.moved.get((t, "ASK_PRICE"), 0),
                "risk": {"level": risk[0], "color": RISK_COLORS[risk[0]][0],
                         "tip": _plain(risk[1])} if risk else None,
                "notes": favs[t].get("notes", "")})
        return {"account": account, "rows": rows}

    def trades(self, account):
        """The Monitor tab's ATM Trades table for the account (a hidden copy of it), every trade's orders open."""
        from otc_atm_trades import COLUMNS, ORDER_SUB_TITLES, AtmTable
        w = self.win
        atm = w.checklist.atm
        table = self.tables.get(account)
        if table is None:
            table = self.tables[account] = AtmTable(atm)
            table.hide()
            table.account = account
        table.period_days = w.monitor_period.currentData() or 0     # (the desktop's period)
        ids = {e["id"] for e in atm.entries if e.get("account") == account}
        if table.expanded != ids:
            table.expanded = ids
            table.signature = None
        table.rebuild()
        rows = table_rows(table, COLUMNS)
        out = []
        for row, eid in zip(rows, table.ids + [None] * (len(rows) - len(table.ids))):
            cells = row["cells"]
            if eid:
                e = atm.find(eid) or {}
                out.append({"kind": "trade", "id": eid, "ticker": e.get("ticker"), "state": e.get("state"),
                            "cells": cells})
            elif cells.get("Ticker", {}).get("t") == ORDER_SUB_TITLES["Ticker"][0]:
                out.append({"kind": "titles", "cells": cells})
            else:
                out.append({"kind": "order", "cells": cells})
        return {"account": account, "columns": [t for t, _ in COLUMNS],
                "sub_titles": {k: v[0] for k, v in ORDER_SUB_TITLES.items()}, "rows": out}


    # ---- the Monitor tab's orders, stocks owned and Order Log; the alerts ----
    def orders(self, account):
        from otc_atm_trades import ORDER_COLUMNS, ORDER_SHOW, POS_COLUMNS, PositionsTable, SchwabOrdersTable
        w = self.win
        if account != w.checklist.atm.chosen_account():
            return {"account": account, "other": True,
                    "note": f"The orders of ...{account}: choose it at the top of the main server's app's Monitor tab."}
        tables = self.tables.setdefault("monitor", {})
        if not tables:
            tables["orders"], tables["owned"] = SchwabOrdersTable(w.checklist.atm), PositionsTable(w.checklist.atm)
            for t in tables.values():
                t.hide()
        orders, owned = tables["orders"], tables["owned"]
        orders.period_days = w.monitor_period.currentData() or 0
        orders.status_show = set(ORDER_SHOW)            # (every status: the phone filters)
        orders.rebuild()
        owned.rebuild()
        ids = [o["id"] for o in orders.orders()]
        rows = table_rows(orders, ORDER_COLUMNS)
        for r, (row, o) in enumerate(zip(rows, orders.orders())):
            row.update(id=o["id"], open=bool(o.get("open")), ticker=o.get("ticker"), atm=bool(o.get("atm_order")),
                       status=o.get("status"), price=o.get("price"), buttons=table_buttons(orders, r, ORDER_COLUMNS))
            edit = orders.edits.get(o.get("key"))           # the New limit box (Change sends it)
            if edit is not None:
                row["limit"] = edit.text() or o.get("price")
        owned_rows = table_rows(owned, POS_COLUMNS)
        for r, row in enumerate(owned_rows):
            item = owned.item(r, 0)
            row.update(ticker=(item.text() if item else "").strip(), buttons=table_buttons(owned, r, POS_COLUMNS))
        return {"account": account, "columns": [t for t, _ in ORDER_COLUMNS], "rows": rows[:len(ids)],
                "show": list(ORDER_SHOW), "owned_columns": [t for t, _ in POS_COLUMNS], "owned": owned_rows,
                "log": w.order_log_for(account)[:300], "period": w.monitor_period.currentText()}

    def alerts(self, account):
        import otc_alerts
        out = []
        for a in sorted(self.win.alerts(account), key=lambda a: (a.get("state") != "active", str(a.get("created") or "")),
                        reverse=False):
            out.append({"id": a.get("id"), "ticker": a.get("ticker"), "text": otc_alerts.describe(a),
                        "state": a.get("state"), "created": a.get("created"), "by": a.get("by"),
                        "triggered_at": a.get("triggered_at"), "triggered_value": a.get("triggered_value")})
        return {"account": account, "alerts": out}

    def scan(self):
        """The ATM tab's scanner: its results as its table shows them (the filters, the order, the Checks), its
        status, and whether a scan or a Check L1/L2 runs. The phone's Scan / Check L1/L2: the tab's own buttons
        (otc_miniapp_orders, kind "scan")."""
        from otc_daily_gui import FAV_GROUPS, RISK_COLORS, ticker_risk
        w = self.win
        tbl, names = w.atm_table, w.atm_columns
        rows = []
        for row in table_rows(tbl, [(n, "") for n in names])[:SCAN_ROWS]:
            cells = row["cells"]
            ticker = (cells.get("Ticker") or {}).get("t", "")
            if not ticker:
                continue
            risk, g = ticker_risk(ticker), w.fav_group(ticker)
            row.update(ticker=ticker,
                       risk={"level": risk[0], "color": RISK_COLORS[risk[0]][0], "tip": _plain(risk[1])} if risk else None,
                       fav={"group": g, "color": FAV_GROUPS[g][1]} if g else None)
            cells.pop("Risk", None)
            cells.pop("Fav", None)
            rows.append(row)
        checking = bool(w.probe.running or w.atm_check_job is not None)
        filters = []
        for key, attr, label in SCAN_FILTERS:
            box = getattr(w, attr)
            filters.append({"key": key, "label": label, "value": box.value(), "min": box.minimum(), "max": box.maximum(),
                            "decimals": box.decimals() if hasattr(box, "decimals") else 0,
                            "step": box.singleStep(), "price": type(box).__name__ == "PriceSpinBox",
                            "tip": box.toolTip()})
        return {"filters": filters, "skip": w.af_skip.isChecked(),
                "tiers": [{"name": g, "on": cb.isChecked()} for g, cb in w.af_tiers.items()],
                "rows": rows, "shown": tbl.rowCount(), "status": w.atm_status.text(),
                "scanning": w.atm_job is not None and w.atm_job.is_alive(), "checking": checking,
                "check_from": w.check_from, "loaded": w.atm_loaded is not None,
                "progress": w.atm_check_btn.text() if checking else ""}

    def news(self, account):
        """The Inbox: the messages the bot sent the account's phones (otc_telegram's telegram/news), newest first."""
        items = [dict(d, id=k) for k, d in self.win.shared.get(f"telegram/news/{account}/").items()
                 if isinstance(d, dict) and d.get("text")]
        items.sort(key=lambda d: -(d.get("t") or 0))
        return {"account": account, "items": items}

    # ---- a ticker's card and checklist ----
    # ---- the Mini App checklists' own typed values: not the desktop's (their +/- never move each other's); a
    # ticker's are dropped once its trade's order is sent or changed (from the phone or the desktop): then both show
    # the trade's ----
    def mini_settings(self):
        """The hidden checklists' settings: the desktop app's, but their "checklist_prices" their own (the shared
        data's MINI_PRICES of the account; writes stay in this layer, never the desktop's settings)."""
        from collections import ChainMap
        w = self.win
        account = w.shared_account() if hasattr(w, "shared_account") else "none"
        if self.msettings is None or self.msettings_of != account:
            prices = {}
            if getattr(w, "shared_imported", False):
                prices = {t: dict(v) for t, v in w.shared.get(f"{MINI_PRICES}{account}/").items() if isinstance(v, dict)}
            self.msettings, self.msettings_of = ChainMap({"checklist_prices": prices}, w.settings), account
            for card in self.cards.values():        # (another account: the panels made again)
                card["panel"].deleteLater()
            self.cards.clear()
        return self.msettings

    def save_mini_settings(self, settings=None):
        """A hidden checklist saved its settings: only its typed prices, to the shared data (MINI_PRICES)."""
        w = self.win
        if self.msettings is None or not getattr(w, "shared_imported", False):
            return
        prices = {t: v for t, v in (self.msettings.get("checklist_prices") or {}).items() if isinstance(v, dict) and v}
        w.shared.sync(f"{MINI_PRICES}{self.msettings_of}/", prices)

    def on_trades_changed(self):
        """A trade's order placed or changed (its ids, prices, amount, state): the Mini App's typed values of its
        ticker dropped - the phone shows the trade's, as the desktop does (the sync after a command)."""
        prices = (self.msettings or {}).get("checklist_prices") if self.msettings is not None else None
        sigs = {}
        for e in self.win.checklist.atm.entries:
            t = e.get("ticker")
            if t:
                sigs[t] = (e.get("state"), e.get("order_id"), e.get("sell_id"), e.get("entry"), e.get("sell_price"),
                           e.get("shares"), e.get("sell_shares"))
        dropped = [t for t, s in sigs.items() if t in self.trade_sigs and self.trade_sigs[t] != s
                   and prices is not None and prices.pop(t, None) is not None]
        self.trade_sigs = sigs
        if dropped:
            self.save_mini_settings()
            for t in dropped:
                card = self.cards.get(t)
                if card is not None:
                    card["panel"].refresh()

    def panel_for(self, ticker):
        """The hidden checklist of the ticker (the desktop's panel, sharing its ATM trades and fees), fed now."""
        import time
        w = self.win
        card = self.cards.get(ticker)
        if card is None:
            if len(self.cards) >= MAX_CARDS:
                self.cards.pop(next(iter(self.cards)))["panel"].deleteLater()
            panel = checklist.ChecklistPanel(w.checklist.path, self.mini_settings(), self.save_mini_settings,
                                             share=w.checklist)
            panel.hide()
            card = self.cards[ticker] = {"panel": panel, "candles": 0.0}
        panel = card["panel"]
        if time.time() - card["candles"] > CANDLES_S:
            card["candles"] = time.time()
            rows = w.candle_rows(ticker)
            days, rng = w.checklist_inputs(rows)
            panel.set_chart(ticker, rows, days, rng, w.avg_period.value())
            panel.read_fee(ticker)
        q, bids, asks, _note = self.market(ticker)
        if q or self.held():
            panel.set_quote(ticker, q)
        if bids or asks or ticker in self.books or self.held():
            panel.set_book(ticker, bids, asks)
        panel.reloaders, panel.reloaders_of = self.reloaders(ticker), ticker
        return panel

    def reloaders(self, ticker):
        """The ticker's yellow market makers caught refilling (otc_recorder.find_reloads, as the Level II box):
        looked for in a thread, again after RELOADS_S."""
        import time
        when, found, buyers = self.reloads.get(ticker, (0.0, {}, {}))
        if time.time() - when > RELOADS_S:
            self.reloads[ticker] = (time.time(), found, buyers)

            def look():
                from otc_level2 import MARKET_LOG, MM_YELLOW, find_buyers
                from otc_recorder import RELOAD_DAYS, find_reloads
                out = {}
                try:
                    for ev in find_reloads(MARKET_LOG, ticker, MM_YELLOW, RELOAD_DAYS):
                        out.setdefault(ev["mm"], []).append(ev)
                    good = find_buyers(MARKET_LOG, ticker, RELOAD_DAYS)
                except Exception:
                    return
                self.reloads[ticker] = (time.time(), out, good)
            threading.Thread(target=look, daemon=True).start()
        return found

    def buyers(self, ticker):
        """{"BID" / "ASK": {CSTI / GTSM: its events}}: caught keeping its 10,000 while traded with (the Level II's
        magenta sign, "Probably Unsolicited Stock"); looked for with the reloaders."""
        return self.reloads.get(ticker, (0.0, {}, {}))[2]

    def card(self, account, ticker):
        from otc_chart import GOLD, HELD, HELD_LEVELS, LEVEL_COLORS
        from otc_daily_gui import RISK_COLORS, ticker_risk
        from otc_level2 import (BUYER, MINE, MM_TIPS, NET_COLORS, UNSOLICITED_SIZE, Level2Panel, mm_risk, net_tip,
                                unsolicited_tip)
        w = self.win
        panel = self.panel_for(ticker)
        q, bids, asks, note = self.market(ticker)
        held = self.held()
        reloaders = panel.reloaders
        buyers = self.buyers(ticker)

        # my open orders' rows (green, after the market makers at their price) and the colors: the desktop's
        # Level II (gray while it holds the last close); the orders are the chosen account's, as there
        orders = panel.atm.chart_orders(ticker) if account == panel.atm.chosen_account() else []
        shades = HELD_LEVELS if held else LEVEL_COLORS

        # the checklist's safety net: a pillow on the first Bid row of the market's at or below it (green / red by
        # the profit-to-loss ratio), as the desktop's Level II
        net_ticker, net, net_state = getattr(panel, "net_sent", None) or ("", None, "")

        def book(rows, side):
            out = []
            rows = Level2Panel._with_mine(rows, orders, side)
            net_at = (next((r for r, row in enumerate(rows) if not row[4] and row[1] <= net + 1e-12), None)
                      if side == "BID" and net_ticker == ticker and net is not None else None)
            for r, (mm, price, size, level, mine) in enumerate(rows):
                size_trend = 0 if held or mine else self.sizes.get((ticker, side, mm), (0, 0))[1]
                row = {"mm": mm, "price": fmt_price(price), "size": f"{size:,}",
                       "bg": MINE if mine else shades[min(level, len(shades) - 1)],
                       "fg": HELD if held and not mine else GOLD, "trend": size_trend}
                if mine:
                    row["mine"] = True
                    row["tip"] = "My open order (from Schwab; not part of the market's book)"
                else:
                    risk = mm_risk(mm, reloaders) if side == "ASK" else 0
                    seen = buyers.get(side, {})
                    if risk:
                        row["sign"] = {"level": risk, "color": RISK_COLORS[risk][0],
                                       "ring": RISK_COLORS[1][0] if risk in (3, 4) else "", "tip": MM_TIPS[risk]}
                    elif mm in seen and size == UNSOLICITED_SIZE:    # (CSTI / GTSM keeping its 10,000 now: "Probably Unsolicited Stock", magenta)
                        row["sign"] = {"level": BUYER, "color": RISK_COLORS[BUYER][0], "ring": "",
                                       "tip": unsolicited_tip(seen[mm], side)}
                    if r == net_at:
                        row["net"] = {"color": NET_COLORS.get(net_state, "#8a8a8a"), "tip": net_tip(net_state)}
                out.append(row)
            return out
        e = panel.order()
        risk = ticker_risk(ticker)
        return {
            "account": account, "ticker": ticker,
            "risk": {"level": risk[0], "color": RISK_COLORS[risk[0]][0], "tip": _plain(risk[1])} if risk else None,
            "bar": w.fee_bar_for(ticker),
            "quote": {k: q.get(f) for k, f in (("last", "LAST_PRICE"), ("close", "CLOSE_PRICE"), ("bid", "BID_PRICE"),
                                               ("ask", "ASK_PRICE"), ("bid_size", "BID_SIZE"), ("ask_size", "ASK_SIZE"),
                                               ("volume", "TOTAL_VOLUME"))},
            "moved": {} if held else {"bid": self.moved.get((ticker, "BID_PRICE"), 0),
                                      "ask": self.moved.get((ticker, "ASK_PRICE"), 0),
                                      "last": self.moved.get((ticker, "LAST_PRICE"), 0),
                                      "bid_size": self.moved.get((ticker, "BID_SIZE"), 0),
                                      "ask_size": self.moved.get((ticker, "ASK_SIZE"), 0)},
            "held": held,           # (the Level II's quote bar in gray then, as the desktop's)
            "steps": trade_steps(panel.atm.live_view(e)) if e else None,
            "book": {"bids": book(bids, "BID"), "asks": book(Level2Panel.diluters_first(asks, reloaders), "ASK"),
                     "note": note},
            "checklist": checklist_view(panel),
            "result": self.result(panel.atm, e),
            "alerts": [a for a in self.alerts(account)["alerts"] if a.get("ticker") == ticker],
            "history": self.history(account, ticker),
            "notes": self.notes(account, ticker),
            "news": dict(self.ticker_news(ticker), down=self.news_down()),
            "fav": self.fav_info(account, ticker)}

    def news_down(self):
        """The news reader down (the main server's): its line, else ""."""
        import otc_news
        return otc_news.status_text((self.win.shared.items.get(otc_news.STATUS_KEY) or [0, None])[1])

    def ticker_news(self, ticker):
        """The Ticker tab's News: the desktop's News panel's list (its right side left out), a year of it, newest
        first: rows {"t" (yyyy-mm-dd HH:MM), "k" (kind), "x" (text), "w" (a warning), "a" (days ago), "f" (its kinds),
        "alt" (a filter's index -> [kind, text]: the line shown with it, when not the same)}, and "sum" (days -> the
        months in a line). Read again every NEWS_S."""
        import time as _time
        from datetime import datetime
        from otc_news_panel import FILTERS, RANGES, line_of
        now = _time.time()
        got = self.news_read.get(ticker)
        if got and now - got[0] < NEWS_S:
            return got[1]
        w = self.win
        rows = []
        for d in (w.news_of(ticker, 365) or [])[:NEWS_ROWS]:
            kind, text = line_of(d)
            try:
                age = (datetime.now() - datetime.fromisoformat(str(d.get("time"))[:19])).days
            except ValueError:
                age = 0
            row = {"t": str(d.get("time", "")).replace("T", " ")[:16], "k": kind, "x": text,
                   "w": d.get("level") == "warn", "a": age, "f": sorted({f.get("kind") for f in d.get("flags") or []
                                                                       if f.get("kind")})}
            alt = {}
            for i, (_name, value) in enumerate(FILTERS):
                if isinstance(value, set) and line_of(d, value) != (kind, text):
                    alt[str(i)] = list(line_of(d, value))
            if alt:
                row["alt"] = alt
            rows.append(row)
        out = {"rows": rows, "sum": {str(days): w.news_history(ticker, days) for _n, days in RANGES},
               "filters": [[name, sorted(v) if isinstance(v, set) else v] for name, v in FILTERS],
               "ranges": [list(r) for r in RANGES]}
        self.news_read[ticker] = (now, out)
        for t in [t for t, (at, _o) in self.news_read.items() if now - at > 600]:
            del self.news_read[t]       # (tickers no phone shows now)
        return out

    def fav_info(self, account, ticker):
        """The ticker's favorites group (the star beside its name; none: a hollow one), and the groups to choose."""
        from otc_daily_gui import FAV_GROUPS
        fav = self.favs_of(account).get(ticker)
        g = fav.get("group") if isinstance(fav, dict) else None
        return {"group": g if g in FAV_GROUPS else None, "name": FAV_GROUPS.get(g, ("", ""))[0],
                "color": FAV_GROUPS.get(g, ("", ""))[1],
                "groups": [[n, name, color] for n, (name, color) in FAV_GROUPS.items()]}

    @staticmethod
    def result(atm, e):
        """The trade's outcome once it's done (sold): {"t" ("Profit: +$12.34" / "Loss: -$5.00"), "c" (green / red),
        "tip" (Schwab's breakdown)}, else None."""
        from otc_trade import pl_lines, usd_signed
        if not e or e.get("state") != "sold":
            return None
        full = atm.trade_pl(e)
        pl = full["net"] if full else atm.profit(e)
        if pl is None:
            return None
        return {"t": f"{'Profit' if pl >= 0 else 'Loss'}: {usd_signed(pl)}", "c": "#1db31d" if pl >= 0 else "#e0404f",
                "tip": "\n".join(pl_lines(full)) if full else "After both fees (estimated)"}

    def notes(self, account, ticker):
        """The favorite's notes ({"fav": False} when it isn't one: notes are kept for favorites)."""
        fav = self.favs_of(account).get(ticker)
        return {"fav": True, "text": fav.get("notes") or ""} if isinstance(fav, dict) else {"fav": False, "text": ""}

    HISTORY_COLUMNS = ("Steps", "State", "Sent", "End", "Shares", "Entry", "Exit plan", "Exit actual", "Safety Net",
                       "Plan profit", "Plan loss", "Ratio", "Fees", "P/L w/o fees", "P/L")
    HISTORY_OWN = ("Plan profit", "Plan loss", "Ratio", "Fees", "P/L w/o fees")     # worked out here (not the table's)

    def history_extra(self, e):
        """A trade's fields the ATM Trades table hasn't: its plan (profit % to the exit planned, loss % to its safety
        net, their ratio: as the checklist's, the fees left out), the fees so far (yellow) and the P/L without them
        (sold: of the sale; owned: if the rest sold at the bid now)."""
        from otc_trade import remaining, sell_fee, trade_fee, usd_signed
        green, red, yellow = "#1db31d", "#e0404f", "#e3b23c"
        out = {}
        entry, exit_ = e.get("entry"), e.get("exit-original") or e.get("exit")
        net = e.get("safety-net")
        profit = (exit_ - entry) / entry * 100 if entry and exit_ else None
        loss = (entry - net) / entry * 100 if entry and net is not None else None
        ratio = profit / loss if profit is not None and loss else None
        good = ratio is not None and ratio >= checklist.TARGETS["ratio"] - 1e-9
        if profit is not None:
            out["Plan profit"] = {"t": f"{profit:+.1f}%", "c": green if profit >= checklist.TARGETS["profit"] - 1e-9
                                  else red, "b": 1, "tip": "(exit planned - entry) / entry, the fees left out"}
        if loss is not None:
            out["Plan loss"] = {"t": f"{loss:.1f}%", "c": green if good else red, "b": 1,
                                "tip": "(entry - safety net) / entry, the fees left out"}
        if ratio is not None:
            out["Ratio"] = {"t": f"1:{ratio:.2f}", "c": green if good else red, "b": 1,
                            "tip": f"profit % / loss %; at least 1:{checklist.TARGETS['ratio']:g}"}
        atm = self.win.checklist.atm
        pl = atm.trade_pl(e) if e.get("state") == "sold" else None
        fee = trade_fee(e)
        filled, got = e.get("filled") or 0, e.get("proceeds") or 0.0
        if pl:
            fees, gross = pl.get("fees") or 0.0, pl["sell_value"] - pl["buy_value"]
        else:
            fees = (fee if filled else 0.0) + (sell_fee(fee, got) if e.get("sold") else 0.0)
            gross = None
            if e.get("state") == "sold" and entry:
                gross = got - filled * entry
            elif filled and entry and e.get("state") != "canceled":
                bid = ((atm.market.get(e.get("ticker"), {}) or {}).get("bid") or [None])[0]
                if bid is not None:
                    gross = got + remaining(e) * bid - filled * entry
        if filled:
            out["Fees"] = {"t": f"${fees:,.2f}", "c": yellow, "b": 1, "tip": "Schwab's commissions so far"}
        if gross is not None:
            out["P/L w/o fees"] = {"t": usd_signed(gross), "c": green if gross >= 0 else red, "b": 1,
                                   "tip": "The P/L before the commissions" + ("" if e.get("state") == "sold" else
                                                                              ": if the rest sold at the bid now")}
        return out

    def history(self, account, ticker):
        """The ticker's ATM trades of the account, every period (the Monitor tab's ATM Trades rows, a hidden copy
        of it): {"columns", "rows": [{"id", "cells"}]}, as the desktop orders them (the open one first)."""
        from otc_atm_trades import COLUMNS, AtmTable
        atm = self.win.checklist.atm
        key = ("history", account)
        table = self.tables.get(key)
        if table is None:
            table = self.tables[key] = AtmTable(atm)
            table.hide()
            table.account = account
            table.period_days = 0
        table.ticker_filter = ticker
        table.expanded = set()
        table.rebuild()
        rows, latest = [], None
        for row, eid in zip(table_rows(table, COLUMNS), table.ids):
            e = atm.find(eid) if eid else None
            if e and e.get("ticker") == ticker:         # (the filter holds the text: SMEV, not SMEVF too)
                cells = {c: row["cells"].get(c) or {} for c in self.HISTORY_COLUMNS}
                cells.update(self.history_extra(e))
                for c, cell in cells.items():       # (not yet: "-", so every trade's fields stay in place)
                    if c != "Steps" and not cell.get("t"):
                        cells[c] = {"t": "-", "c": "#6c6c6c"}
                rows.append({"id": eid, "cells": cells})
                if latest is None or str(e.get("time") or "") > latest[0]:
                    latest = (str(e.get("time") or ""), cells)
        # the newest trade's steps and state: the circles beside the ticker's name
        top = None if latest is None else {"steps": (latest[1].get("Steps") or {}).get("steps"),
                                           "off": (latest[1].get("Steps") or {}).get("off"),
                                           "state": (latest[1].get("State") or {}).get("t", "")}
        return {"columns": list(self.HISTORY_COLUMNS), "rows": rows, "latest": top}


    # ---- a ticker's chart: the desktop's chart widget, drawn for the phone ----
    def chart(self, account, ticker, rng):
        import base64
        import time
        from PyQt6.QtCore import QBuffer, QIODevice
        from PyQt6.QtGui import QPixmap
        from otc_chart import CandleChart, MAX_RIGHT_EMPTY_BARS
        from otc_daily_gui import RANGES, ticker_risk
        w = self.win
        key = (ticker, rng)
        c = self.charts.get(key)
        if c is None:
            chart = CandleChart()
            chart.wrap_info = True
            chart.info_on_cursor = True         # (the ticker, its risk and steps: the page's line over the picture)              # (the phone's narrow chart: the info line in two rows)
            chart.hide()
            chart.setMinimumSize(0, 0)          # (the desktop's is 500 wide at least)
            chart.resize(CHART_W, CHART_H)
            c = self.charts[key] = {"chart": chart, "read": 0.0, "rows": None}
        chart = c["chart"]
        w.dress_chart(chart)
        hide = self.chart_hide.get(account, "")     # (the phone's buttons: on top of the desktop's choices)
        chart.show_quote_tags, chart.show_book_tags = "q" not in hide, "l" not in hide
        chart.show_last_tags = chart.show_last_tags and "p" not in hide
        chart.show_bounce_labels = "b" not in hide
        chart.show_order_labels = "o" not in hide
        atm = w.checklist.atm       # (the bought price: the phone's account's)
        chart.bought_line = lambda t, a=account: atm.chart_bought(t, a)
        chart.sold_line = lambda t, a=account: atm.chart_sold(t, a)
        risk = ticker_risk(ticker)
        chart.set_risk(w.risk_icons[risk[0]], risk[1]) if risk else chart.set_risk()
        if time.time() - c["read"] > (MINUTES_S if rng == "1D" else CANDLES_S):
            c["read"] = time.time()
            c["rows"] = w.candle_rows(ticker)
            if rng == "1D":
                self.read_minutes(ticker)
            else:
                chart.set_data(ticker, c["rows"], dict(RANGES).get(rng, 12), rng,
                               message="" if c["rows"] else f"No data for {ticker} in the database.")
            chart.set_bounce(w.bounce_for(c["rows"]))
        if rng == "1D" and ticker in self.minutes and self.minutes[ticker] is not c.get("minutes"):
            c["minutes"] = self.minutes[ticker]
            chart.set_intraday(ticker, c["minutes"], keep_view=True,
                               message="" if c["minutes"] else f"No 1-minute candles for {ticker} in the last days.")
            chart.set_bounce(w.bounce_for(c["rows"] or []))
        elif rng == "1D" and not chart.intraday:
            chart.set_intraday(ticker, [], message=f"Reading {ticker}'s 1-minute candles from Schwab...")
        q, bids, asks, _note = self.market(ticker)
        chart.set_held(self.held())
        if q or self.held():
            chart.set_live(q)
        if bids or asks or ticker in self.books or self.held():
            chart.set_book(ticker, bids, asks)
        pix = QPixmap(CHART_W * CHART_DPR, CHART_H * CHART_DPR)
        pix.setDevicePixelRatio(CHART_DPR)
        chart.render(pix)
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        pix.save(buf, "PNG")
        price, _vol = chart._layout()
        return {"ticker": ticker, "range": rng, "w": CHART_W, "h": CHART_H,
                # the candles shown (for the phone's pinch and pan): first slot, how many, of n; the candles' area
                "view": {"first": chart.first, "count": chart.count, "n": len(chart.dates), "left": price.left(),
                         "width": price.width(), "min": 12, "right": MAX_RIGHT_EMPTY_BARS},
                "cursor": [round(chart.mouse.x(), 1), round(chart.mouse.y(), 1)] if chart.mouse is not None else None,
                "png": base64.b64encode(bytes(buf.data())).decode("ascii")}

    def screenshot(self, account, ticker, rng):
        """The desktop's camera for the phone: the ticker's chart (the range the phone shows; the desktop chart's
        size) and Level II, the entry and exit lines and the plan from its checklist - made, saved and sent to the
        account's phones as the desktop's button does. What to tell the phone."""
        import otc_daily_gui as G
        from otc_chart import CandleChart
        from otc_level2 import Level2Panel
        w = self.win
        ticker = str(ticker or "").strip().upper()
        rows = w.candle_rows(ticker) if ticker else []
        if not rows:
            return f"No data for {ticker or 'the ticker'} in the database."
        chart = getattr(self, "shot_chart", None)
        if chart is None:
            chart = self.shot_chart = CandleChart(w)        # (the window's: closed with it)
            chart.hide()
        chart.resize(w.chart.size())
        w.dress_chart(chart)
        risk = G.ticker_risk(ticker)
        chart.set_risk(w.risk_icons[risk[0]], risk[1]) if risk else chart.set_risk()
        if rng == "1D" and self.minutes.get(ticker):
            chart.set_intraday(ticker, self.minutes[ticker])
        else:
            rng = rng if rng in dict(G.RANGES) and rng != "1D" else "2M"
            chart.set_data(ticker, rows, dict(G.RANGES).get(rng, 12), rng)
        q, bids, asks, _note = self.market(ticker)
        chart.set_held(self.held())
        if q or self.held():            # (today's candle: from the live quote, as the desktop chart and the Chart tab)
            chart.set_live(q)
        if bids or asks or ticker in self.books or self.held():
            chart.set_book(ticker, bids, asks)
        l2 = getattr(self, "shot_l2", None)
        if l2 is None:
            l2 = self.shot_l2 = Level2Panel(w.settings, G.APP_DIR / "schwab_token.json", w.server,
                                            mm_icons=w.level2.mm_icons, parent=w)
            l2.hide()
            l2.hold_timer.stop()            # (no stream, no checks: only what it's given)
            l2.reload_timer.stop()
            l2.my_orders = w.level2.my_orders
        con = G.db()
        try:
            det = con.execute("SELECT name FROM ticker_details WHERE ticker = ?", (ticker,)).fetchone()
        finally:
            con.close()
        l2.still(ticker, det[0] if det else "", q, bids, asks, self.held(), self.reloaders(ticker))
        shot = w.make_screenshot(chart, l2, self.panel_for(ticker), ticker)
        if isinstance(shot, str):
            return shot
        img, path, caption = shot
        w.notify(f"Screenshot (from the Mini App) saved: {path}", 8000)
        w.send_screenshot(img, caption, path, tail=account)
        return f"{ticker}'s screenshot is on its way to the Telegram chat."

    def histogram(self, ticker):
        """The ticker's volume histogram (the desktop's, otc_histogram): {"days": [{"d" (yyyy-mm-dd), "label"
        ("Mon 12/8/26"), "base" (its finest step), "v": [[price, Schwab's shares, the recorded shares]]}], oldest
        first}; {"reading": True} until its 1-minute candles come. Read again every MINUTES_S."""
        import time
        from otc_chart import fmt_date
        from otc_histogram import DAY_NAMES, STEP, volume_at_prices
        now = time.time()
        if now - self.hist_asked.get(ticker, 0) > MINUTES_S:
            self.hist_asked[ticker] = now
            self.read_minutes(ticker)
        rows = self.minutes.get(ticker)
        if rows is None:
            return {"reading": True}
        got = self.hists.get(ticker)
        if got and got[0] is rows:
            return got[1]
        days = []
        for d in sorted({r[7] for r in rows if r[5]}):
            prices = [p for r in rows if r[7] == d and r[5] for p in (r[2], r[3])]
            span = (max(prices) - min(prices)) / STEP
            base = STEP * max(1, -(-int(round(span)) // HIST_LEVELS))     # (ceil: at most HIST_LEVELS steps)
            bars = volume_at_prices(rows, d, base)
            days.append({"d": d.isoformat(), "label": f"{DAY_NAMES[d.weekday()]} {fmt_date(d)}", "base": round(base, 6),
                         "v": [[p, round(v[0], 1), round(v[1], 1)] for p, v in sorted(bars.items()) if v[0] + v[1] > 0]})
        out = {"days": days}
        self.hists[ticker] = (rows, out)
        for t in [t for t in self.hists if t != ticker and now - self.hist_asked.get(t, 0) > 600]:
            del self.hists[t]       # (tickers no phone shows now)
        return out

    def read_minutes(self, ticker):
        """The ticker's 1-minute candles from Schwab (the desktop's reader, an instance of its own)."""
        if self.minute_loader is None:
            from otc_daily_gui import APP_DIR
            from otc_intraday import MinuteLoader
            self.minute_loader = MinuteLoader(self.win.settings, APP_DIR / "schwab_token.json")
            self.minute_loader.done.connect(self.minutes_read)
        self.minute_loader.request(ticker)

    def minutes_read(self, ticker, rows, error):
        if rows or ticker not in self.minutes:
            self.minutes[ticker] = list(rows)


def checklist_view(panel):
    """The desktop's checklist panel as it shows now: its title, the trade's lines, the score, every row of every
    section (mark, text, the live value - typed or not -, the fixed plan value), the lines between the groups, and
    the trade's buttons shown."""
    from PyQt6.QtWidgets import QLineEdit
    from otc_miniapp_orders import row_edits, row_tools
    rows_of ={id(item): (mark, text, value) for item, mark, text, value in panel.widgets}
    order = panel.order() if panel.ticker else None
    sections = []
    for name, items in getattr(panel, "sections", []):
        rows = []
        for item in items:
            found = rows_of.get(id(item))
            if not found:
                continue
            mark, text, value = found
            m = MARK.search(mark.text() or "")
            row = {"key": item.key, "kind": item.kind, "text": text.text(), "mark": m.group(2) if m else "",
                   "mark_color": m.group(1) if m else "", "tip": _tip_text(mark.toolTip() or text.toolTip()),
                   "split_before": item.key in checklist.SPLIT_BEFORE, "split_after": item.key in checklist.SPLIT_AFTER}
            box_w = getattr(panel, "boxes", {}).get(item.key)
            if box_w is not None and box_w.isHidden():
                value = None        # (hidden on the desktop: the position $ and the entry once sent - the fixed cell only)
            if isinstance(value, QLineEdit):
                typed = bool(value.text())
                c = COLOR.search(value.styleSheet() or "")
                row.update(value=value.text() or value.placeholderText(), typed=typed,
                           value_color=c.group(1) if c else ("#f0a020" if typed else "#ffffff"),
                           editable=not value.isReadOnly() and value.isEnabled())
            elif value is not None:
                c = COLOR.search(value.styleSheet() or "")
                row.update(value=value.text(), value_color=c.group(1) if c else "#d8d8d8")
                if value.toolTip():         # (the value's own tooltip: the dead days' graph)
                    row["value_tip"] = _plain_lines(value.toolTip())
            locked = panel.locked.get(item.key)
            if locked is not None and not locked.isHidden() and locked.text():
                row["plan"] = locked.text()
            edit = panel.order_edits.get(item.key)
            if edit is not None and not edit.isHidden():
                row["plan"] = edit.text() or edit.placeholderText()
            if order and item.key in ("shares", "fee") and "plan" not in row and "value" in row and not row.get("editable"):
                row["plan"] = row.pop("value")      # (with a trade: under the fixed column, as the desktop's)
                row.pop("value_color", None)
            # what the phone can work, as the desktop shows it: the row's boxes (typed in) and buttons (+ / -, pin, reset)
            box = getattr(panel, "row_boxes", {}).get(item.key)
            row["boxes"] = [{"i": i, "text": e.text(), "placeholder": e.placeholderText(),
                             "editable": e.isEnabled() and not e.isReadOnly(), "tip": e.toolTip()}
                            for i, e in enumerate(row_edits(panel, box))]
            row["tools"] = [{"i": i, "name": b.objectName(), "text": b.text(), "tip": b.toolTip(), "enabled": b.isEnabled(),
                             "pinned": bool(b.property("pinned"))} for i, b in enumerate(row_tools(panel, box))]
            cb = getattr(panel, "change_bubble", None)
            if cb and cb["key"] == item.key:
                row["bubble"] = cb      # (the new buy price's / exit's change: what it makes, the desktop's bubble)
            rows.append(row)
        sections.append({"title": name, "rows": rows})
    buttons = [{"id": attr, "name": b.objectName(), "text": b.text(), "enabled": b.isEnabled(), "tip": b.toolTip(),
                **style_colors(checklist.PANEL_STYLE, b.objectName())}         # (the desktop's colors)
               for attr in ("buy_btn", "update_btn", "sell_btn", "update_sell_btn", "bid_btn", "done_btn")
               for b in [getattr(panel, attr)] if not b.isHidden()]
    sv = panel.steps_view       # the ATM trade's 4 steps beside the title (none without a trade)
    return {"title": panel.title.text(), "summary": panel.summary.text(),
            "steps": sv.steps if not sv.isHidden() else None,
            "order_lines": [ln for ln in (getattr(panel, "order_text", "") or "").split("\n") if ln] if not panel.order_label.isHidden() else [],
            "fills": {"summary": panel.fills_summary, "days": panel.fills_days} if panel.fills_summary else None,
            "sections": sections, "buttons": buttons}


def _tip_text(tip):
    """A label's tooltip for the phone: as it is, or a rich one (the amount of stocks' table) as plain lines - a
    table's row a line, its cells apart."""
    import html as h
    import re
    if "<" not in (tip or ""):
        return tip
    t = re.sub(r"</t[dh]>\s*<t[dh][^>]*>", "   ", tip)
    t = re.sub(r"<br\s*/?>|</tr>|</div>", "\n", t)
    return h.unescape(re.sub(r"<[^>]+>", "", t)).strip()


def _plain_lines(html):
    """A rich tooltip as plain text, its <br> as new lines."""
    import html as h
    import re
    return h.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", str(html or "")))).strip()


def _plain(html):
    """A tooltip's HTML as plain text."""
    import re
    return re.sub(r"<[^>]+>", "", str(html or "")).strip()
