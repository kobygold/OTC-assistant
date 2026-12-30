"""
otc_depth_chart.py - The L2 Depth tab under the chart: the whole Level II of the chart's ticker through every day
the record keeps (otc_recorder.KEEP_DAYS), as a heat map: the time across, the price up (a log scale), each price's
size then - the asks red, the bids green, the more the brighter (a log scale too: OTC sizes go from 100 to tens of
millions) - in shares or in dollars (the button on the top right, remembered). Thin lines: the best bid and ask.

The days as the L2 Money tab's (otc_money_chart: side by side, each its regular session from 30 seconds after the
open; the same mouse: the wheel zooms the time, a drag pans it, a ruler dragged zooms its axis, with Ctrl pans it, a
double click fits). A pixel column shows the most each price had during its time (an offer up for a moment still
shows). The legend: the time under the mouse, the best bid / ask then, and the price under the mouse - its size and
its market makers. The MM filter (top right, by the units button): one market maker's sizes only in full color (the
scale its own), the rest of the book dimmed; the legend has its bid / ask then.

depth_events(folder, ticker, day): [(millis, bids, asks)] each change of the book: bids / asks ((price, shares,
((mm, size), ...)), ...) best first (the services' books merged; an ask far above the others / a bid far below them
left out: otc_ask_lines.FAR_ASK). prepare_depth(days): DepthData (numpy arrays to paint fast), in the loader's thread.
"""

import math
from bisect import bisect_right

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPen
from PyQt6.QtWidgets import QComboBox, QToolButton

from otc_ask_lines import FAR_ASK, l2_lines
from otc_chart import fmt_axis, fmt_shares
from otc_intraday import israel_time
from otc_money_chart import (AXIS_TEXT, BG, BORDER, CROSS, DAY_NAMES, GRID, RIGHT_W, MoneyChart, fmt_money,
                             lay_out, nice_step)

BEST_BID, BEST_ASK = QColor("#b4ffb4"), QColor("#ffb4b4")     # the best bid / ask lines (over the heat: light)
# the heat's colors, dark to bright: (where 0..1, (r, g, b))
# (the brightest still red / green: not white, which side it is shows)
ASK_RAMP = ((0.0, (55, 0, 0)), (0.45, (165, 25, 25)), (0.8, (255, 60, 60)), (1.0, (255, 150, 130)))
BID_RAMP = ((0.0, (0, 45, 0)), (0.45, (20, 135, 20)), (0.8, (31, 215, 31)), (1.0, (140, 255, 140)))
HEAT_RANGE = 1e4        # the dimmest color: this many times less than the brightest (sizes below it: dimmest)
LABEL_PX = 36           # the price axis: a label about every this many pixels
MAX_MAKERS = 6          # the legend: this many market makers of the price under the mouse at most
MM_DIM = 0.25           # a market maker chosen (the MM filter): the others' heat this bright
ALL_MMS = "All MMs"


def _merge(books, side):
    """{price: {mm: size}} of one side over the services' books (a market maker in two: its larger)."""
    out = {}
    for book in books.values():
        for price, makers in book[side].items():
            row = out.setdefault(price, {})
            for mm, size in makers.items():
                row[mm] = max(row.get(mm, 0.0), size)
    return out


def _levels(levels):
    """{price: {mm: size}} of a book side as recorded ([[price, [[mm, size], ...]], ...])."""
    out = {}
    for level in levels or []:
        try:
            price = float(level[0])
        except (TypeError, ValueError, IndexError):
            continue
        if price <= 0:
            continue
        row = out.setdefault(price, {})
        for m in level[1] or []:
            try:
                mm, size = (m[0] or "?"), float(m[1] or 0)
            except (TypeError, ValueError, IndexError):
                continue
            if size > 0:
                row[mm] = row.get(mm, 0.0) + size
        if not row:
            del out[price]
    return out


