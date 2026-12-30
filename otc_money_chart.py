"""
otc_money_chart.py - The L2 Money tab under the chart: the L2 Total Money of the chart's ticker - the dollars offered
on its Level II, the Bid's (green) and the Ask's (red): every offer's price x size, added (otc_ask_lines.money_events:
an ask far above the others left out) - through every day the record keeps (otc_recorder.KEEP_DAYS), each change
of the book (not tied to the candles: a minute with no trade still has its book).

The days side by side, each its regular session only (9:30-16:00 US Eastern, otc_recorder.session, from
30 seconds after the open - OPEN_SKIP_MS: the pre-open token quotes left out -; weekends, holidays, nights and the extended hours left out), a dashed line between
them. As the main chart: the wheel zooms the time around the mouse and a drag pans it; dragging a ruler (the dollars
on the right, the times under it) zooms that axis, with Ctrl it pans it; a double click on a ruler fits that axis
again, in the chart both. The legend (top left) has the time under the mouse and the Bid's / Ask's dollars then.
"""

import math
import threading
import time
from bisect import bisect_right
from datetime import date
from pathlib import Path

from PyQt6.QtCore import QObject, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QApplication, QWidget

from otc_ask_lines import money_events
from otc_intraday import israel_time
from otc_recorder import session

BG = QColor("#000000")
BORDER = QColor("#3a3a3a")
GRID = QColor("#161616")
AXIS_TEXT = QColor("#b8b8b8")
DAY_LINE = QColor("#454545")     # the dashed line between two days (dark: not to stand out)
CROSS = QColor("#5a5a5a")
BID, ASK = QColor("#1fc41f"), QColor("#ff4b4b")     # (the buy / sell colors)
RIGHT_W, BOTTOM_H, TOP_H = 72, 20, 4
DAY_GAP = 0.004         # the room between two days: this part of all the days' time
DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
RULER_ZOOM_PX = 150     # dragging a ruler this far zooms its axis e (2.7) times (the main chart's)
WHEEL_ZOOM = 0.85       # a wheel step in: the time shown x this (out: / this)
MIN_SPAN_MS = 60_000    # zoomed in at most to a minute
# each day starts this long after the open: before it the market makers' token pre-open quotes (10,000 shares, a few
# dollars) still show; by then 95% of the books have their real sizes (the record's 398 ticker-days, 2026-12-30)
OPEN_SKIP_MS = 30_000


def fmt_money(v: float) -> str:
    """Dollars, short: $950, $7.5K, $12.5K, $1.25M."""
    v = max(0.0, v)
    if v >= 1e6:
        return f"${v / 1e6:.2f}M"
    if v >= 1e3:
        return f"${v / 1e3:.1f}K"
    return f"${v:,.0f}"


def nice_step(span: float, target: int) -> float:
    """A round grid step (1, 2, 2.5 or 5 x a power of 10) giving about target lines over span."""
    if span <= 0:
        return 1.0
    raw = span / max(target, 1)
    mag = 10 ** math.floor(math.log10(raw))
    return next(m * mag for m in (1, 2, 2.5, 5, 10) if raw <= m * mag)


def lay_out(days, now=None):
    """The days side by side on one time axis: days [(day, [(millis, ...)])] (oldest first) -> (segments
    [(day, t0 ms, t1 ms, u0)], points [(u, ...)] oldest first, the axis' length): each day its regular session, from
    OPEN_SKIP_MS after the open (the book before it carried to it) to its close (or now), DAY_GAP between them."""
    now = time.time() * 1000 if now is None else now
    kept = []           # [(day, open, end, [(ms, ...)])]: the sessions, each from its open
    for day, ev in days:
        times = session(date.fromisoformat(day))
        if times is None or times[0] >= now:
            continue            # (a weekend, a holiday; today before the open)
        t0, t1 = times[0] + OPEN_SKIP_MS, min(times[1], now)
        if t0 >= t1:
            continue
        before = [e for e in ev if e[0] < t0]
        inside = [e for e in ev if t0 <= e[0] < t1]
        pts = ([(t0, *before[-1][1:])] if before else []) + inside
        if pts:
            kept.append((day, pts[0][0], t1, pts))
    total = sum(t1 - t0 for _, t0, t1, _ in kept) or 1
    gap = total * DAY_GAP
    segments, points, u = [], [], 0.0
    for day, t0, t1, pts in kept:
        segments.append((day, t0, t1, u))
        points += [(u + (e[0] - t0), *e[1:]) for e in pts]
        u += (t1 - t0) + gap
    return segments, points, max(u - gap, 1.0)


