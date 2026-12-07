"""The Histogram tab under the chart: a day's volume at each price of the chart's ticker - a bar for each price
step (0.0001 at first; - / + change it by 0.0001), the bar's height the shares traded at it that day. ◀ / ▶ go to
the day before / after (the last days of 1-minute candles read).

The volume comes from the 1-minute candles of the 1D chart: Schwab's, with the minutes its history left out added
from our stream's record (otc_intraday.fill_from_record) - those drawn in amber over Schwab's (cyan). A minute's
volume goes to its price; a minute that traded at several prices (low < high) spreads it evenly over the steps
from its low to its high (which of them traded how much the candle doesn't tell) - but a recorded minute's trades
each go to their own price (the stream has them)."""

import math

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QToolTip, QVBoxLayout, QWidget

from otc_chart import (AXIS_TEXT, BG, CROSS, GRID, LABEL_BG, LABEL_TEXT, RECORDED, SNAP_PX, fmt_date, fmt_shares,
                       fmt_volume, nice_step)

STEP = 0.0001               # the price step to start with, and what - / + change it by
SCHWAB = QColor("#2ad4e6")  # Schwab's 1-minute history's volume
LAST = QColor("#ffffff")    # the last price's mark
DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def bucket(price, step):
    """The step's price a price falls in (its low end)."""
    return round(math.floor(price / step + 1e-6) * step, 6)


def volume_at_prices(rows, day, step):
    """{price step: [Schwab's volume, the recorded volume]} of a day's minutes. rows: the 1D chart's (Israel time,
    open, high, low, close, volume, None, market date, recorded, the recorded trades [[price, shares]])."""
    out = {}
    for r in rows:
        if r[7] != day or not r[5]:
            continue
        rec = 1 if len(r) > 8 and r[8] else 0
        if len(r) > 9 and r[9]:
            for px, shares in r[9]:
                out.setdefault(bucket(px, step), [0.0, 0.0])[rec] += shares
            continue
        lo, hi = bucket(r[3], step), bucket(r[2], step)
        n = int(round((hi - lo) / step)) + 1
        for k in range(max(n, 1)):
            p = round(lo + k * step, 6)
            out.setdefault(p, [0.0, 0.0])[rec] += r[5] / max(n, 1)
    return out