def depth_events(folder, ticker, day, lines=None):
    """The ticker's whole book through a market day: [(millis, bids, asks)] oldest first, only when it changed;
    bids / asks: ((price, shares, ((mm, size), ...) largest first), ...), best first."""
    lines = l2_lines(folder, ticker, day) if lines is None else lines
    books = {}          # service -> {"b": {price: {mm: size}}, "a": ...}
    out, last = [], None
    for x in lines:
        d = x.get("d") or {}
        if not d.get("b") and not d.get("a"):
            continue            # (an empty book - Schwab's after the close -: not none offered, none told)
        books[d.get("s", "")] = {"b": _levels(d.get("b")), "a": _levels(d.get("a"))}
        bids, asks = _merge(books, "b"), _merge(books, "a")
        if asks:
            low = min(asks)
            asks = {p: m for p, m in asks.items() if p <= low * FAR_ASK}
        if bids:
            high = max(bids)
            bids = {p: m for p, m in bids.items() if p * FAR_ASK >= high}

        def side(levels, best_first):
            return tuple((p, sum(m.values()), tuple(sorted(m.items(), key=lambda kv: -kv[1])))
                         for p, m in sorted(levels.items(), reverse=best_first))
        now = (side(bids, True), side(asks, False))
        if now != last:
            out.append((int(x.get("t", 0)), *now))
            last = now
    return out


class DepthData:
    """The days laid out (otc_money_chart.lay_out) and flattened for numpy: each event (a book) from its time (u)
    to the next's (or its day's end), its levels in flat arrays (the event's ones from lv_start, lv_count of them)."""

    def __init__(self, days):
        self.segments, self.books, self.total_u = lay_out(days)       # books: [(u, bids, asks)]
        n = len(self.books)
        self.ev_u = np.array([b[0] for b in self.books], dtype=float)
        ends = np.empty(n)
        seg_starts = [s0 for _, _, _, s0 in self.segments]
        for k in range(n):
            seg = self.segments[bisect_right(seg_starts, self.ev_u[k]) - 1]
            day_end = seg[3] + (seg[2] - seg[1])
            nxt = self.ev_u[k + 1] if k + 1 < n else day_end
            ends[k] = min(nxt, day_end)
        self.ev_end = ends
        prices = sorted({lv[0] for b in self.books for side in (1, 2) for lv in b[side]})
        self.prices = np.array(prices, dtype=float)
        self.log_prices = np.log10(self.prices) if prices else np.array([])
        index = {p: i for i, p in enumerate(prices)}
        # each price's band (it covers price +- half): half the gap to its neighbours, at most half the usual tick
        gaps = np.diff(self.prices)
        if len(gaps):
            rounded = np.round(gaps / self.prices[1:], 6)       # (the usual relative step: the tick near the prices)
            tick_rel = float(np.median(rounded[rounded > 0])) if (rounded > 0).any() else 0.01
            left = np.concatenate(([np.inf], gaps))
            right = np.concatenate((gaps, [np.inf]))
            self.half = np.minimum(np.minimum(left, right), self.prices * tick_rel) / 2
        else:
            self.half = self.prices * 0.005
        self.half_of = dict(zip(prices, self.half.tolist()))
        starts, counts, sides, pidx, shares = [], [], [], [], []
        by_mm = {}          # mm -> ([flat level index], [its size there])
        self.best_bid = np.full(n, np.nan)
        self.best_ask = np.full(n, np.nan)
        for k, (_, bids, asks) in enumerate(self.books):
            starts.append(len(sides))
            counts.append(len(bids) + len(asks))
            for s, levels in ((0, bids), (1, asks)):
                for price, size, makers in levels:
                    for mm, part in makers:
                        got = by_mm.setdefault(mm, ([], []))
                        got[0].append(len(sides))
                        got[1].append(part)
                    sides.append(s)
                    pidx.append(index[price])
                    shares.append(size)
            if bids:
                self.best_bid[k] = bids[0][0]
            if asks:
                self.best_ask[k] = asks[0][0]
        self.lv_start = np.array(starts, dtype=np.int64)
        self.lv_count = np.array(counts, dtype=np.int64)
        self.lv_side = np.array(sides, dtype=np.int64)
        self.lv_pidx = np.array(pidx, dtype=np.int64)
        self.lv_shares = np.array(shares, dtype=float)
        self.lv_dollars = self.lv_shares * (self.prices[self.lv_pidx] if len(pidx) else 0.0)
        self.by_mm = {mm: (np.array(i, dtype=np.int64), np.array(v, dtype=float)) for mm, (i, v) in by_mm.items()}
        # the market makers, the most often in the book first (the MM filter's list)
        self.makers = sorted(self.by_mm, key=lambda mm: (-len(self.by_mm[mm][0]), mm))

    def mm_values(self, mm, dollars):
        """A market maker's size at each flat level (0: not there), in shares or dollars (kept: the drawing's)."""
        cache = self.__dict__.setdefault("_mm_cache", {})
        if (mm, dollars) in cache:
            return cache[(mm, dollars)]
        out = cache[(mm, dollars)] = np.zeros(len(self.lv_shares))
        idx, sizes = self.by_mm.get(mm, (np.array([], dtype=np.int64), np.array([])))
        out[idx] = sizes * (self.prices[self.lv_pidx[idx]] if dollars else 1.0)
        return out