class MoneyLoader(QObject):
    """done(ticker, days) in the GUI thread: [(day "YYYY-MM-DD", [(millis, bid $, ask $)])] of every day the record
    has the ticker's Level II, oldest first (the days before the newest read once). read: a day's events
    (folder, ticker, day) -> [(millis, ...)] (money_events; the L2 Depth tab's otc_depth_chart.depth_events);
    prepare: what done gets made of the days, in the thread too (None: the days)."""
    done = pyqtSignal(str, object)

    def __init__(self, folder, parent=None, read=money_events, prepare=None):
        super().__init__(parent)
        self.folder = Path(folder)
        self.read, self.prepare = read, prepare
        self.cache = {}         # (ticker, day) -> events
        self.lock = threading.Lock()

    def request(self, ticker):
        threading.Thread(target=self._run, args=(ticker,), daemon=True).start()

    def _run(self, ticker):
        out = []
        try:
            days = []
            for d in sorted(p.name for p in self.folder.iterdir() if p.is_dir()) if self.folder.exists() else []:
                try:
                    date.fromisoformat(d)
                except ValueError:
                    continue
                if (self.folder / d / f"{ticker}.jsonl").exists() or (self.folder / d / f"{ticker}.jsonl.gz").exists():
                    days.append(d)
            for n, day in enumerate(days):
                with self.lock:
                    events = self.cache.get((ticker, day))
                if events is None:
                    events = self.read(self.folder, ticker, day)
                    if n < len(days) - 1:       # (the newest one still grows)
                        with self.lock:
                            self.cache[(ticker, day)] = events
                if events:
                    out.append((day, events))
        except Exception:
            pass
        if self.prepare is not None:
            try:
                out = self.prepare(out)
            except Exception:
                out = None
        self.done.emit(ticker, out)