class HistogramChart(QWidget):
    """The bars: x the price (the step's low end), y the shares; Schwab's cyan, ours (the stream's) amber on top."""

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.bars, self.step, self.last = {}, STEP, None
        self.message = ""
        self.mouse = None       # the crosshair's point (the main chart's: on the bar under it, its top when near)

    def set_bars(self, bars, step, last=None, message=""):
        self.bars, self.step, self.last, self.message = bars, step, last, message
        self.update()

    def _layout(self):
        f = QFontMetrics(self.font())
        right = f.horizontalAdvance("999.9M") + 12        # the volume axis on the right, as the main chart's
        return QRectF(8, 8, max(self.width() - right - 8, 10), max(self.height() - 8 - f.height() - 10, 10))

    def _prices(self):
        """Every step from the lowest price traded to the highest (the steps with no volume too: the gaps show)."""
        if not self.bars:
            return []
        lo, hi = min(self.bars), max(self.bars)
        n = int(round((hi - lo) / self.step)) + 1
        return [round(lo + k * self.step, 6) for k in range(min(n, 5000))]

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), BG)
        prices = self._prices()
        if not prices:
            p.setPen(AXIS_TEXT)
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.message or "No trades that day.")
            return
        area = self._layout()
        top = max(sum(v) for v in self.bars.values()) or 1.0
        fm = QFontMetrics(self.font())
        # the volume grid and axis
        step = nice_step(top, 4)
        p.setPen(AXIS_TEXT)
        v = 0.0
        while v <= top * 1.0001:
            y = area.bottom() - v / top * area.height()
            p.setPen(QPen(GRID, 1))
            p.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
            p.setPen(AXIS_TEXT)
            p.drawText(QRectF(area.right() + 6, y - fm.height() / 2, self.width() - area.right() - 6, fm.height()),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, fmt_shares(v))
            v += step
        # the bars
        n = len(prices)
        slot = area.width() / n
        bw = max(slot * 0.8, 1.0)
        decimals = max(4, -int(math.floor(math.log10(self.step) + 1e-9)))
        for i, price in enumerate(prices):
            schwab, rec = self.bars.get(price, (0.0, 0.0))
            x = area.left() + i * slot + (slot - bw) / 2
            h1 = schwab / top * area.height()
            h2 = rec / top * area.height()
            if h1:
                p.fillRect(QRectF(x, area.bottom() - h1, bw, h1), SCHWAB)
            if h2:
                p.fillRect(QRectF(x, area.bottom() - h1 - h2, bw, h2), RECORDED)
        # the last price: a white triangle under its step
        if self.last is not None:
            b = bucket(self.last, self.step)
            if prices[0] <= b <= prices[-1]:
                x = area.left() + (round((b - prices[0]) / self.step) + 0.5) * slot
                p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(LAST)
                y = area.bottom() + 1
                p.drawPolygon([QPointF(x, y), QPointF(x - 4, y + 6), QPointF(x + 4, y + 6)])
                p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        # the price labels: as many as fit
        p.setPen(AXIS_TEXT)
        label_w = fm.horizontalAdvance(f"{prices[-1]:.{decimals}f}") + 12
        every = max(1, math.ceil(label_w / slot))
        for i in range(0, n, every):
            x = area.left() + (i + 0.5) * slot
            p.drawText(QRectF(x - label_w / 2, area.bottom() + 6, label_w, fm.height()),
                       Qt.AlignmentFlag.AlignCenter, f"{prices[i]:.{decimals}f}")
        self._draw_crosshair(p, area, prices, top, slot)        # (over the labels)

    def _draw_crosshair(self, p, area, prices, top, slot):
        """As the main chart's: the vertical line on the bar's middle under the mouse, the horizontal one at the
        mouse - on the bar's top when it's SNAP_PX close (not with Ctrl held) -, their values tagged on the axes."""
        if self.mouse is None or not area.contains(self.mouse):
            return
        i = min(max(int((self.mouse.x() - area.left()) / slot), 0), len(prices) - 1)
        cx = area.left() + (i + 0.5) * slot
        y = self.mouse.y()
        total = sum(self.bars.get(prices[i], (0.0, 0.0)))
        bar_y = area.bottom() - total / top * area.height()
        free = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier)
        if total and not free and abs(y - bar_y) <= SNAP_PX:
            y = bar_y
        value = total if y == bar_y and total else max((area.bottom() - y) / area.height() * top, 0.0)
        p.setPen(QPen(CROSS, 1))
        p.drawLine(QPointF(cx, area.top()), QPointF(cx, area.bottom()))
        p.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
        fm = QFontMetrics(p.font())
        decimals = max(4, -int(math.floor(math.log10(self.step) + 1e-9)))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(LABEL_BG)
        for text, r in ((fmt_volume(value), None), (f"{prices[i]:.{decimals}f}", "x")):
            w = fm.horizontalAdvance(text) + 10
            rect = (QRectF(cx - w / 2, area.bottom() + 4, w, fm.height() + 3) if r else
                    QRectF(area.right() + 2, y - (fm.height() + 3) / 2, w, fm.height() + 3))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(rect, 3, 3)
            p.setPen(LABEL_TEXT)
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def mouseMoveEvent(self, e):
        self.mouse = e.position()
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.update()
        prices = self._prices()
        area = self._layout()
        if not prices or not area.contains(e.position()):
            QToolTip.hideText()
            return
        i = int((e.position().x() - area.left()) / (area.width() / len(prices)))
        if not 0 <= i < len(prices):
            return
        price = prices[i]
        schwab, rec = self.bars.get(price, (0.0, 0.0))
        decimals = max(4, -int(math.floor(math.log10(self.step) + 1e-9)))
        rng = (f"{price:.{decimals}f}" if self.step <= STEP + 1e-9
               else f"{price:.{decimals}f} - {price + self.step - 10 ** -decimals:.{decimals}f}")
        text = f"{rng}: {fmt_volume(schwab + rec)} shares"
        if rec:
            text += f"\n  Schwab's 1m history: {fmt_volume(schwab)}\n  our stream's record: {fmt_volume(rec)}"
        QToolTip.showText(e.globalPosition().toPoint(), text, self)

    def leaveEvent(self, e):
        self.mouse = None
        self.update()
        QToolTip.hideText()