def prepare_depth(days):
    return DepthData(days)


def _ramp(t, stops):
    """t (0..1 array) -> r, g, b arrays along the color stops."""
    xs = [s[0] for s in stops]
    return [np.interp(t, xs, [s[1][c] for s in stops]) for c in range(3)]


class DepthChart(MoneyChart):
    units_changed = pyqtSignal(str)         # "shares" / "dollars": the button pressed (to remember it)

    def __init__(self, units="shares", parent=None):
        super().__init__(parent)
        self.data = None
        self.units = units if units in ("shares", "dollars") else "shares"
        self._cache = None          # (key, image, (bid ys, ask ys))
        self.units_btn = QToolButton(self)
        self.units_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.units_btn.setToolTip("The heat: each price's size in shares or in dollars (price x shares) - click to switch")
        self.units_btn.setStyleSheet("QToolButton { background: #1d2329; color: #d8d8d8; border: 1px solid #3a3a3a; "
                                     "border-radius: 3px; padding: 1px 6px; font-size: 8pt; } "
                                     "QToolButton:hover { background: #2a3440; }")
        self.units_btn.clicked.connect(self.toggle_units)
        self.mm = None              # the market maker chosen (the MM filter), None: all
        self.mm_box = QComboBox(self)
        self.mm_box.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mm_box.setToolTip("MM filter: one market maker's sizes in full color, the rest of the book dimmed "
                               "(the most often in the book first)")
        self.mm_box.setStyleSheet("QComboBox { background: #1d2329; color: #d8d8d8; border: 1px solid #3a3a3a; "
                                  "border-radius: 3px; padding: 1px 6px; font-size: 8pt; } "
                                  "QComboBox:hover { background: #2a3440; }")
        self.mm_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.mm_box.setMaxVisibleItems(25)
        self.mm_box.addItem(ALL_MMS)
        self.mm_box.currentTextChanged.connect(self.choose_mm)
        self._show_units()

    def choose_mm(self, text):
        self.mm = None if text in ("", ALL_MMS) else text
        self._cache = None
        self.update()

    def _fill_makers(self):
        """The MM filter's list: this data's market makers (the one chosen kept when still there)."""
        makers = self.data.makers if self.data is not None else []
        keep = self.mm if self.mm in makers else None
        self.mm_box.blockSignals(True)
        self.mm_box.clear()
        self.mm_box.addItems([ALL_MMS] + makers)
        self.mm_box.setCurrentText(keep or ALL_MMS)
        self.mm_box.blockSignals(False)
        self.mm = keep
        self.mm_box.adjustSize()
        self._place_button()

    def toggle_units(self):
        self.units = "dollars" if self.units == "shares" else "shares"
        self._show_units()
        self.units_changed.emit(self.units)
        self.update()

    def _show_units(self):
        self.units_btn.setText("Shares" if self.units == "shares" else "Dollars")
        self.units_btn.adjustSize()
        self._place_button()

    def _place_button(self):
        plot = self._plot()
        self.units_btn.move(int(plot.right() - self.units_btn.width() - 6), int(plot.top() + 5))
        self.mm_box.move(int(self.units_btn.x() - self.mm_box.width() - 4),
                         int(plot.top() + 5 + (self.units_btn.height() - self.mm_box.height()) / 2))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_button()

    # ---- data ----
    def set_data(self, ticker, data):
        """data: DepthData (prepare_depth), None: not read. The same ticker keeps its zoom."""
        same = ticker == self.ticker
        self.ticker, self.data, self._cache = ticker, data, None
        if data is None or not data.books:
            self.segments, self.points, self.us, self.total_u = [], [], [], 1.0
        else:
            self.segments, self.points, self.total_u = data.segments, data.books, data.total_u
            self.us = data.ev_u.tolist()
        if not same:
            self.view = self.y_zoom = None
        elif self.view is not None and self.view[1] > self.total_u:
            self.view = None
        self._fill_makers()
        self.message = "" if self.points else f"No Level II recorded for {ticker} in the trading hours of the days kept."
        self.update()

    def clear(self, message=""):
        self.data, self._cache = None, None
        self._fill_makers()
        super().clear(message)

    # ---- the heat map ----
    def _fit(self, u0, u1):
        """The prices' (log low, log high) fitting the best bid / ask shown, some room around them (the depth)."""
        d = self.data
        on = (d.ev_end > u0) & (d.ev_u < u1)
        best = np.concatenate((d.best_bid[on], d.best_ask[on]))
        best = best[~np.isnan(best)]
        if not len(best):
            best = d.prices
        lo, hi = math.log10(best.min()), math.log10(best.max())
        pad = max((hi - lo) * 0.3, math.log10(1.25))
        return lo - pad, hi + pad

    def _render(self, w, h, u0, u1, lo, hi):
        """The heat map (a w x h image) and the best bid / ask lines' y of each pixel column (NaN: none)."""
        d = self.data
        du = (u1 - u0) / w
        on = np.nonzero((d.ev_end > u0) & (d.ev_u < u1))[0]
        img = np.zeros((h, w), dtype=np.uint32)
        lines = (np.full(w, np.nan), np.full(w, np.nan))
        if not len(on) or hi <= lo:
            img[:] = 0xFF000000
            return img, lines
        # each event's columns: from its start's to its end's (a short one: its start's)
        c0 = np.clip(np.floor((d.ev_u[on] - u0) / du), 0, w - 1).astype(np.int64)
        c1 = np.clip(np.ceil((d.ev_end[on] - u0) / du) - 1, 0, w - 1).astype(np.int64)
        c1 = np.maximum(c1, c0)
        span = c1 - c0 + 1
        pair_ev = np.repeat(on, span)
        pair_col = np.repeat(c0, span) + (np.arange(span.sum()) - np.repeat(np.cumsum(span) - span, span))
        # each pair's levels
        cnt = d.lv_count[pair_ev]
        lv = np.repeat(d.lv_start[pair_ev], cnt) + (np.arange(cnt.sum()) - np.repeat(np.cumsum(cnt) - cnt, cnt))
        col = np.repeat(pair_col, cnt)
        # the prices shown (a row or so beyond, for the bands)
        p_lo = np.searchsorted(d.log_prices, lo - (hi - lo) / h * 2, "left")
        p_hi = np.searchsorted(d.log_prices, hi + (hi - lo) / h * 2, "right")
        pidx = d.lv_pidx[lv]
        keep = (pidx >= p_lo) & (pidx < p_hi)
        lv, col, pidx = lv[keep], col[keep], pidx[keep] - p_lo
        npr = max(p_hi - p_lo, 0)
        dollars = self.units == "dollars"
        values = (d.lv_dollars if dollars else d.lv_shares)[lv]
        rest = None
        if self.mm:         # (the MM filter: its sizes in full, the rest of the book dimmed)
            mine = d.mm_values(self.mm, dollars)[lv]
            values, rest = mine, values - mine
        edges = hi - np.arange(h + 1) * (hi - lo) / h          # (top first: falling)

        def rows_of(vals):
            """(2, h, w): each side's size at each pixel."""
            grid = np.zeros((2, npr + 1, w), dtype=np.float32)        # (a zero row at the end: reduceat's)
            np.maximum.at(grid, (d.lv_side[lv], pidx, col), vals)
            # the image's rows: the prices in each (the most of them), else a price whose band has the row's middle
            logp = d.log_prices[p_lo:p_hi]
            i_lo = np.searchsorted(logp, edges[1:], "left")
            i_hi = np.searchsorted(logp, edges[:-1], "right")
            rows = np.zeros((2, h, w), dtype=np.float32)
            full = np.nonzero(i_hi > i_lo)[0]
            if len(full):
                order = full[np.argsort(i_lo[full])]
                idx = np.empty(len(order) * 2, dtype=np.int64)
                idx[0::2], idx[1::2] = i_lo[order], i_hi[order]
                rows[:, order, :] = np.maximum.reduceat(grid, idx, axis=1)[:, 0::2, :]
            empty = np.nonzero(i_hi <= i_lo)[0]
            if len(empty) and npr:
                mid = 10 ** ((edges[empty] + edges[empty + 1]) / 2)
                prices = d.prices[p_lo:p_hi]
                half = d.half[p_lo:p_hi]
                j = np.clip(np.searchsorted(prices, mid), 0, npr - 1)
                jm = np.clip(j - 1, 0, npr - 1)
                near = np.where(np.abs(prices[jm] - mid) < np.abs(prices[j] - mid), jm, j)
                inside = np.abs(prices[near] - mid) <= half[near]
                rows[:, empty[inside], :] = grid[:, near[inside], :]
            # a price thinner than a pixel row: shown 3 rows high (the rows next to it, when empty) - visible
            for s in (0, 1):
                v = rows[s]
                up, down = np.zeros_like(v), np.zeros_like(v)
                up[:-1], down[1:] = v[1:], v[:-1]
                rows[s] = np.where(v > 0, v, np.maximum(up, down))
            return rows

        rows = rows_of(values)
        dim = rows_of(rest) if rest is not None else None
        # the colors: a log scale from the brightest (nearly: a few walls don't dim the rest) down HEAT_RANGE times
        # (the market maker chosen: its own sizes' scale)
        nonzero = rows[rows > 0]
        if not len(nonzero) and dim is not None:
            nonzero = dim[dim > 0]
        top = float(np.percentile(nonzero, 99.5)) if len(nonzero) else 1.0
        floor = top / HEAT_RANGE
        rgb = np.zeros((h, w, 3))
        for s, stops in ((1, ASK_RAMP), (0, BID_RAMP)):
            for layer, bright in ((rows, 1.0), (dim, MM_DIM)):
                if layer is None:
                    continue
                v = layer[s]
                got = v > 0
                if layer is dim:
                    got &= ~(rows[s] > 0)
                t = np.clip((np.log10(np.maximum(v, floor)) - math.log10(floor)) / math.log10(HEAT_RANGE), 0, 1)
                r, g, b = _ramp(t, stops)
                for c, arr in enumerate((r, g, b)):
                    rgb[:, :, c] += np.where(got, arr * bright, 0)
        rgb = np.clip(rgb, 0, 255).astype(np.uint32)
        img = 0xFF000000 | (rgb[:, :, 0] << 16) | (rgb[:, :, 1] << 8) | rgb[:, :, 2]
        # the best bid / ask at each column's end (the book then), its y; none between the days
        ends = u0 + (np.arange(w) + 1) * du
        k = np.searchsorted(d.ev_u, ends, "right") - 1
        valid = (k >= 0) & (ends - du < d.ev_end[np.maximum(k, 0)])
        kk = np.maximum(k, 0)
        for n, best in enumerate((d.best_bid, d.best_ask)):
            price = np.where(valid, best[kk], np.nan)
            with np.errstate(invalid="ignore", divide="ignore"):
                lines[n][:] = (hi - np.log10(price)) / (hi - lo) * h
        return img, lines

    def _image(self, plot, u0, u1, lo, hi):
        w, h = max(int(plot.width()) - 2, 1), max(int(plot.height()) - 2, 1)
        key = (w, h, u0, u1, lo, hi, self.units, self.mm, id(self.data))
        if self._cache is None or self._cache[0] != key:
            arr, lines = self._render(w, h, u0, u1, lo, hi)
            arr = np.ascontiguousarray(arr)
            image = QImage(arr.data, w, h, w * 4, QImage.Format.Format_RGB32).copy()
            self._cache = (key, image, lines)
        return self._cache[1], self._cache[2]

    # ---- painting ----
    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), BG)
        f = QFont(self.font())
        f.setPointSizeF(8.5)
        p.setFont(f)
        fm = QFontMetrics(f)
        plot = self._plot()
        if not self.points or self.data is None:
            p.setPen(QPen(BORDER, 1))
            p.drawRect(plot)
            p.setPen(AXIS_TEXT)
            p.drawText(plot, Qt.AlignmentFlag.AlignCenter, self.message)
            p.end()
            return
        u0, u1 = self._range()
        lo, hi = self.y_zoom or self._fit(u0, u1)
        self._yscale = (lo, hi)
        image, (bid_y, ask_y) = self._image(plot, u0, u1, lo, hi)
        inner = QRectF(plot.left() + 1, plot.top() + 1, image.width(), image.height())
        p.drawImage(inner.topLeft(), image)

        def py(logp):
            return inner.top() + (hi - logp) / (hi - lo) * inner.height()

        # the prices' axis: a round price about every LABEL_PX pixels
        last = None
        y = plot.top() + 10
        while y < plot.bottom() - 8:
            here = 10 ** (hi - (y - inner.top()) / inner.height() * (hi - lo))
            below = 10 ** (hi - (y + LABEL_PX - inner.top()) / inner.height() * (hi - lo))
            step = nice_step(here - below, 1)
            v = round(here / step) * step
            if v > 0 and (last is None or v < last):
                ly = py(math.log10(v))
                if plot.top() + 6 < ly < plot.bottom() - 6:
                    p.setPen(AXIS_TEXT)
                    p.drawText(QRectF(plot.right() + 6, ly - 8, RIGHT_W - 8, 16),
                               Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, fmt_axis(v))
                    p.setPen(QPen(GRID, 1))
                    p.drawLine(QPointF(plot.right() - 4, ly), QPointF(plot.right(), ly))
                last = v
            y += LABEL_PX
        labels = self._draw_days(p, plot)         # (clips to the chart)
        # the best bid / ask lines
        for ys, color in ((bid_y, BEST_BID), (ask_y, BEST_ASK)):
            pen = QPen(color, 1)
            pen.setCosmetic(True)
            p.setPen(pen)
            prev = None
            for c, yv in enumerate(ys):
                if np.isnan(yv):
                    prev = None
                    continue
                pt = QPointF(inner.left() + c + 0.5, inner.top() + yv)
                if prev is not None:
                    if prev.y() != pt.y():
                        p.drawLine(prev, QPointF(pt.x(), prev.y()))
                        p.drawLine(QPointF(pt.x(), prev.y()), pt)
                    else:
                        p.drawLine(prev, pt)
                prev = pt
        p.setClipping(False)
        p.setPen(QPen(BORDER, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(plot)
        self._draw_time_axis(p, plot, labels, f, fm)
        # the crosshair, its price on the axis; the legend
        at = None
        if self.mouse is not None and plot.contains(self.mouse) and self.drag is None:
            mx, my = self.mouse.x(), self.mouse.y()
            p.setPen(QPen(CROSS, 1))
            p.drawLine(QPointF(mx, plot.top() + 1), QPointF(mx, plot.bottom() - 1))
            p.drawLine(QPointF(plot.left() + 1, my), QPointF(plot.right() - 1, my))
            logp = hi - (my - inner.top()) / inner.height() * (hi - lo)
            self._tag(p, plot.right() + 1, my, fmt_axis(10 ** logp), QColor("#d6d6d6"), None, fm,
                      fg=QColor("#111111"))
            row = (hi - (my - 0.5 - inner.top()) / inner.height() * (hi - lo),
                   hi - (my + 0.5 - inner.top()) / inner.height() * (hi - lo))
            at = (self._u(mx, plot), logp, row)
        self._legend(p, plot, fm, at)
        p.end()

    def _level_at(self, k, logp, row):
        """(side "Bid" / "Ask", the level) of event k at the price under the mouse (the largest in its pixel row,
        else the one whose band has it), None."""
        price = 10 ** logp
        r_hi, r_lo = 10 ** row[0], 10 ** row[1]
        _, bids, asks = self.data.books[k]
        best = None
        for name, levels in (("Bid", bids), ("Ask", asks)):
            for lv in levels:
                if r_lo <= lv[0] <= r_hi or abs(lv[0] - price) <= self.data.half_of.get(lv[0], 0):
                    if best is None or lv[1] > best[1][1]:
                        best = (name, lv)
        return best

    def _legend(self, p, plot, fm, at):
        d = self.data
        k, when, level = None, None, None
        if at is not None:
            got = self._millis(at[0])
            if got is not None:
                k = bisect_right(self.us, at[0]) - 1
                if k >= 0 and at[0] <= d.ev_end[k]:
                    when = got[0]
                    level = self._level_at(k, at[1], at[2])
                else:
                    k = None
        if k is None:
            k, when = len(d.books) - 1, self.segments[-1][2]
        t = israel_time(when)
        bb, ba = d.best_bid[k], d.best_ask[k]
        rows = [(f"{DAY_NAMES[t.weekday()]} {t:%Y/%m/%d %H:%M:%S}", None),
                (f"Bid  {fmt_axis(bb) if not np.isnan(bb) else '-'}", BEST_BID),
                (f"Ask  {fmt_axis(ba) if not np.isnan(ba) else '-'}", BEST_ASK)]
        if self.mm:         # (the MM filter: its own bid / ask then)
            _, bids, asks = d.books[k]
            quotes = []
            for name, levels in (("Bid", bids), ("Ask", asks)):
                got = next(((lv[0], sz) for lv in levels for mm, sz in lv[2] if mm == self.mm), None)
                quotes.append(f"{name} {fmt_axis(got[0])} {fmt_shares(got[1])}" if got else f"{name} -")
            rows.append((f"{self.mm}:  " + "  \u00b7  ".join(quotes), QColor("#ffffff")))
        if level is not None:
            name, (price, shares, makers) = level
            color = QColor("#ff4b4b") if name == "Ask" else QColor("#1fc41f")
            rows.append((f"{name} {fmt_axis(price)}:  {fmt_shares(shares)} shares  ({fmt_money(price * shares)})",
                         color))
            for mm, size in makers[:MAX_MAKERS]:
                mark = "  \u25ba " if mm == self.mm else "    "
                rows.append((f"{mark}{mm}  {fmt_shares(size)}", None))
            if len(makers) > MAX_MAKERS:
                rows.append((f"    +{len(makers) - MAX_MAKERS} more", None))
        row_h = fm.height() + 2
        x, y = plot.left() + 8, plot.top() + 6
        w = max(fm.horizontalAdvance(text) for text, _ in rows) + 24
        p.fillRect(QRectF(x - 4, y - 3, w + 4, len(rows) * row_h + 6), QColor(0, 0, 0, 190))
        for n, (text, color) in enumerate(rows):
            cy = y + n * row_h
            if color is not None:
                p.fillRect(QRectF(x, cy + row_h / 2 - 2, 12, 3), color)
            p.setPen(color if color is not None else AXIS_TEXT)
            p.drawText(QRectF(x + (16 if color is not None else 0), cy, w, row_h),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