class MoneyChart(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.ticker, self.days = "", []
        self.segments = []      # [(day, t0 ms, t1 ms, u0)]: each day's place on the x axis (u: its own time units)
        self.points = []        # [(u, bid, ask)] oldest first: each change of the book
        self.total_u = 1.0
        self.view = None        # (u0, u1) zoomed, None: all
        self.y_zoom = None      # (low, high) of the dollars zoomed / panned by their ruler, None: fit the lines shown
        self._yscale = (0.0, 1.0)   # the dollars' (low, high) as last drawn
        self.mouse = None
        self.drag = None        # (x pressed, the view then): the chart dragged (the time panned)
        self.ruler = None       # (axis "money" / "time", the point pressed, its axis then, Ctrl held)
        self.message = "Open a chart: its ticker's Level II record shows here."
        self.setMouseTracking(True)
        self.setMinimumHeight(120)

    # ---- data ----
    def set_data(self, ticker, days):
        """days: MoneyLoader's [(day, [(millis, bid, ask)])]. The same ticker keeps its zoom."""
        same = ticker == self.ticker
        self.ticker, self.days = ticker, days
        self.segments, self.points, self.total_u = lay_out(days)
        self.us = [pt[0] for pt in self.points]
        if not same:
            self.view = self.y_zoom = None
        elif self.view is not None and self.view[1] > self.total_u:
            self.view = None
        self.message = "" if self.points else f"No Level II recorded for {ticker} in the trading hours of the days kept."
        self.update()

    def clear(self, message=""):
        self.ticker, self.days, self.segments, self.points, self.us = "", [], [], [], []
        self.message = message
        self.update()

    # ---- geometry ----
    def _plot(self):
        return QRectF(1, TOP_H, self.width() - RIGHT_W - 2, self.height() - TOP_H - BOTTOM_H - 1)

    def _ruler_at(self, pos):
        """"money" (the dollars on the right), "time" (under the chart) or None."""
        plot = self._plot()
        if pos.x() > plot.right() and plot.top() <= pos.y() <= plot.bottom():
            return "money"
        if pos.y() > plot.bottom() and plot.left() <= pos.x() <= plot.right():
            return "time"
        return None

    def _set_view(self, a, span):
        """The time shown: span from a, kept within the days (all of them: not zoomed)."""
        span = min(max(span, MIN_SPAN_MS), self.total_u)
        a = min(max(a, 0.0), self.total_u - span)
        self.view = None if span >= self.total_u else (a, a + span)

    def _range(self):
        return self.view or (0.0, self.total_u)

    def _x(self, u, plot):
        u0, u1 = self._range()
        return plot.left() + (u - u0) / ((u1 - u0) or 1) * plot.width()

    def _u(self, x, plot):
        u0, u1 = self._range()
        return u0 + (x - plot.left()) / (plot.width() or 1) * (u1 - u0)

    def _millis(self, u):
        """The time (ms) at u, and its day; None between the days."""
        for day, t0, t1, s0 in self.segments:
            if s0 <= u <= s0 + (t1 - t0):
                return t0 + (u - s0), day
        return None

    def _at(self, u):
        """The (bid, ask) as of u (the last change before it), None before the first."""
        k = bisect_right(self.us, u) - 1
        return self.points[k][1:] if k >= 0 else None

    # ---- painting ----
    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), BG)
        f = QFont(self.font())
        f.setPointSizeF(8.5)
        p.setFont(f)
        fm = QFontMetrics(f)
        plot = self._plot()
        p.setPen(QPen(BORDER, 1))
        p.drawRect(plot)
        if not self.points:
            p.setPen(AXIS_TEXT)
            p.drawText(plot, Qt.AlignmentFlag.AlignCenter, self.message)
            p.end()
            return
        u0, u1 = self._range()
        # the visible points (and the one before: its value holds into the view)
        i0 = max(0, bisect_right(self.us, u0) - 1)
        i1 = min(len(self.points), bisect_right(self.us, u1) + 1)
        shown = self.points[i0:i1]
        if self.y_zoom:
            lo, hi = self.y_zoom
        else:
            vals = [v for _, b, a in shown for v in (b, a)]
            lo, hi = min(vals), max(vals)
            pad = (hi - lo) * 0.06 or max(hi * 0.05, 1.0)
            lo, hi = max(0.0, lo - pad), hi + pad
        self._yscale = (lo, hi)

        def py(v):
            return plot.bottom() - 2 - (v - lo) / (hi - lo) * (plot.height() - 4)

        # the dollars' grid and axis
        step = nice_step(hi - lo, 6)
        v = (int(lo / step) + 1) * step
        while v < hi:
            y = py(v)
            if plot.top() + 6 < y < plot.bottom() - 6:
                p.setPen(QPen(GRID, 1))
                p.drawLine(QPointF(plot.left() + 1, y), QPointF(plot.right() - 1, y))
                p.setPen(AXIS_TEXT)
                p.drawText(QRectF(plot.right() + 6, y - 8, RIGHT_W - 8, 16),
                           Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, fmt_money(v))
            v += step
        labels = self._draw_days(p, plot)
        # the lines: steps (a book holds until it changes)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for side, color in ((2, ASK), (1, BID)):
            path = QPainterPath()
            prev_seg = None
            for k, pt in enumerate(shown):
                x, y = self._x(pt[0], plot), py(pt[side])
                seg = self._segment_of(pt[0])
                if k == 0 or seg != prev_seg:
                    path.moveTo(x, y)
                else:
                    path.lineTo(x, path.currentPosition().y())
                    path.lineTo(x, y)
                prev_seg = seg
                nxt = shown[k + 1][0] if k + 1 < len(shown) else None
                if nxt is None or self._segment_of(nxt) != seg:    # its day's end: to the day's last time
                    day, t0, t1, s0 = self.segments[seg]
                    path.lineTo(self._x(s0 + (t1 - t0), plot), y)
            pen = QPen(color, 1.5)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.drawPath(path)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setClipping(False)
        self._draw_time_axis(p, plot, labels, f, fm)
        # the last values on the right axis
        last = self.points[-1]
        for value, color in ((last[2], ASK), (last[1], BID)):
            if plot.top() <= py(value) <= plot.bottom():       # (zoomed: one off the scale isn't tagged)
                self._tag(p, plot.right() + 1, py(value), fmt_money(value), color.darker(200), color, fm)
        # the crosshair, and the legend: the time under the mouse (else the last book) and its dollars
        at_u = None
        if self.mouse is not None and plot.contains(self.mouse) and self.drag is None:
            mx = self.mouse.x()
            p.setPen(QPen(CROSS, 1))
            p.drawLine(QPointF(mx, plot.top() + 1), QPointF(mx, plot.bottom() - 1))
            p.drawLine(QPointF(plot.left() + 1, self.mouse.y()), QPointF(plot.right() - 1, self.mouse.y()))
            value = lo + (plot.bottom() - 2 - self.mouse.y()) / (plot.height() - 4) * (hi - lo)
            self._tag(p, plot.right() + 1, self.mouse.y(), fmt_money(value), QColor("#d6d6d6"), None, fm,
                      fg=QColor("#111111"))
            at_u = self._u(mx, plot)
        self._legend(p, plot, fm, at_u)
        p.end()

    def _draw_days(self, p, plot):
        """The days: a dashed line between them (clipped to the chart, left so); their names and, zoomed in, their
        hours: the time axis' labels [(x, text, bold)]."""
        p.setClipRect(plot.adjusted(1, 1, -1, -1))
        pen = QPen(DAY_LINE, 1, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        labels = []
        for n, (day, t0, t1, s0) in enumerate(self.segments):
            xa, xb = self._x(s0, plot), self._x(s0 + (t1 - t0), plot)
            if xb < plot.left() or xa > plot.right():
                continue
            if n:
                p.setPen(pen)
                p.drawLine(QPointF(xa - 1, plot.top()), QPointF(xa - 1, plot.bottom()))
            d = date.fromisoformat(day)
            labels.append((max(xa, plot.left()) + 3, f"{DAY_NAMES[d.weekday()]} {d:%m/%d}", True))
            if xb - xa > 260:       # (room: the hours, Israel time)
                start = israel_time(t0)
                hour_ms = 3600_000
                first = t0 + ((60 - start.minute) * 60 - start.second) * 1000
                every = 1 if xb - xa > 900 else 2
                t = first
                while t < t1:
                    h = israel_time(t)
                    if h.hour % every == 0:
                        x = self._x(s0 + (t - t0), plot)
                        if plot.left() + 70 < x < plot.right() - 20:
                            labels.append((x - 14, f"{h:%H:%M}", False))
                            p.setPen(QPen(GRID, 1))
                            p.drawLine(QPointF(x, plot.top() + 1), QPointF(x, plot.bottom() - 1))
                    t += hour_ms
        return labels

    def _draw_time_axis(self, p, plot, labels, f, fm):
        p.setPen(AXIS_TEXT)
        right_of = -1e9
        for x, text, bold in sorted(labels):
            w = fm.horizontalAdvance(text) + 8
            if x < right_of:
                continue
            ff = QFont(f)
            ff.setBold(bold)
            p.setFont(ff)
            p.drawText(QRectF(x, plot.bottom() + 2, w, BOTTOM_H - 2),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
            right_of = x + w + 4
        p.setFont(f)

    def _segment_of(self, u):
        k = 0
        for n, (_, t0, t1, s0) in enumerate(self.segments):
            if u >= s0:
                k = n
        return k

    def _tag(self, p, x, y, text, bg, outline, fm, fg=QColor("#ffffff")):
        r = QRectF(x + 6, y - 8, max(fm.horizontalAdvance(text) + 10, RIGHT_W - 10), 16)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(QPen(outline, 1) if outline is not None else Qt.PenStyle.NoPen)
        p.setBrush(bg)
        path = QPainterPath(QPointF(x, y))
        path.lineTo(r.left(), r.top())
        path.lineTo(r.right(), r.top())
        path.lineTo(r.right(), r.bottom())
        path.lineTo(r.left(), r.bottom())
        path.closeSubpath()
        p.drawPath(path)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setPen(fg)
        bold = QFont(p.font())
        bold.setBold(True)
        p.save()
        p.setFont(bold)
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
        p.restore()

    def _legend(self, p, plot, fm, u):
        when, vals = None, None
        if u is not None:
            got = self._millis(u)
            if got is not None:
                when, vals = got[0], self._at(u)
        if vals is None:
            when, vals = self.segments[-1][2], self.points[-1][1:]
        t = israel_time(when)
        rows = [
                (f"{DAY_NAMES[t.weekday()]} {t:%Y/%m/%d %H:%M:%S}", None),
                (f"Bid  ${vals[0]:,.0f}", BID), (f"Ask  ${vals[1]:,.0f}", ASK)]
        row_h = fm.height() + 2
        x, y = plot.left() + 8, plot.top() + 6
        w = max(fm.horizontalAdvance(text) for text, _ in rows) + 24
        p.fillRect(QRectF(x - 4, y - 3, w + 4, len(rows) * row_h + 6), QColor(0, 0, 0, 170))
        for k, (text, color) in enumerate(rows):
            cy = y + k * row_h
            if color is not None:
                p.fillRect(QRectF(x, cy + row_h / 2 - 2, 12, 3), color)
            p.setPen(color if color is not None else AXIS_TEXT)
            p.drawText(QRectF(x + (16 if color is not None else 0), cy, w, row_h),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)

    # ---- the mouse (as the main chart's) ----
    def wheelEvent(self, e):
        """The time zoomed around the mouse."""
        if not self.points:
            return
        plot = self._plot()
        x = min(max(e.position().x(), plot.left()), plot.right())
        u0, u1 = self._range()
        at = self._u(x, plot)
        span = (u1 - u0) * (WHEEL_ZOOM if e.angleDelta().y() > 0 else 1 / WHEEL_ZOOM)
        self._set_view(at - (x - plot.left()) / (plot.width() or 1) * span, span)
        self.update()

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton or not self.points:
            return
        pos = e.position()
        axis = self._ruler_at(pos)
        ctrl = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier)
        if axis:
            self.ruler = (axis, pos, self._yscale if axis == "money" else self._range(), ctrl)
        elif self._plot().contains(pos):
            self.drag = (pos.x(), self._range())

    def mouseMoveEvent(self, e):
        pos = self.mouse = e.position()
        plot = self._plot()
        if self.ruler is not None:
            axis, start, state, pan = self.ruler
            if axis == "money":
                lo0, hi0 = state
                h = plot.height() - 4 or 1
                if pan:     # (down: higher dollars come into view)
                    shift = (pos.y() - start.y()) / h * (hi0 - lo0)
                    self.y_zoom = (lo0 + shift, hi0 + shift)
                else:       # up: zoomed in around the dollars pressed
                    grabbed = lo0 + (plot.bottom() - 2 - start.y()) / h * (hi0 - lo0)
                    span = (hi0 - lo0) / math.exp((start.y() - pos.y()) / RULER_ZOOM_PX)
                    low = grabbed - (grabbed - lo0) / (hi0 - lo0) * span
                    self.y_zoom = (low, low + span)
            else:
                u0, u1 = state
                w = plot.width() or 1
                if pan:     # (the times move with the mouse)
                    shift = (start.x() - pos.x()) / w * (u1 - u0)
                    self._set_view(u0 + shift, u1 - u0)
                else:       # right: zoomed out around the time pressed
                    grabbed = u0 + (start.x() - plot.left()) / w * (u1 - u0)
                    span = (u1 - u0) * math.exp((pos.x() - start.x()) / RULER_ZOOM_PX)
                    span = min(max(span, MIN_SPAN_MS), self.total_u)
                    self._set_view(grabbed - (start.x() - plot.left()) / w * span, span)
        elif self.drag is not None:
            x0, (u0, u1) = self.drag
            self._set_view(u0 + (x0 - pos.x()) / (plot.width() or 1) * (u1 - u0), u1 - u0)
        else:
            axis = self._ruler_at(pos)
            self.setCursor({"money": Qt.CursorShape.SizeVerCursor, "time": Qt.CursorShape.SizeHorCursor}.get(
                axis, Qt.CursorShape.CrossCursor))
        self.update()

    def mouseReleaseEvent(self, e):
        self.drag = self.ruler = None
        self.update()

    def mouseDoubleClickEvent(self, e):
        """On a ruler: that axis fits again; in the chart: both."""
        axis = self._ruler_at(e.position())
        if axis != "time":
            self.y_zoom = None
        if axis != "money":
            self.view = None
        self.update()

    def leaveEvent(self, e):
        self.mouse = None
        self.update()