class HistogramPanel(QWidget):
    """The tab: ◀ the day ▶, the price step - / +, the day's total, and the bars. set_rows() gives it the 1D
    chart's minutes of a ticker (all the days read: the newest shown at first)."""

    def __init__(self):
        super().__init__()
        self.ticker, self.rows, self.days, self.day = "", [], [], None
        self.step, self.last = STEP, None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 2, 4, 2)
        lay.setSpacing(2)
        bar = QHBoxLayout()
        bar.setSpacing(4)

        def button(text, tip, slot):
            b = QPushButton(text)
            b.setFixedWidth(28)
            b.setStyleSheet("QPushButton { padding: 2px 0px; }")     # (the app's 12px padding: no room for it)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            bar.addWidget(b)
            return b

        self.prev_btn = button("◀", "The day before", lambda: self.move_day(-1))
        self.day_label = QLabel()
        self.day_label.setMinimumWidth(90)
        self.day_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bold = QFont(self.day_label.font())
        bold.setBold(True)
        self.day_label.setFont(bold)
        bar.addWidget(self.day_label)
        self.next_btn = button("▶", "The day after", lambda: self.move_day(1))
        bar.addSpacing(16)
        bar.addWidget(QLabel("Price step:"))
        self.less_btn = button("−", f"A smaller price step (by {STEP:.4f})", lambda: self.change_step(-1))
        self.step_label = QLabel()
        self.step_label.setMinimumWidth(50)
        self.step_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bar.addWidget(self.step_label)
        button("+", f"A larger price step (by {STEP:.4f})", lambda: self.change_step(1))
        bar.addSpacing(16)
        self.total = QLabel()
        bar.addWidget(self.total)
        bar.addStretch(1)
        legend = QLabel(f'<span style="color:{SCHWAB.name()}">■</span> Schwab\'s 1m history &nbsp; '
                        f'<span style="color:{RECORDED.name()}">■</span> our stream\'s record')
        legend.setToolTip("Each 1-minute candle's volume at its price (a minute that traded at several prices: "
                          "spread evenly from its low to its high). Amber: the minutes Schwab's history left out, "
                          "from our stream's record (as on the 1D chart). The white mark: the last price.")
        bar.addWidget(legend)
        lay.addLayout(bar)
        self.chart = HistogramChart()
        lay.addWidget(self.chart, 1)
        self.show_now()

    def set_rows(self, ticker, rows, message=""):
        """The ticker's minutes (the 1D chart's rows). A new ticker starts at its newest day; the same one keeps
        the day shown."""
        same = ticker == self.ticker
        self.ticker, self.rows = ticker, list(rows)
        self.days = sorted({r[7] for r in self.rows if r[5]})
        if not (same and self.day in self.days):
            self.day = self.days[-1] if self.days else None
        self.message = message
        self.show_now()

    def set_last(self, price):
        if price != self.last:
            self.last = price
            self.show_now()

    def move_day(self, by):
        if self.day in self.days:
            i = min(max(self.days.index(self.day) + by, 0), len(self.days) - 1)
            self.day = self.days[i]
            self.show_now()

    def change_step(self, by):
        self.step = round(max(STEP, self.step + by * STEP), 6)
        self.show_now()

    def show_now(self):
        i = self.days.index(self.day) if self.day in self.days else -1
        self.prev_btn.setEnabled(i > 0)
        self.next_btn.setEnabled(0 <= i < len(self.days) - 1)
        self.less_btn.setEnabled(self.step > STEP + 1e-9)
        self.step_label.setText(f"{self.step:.4f}")
        d = self.day
        self.day_label.setText(f"{DAY_NAMES[d.weekday()]} {fmt_date(d)}" if d else "-")
        bars = volume_at_prices(self.rows, d, self.step) if d else {}
        schwab = sum(v[0] for v in bars.values())
        rec = sum(v[1] for v in bars.values())
        self.total.setText(f"{self.ticker}  {fmt_volume(schwab + rec)} shares"
                           + (f" ({fmt_volume(rec)} from our record)" if rec else "") if bars else "")
        last = self.last if d is not None and d == (self.days[-1] if self.days else None) else None
        self.chart.set_bars(bars, self.step, last,
                            getattr(self, "message", "") or (f"Reading {self.ticker}'s 1-minute candles..."
                                                             if self.ticker and not self.rows else
                                                             "Open a ticker on the chart." if not self.ticker else ""))
