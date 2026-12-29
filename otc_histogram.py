"""The volume histogram, on the right of the Level II panel: a day's volume at each price of the ticker, as a
table - a row for each price step (0.0001 at first; - / + change it by 0.0001), highest price on top, as Level II's
rows; a bar in each row the shares traded at it that day. The current Bid's and Ask's rows marked (green / red), the
last price's too. ◀ / ▶ go to the day before / after (the last days of 1-minute candles read).

The volume comes from the 1-minute candles of the 1D chart: Schwab's, with the minutes its history left out added
from our stream's record (otc_intraday.fill_from_record) - those drawn in amber after Schwab's (cyan). A minute's
volume goes to its price; a minute that traded at several prices (low < high) spreads it evenly over the steps
from its low to its high (which of them traded how much the candle doesn't tell) - but a recorded minute's trades
each go to their own price (the stream has them)."""

import math

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap, QPolygonF
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QHBoxLayout, QHeaderView, QLabel, QPushButton, QStyledItemDelegate,
                             QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from otc_chart import RECORDED, fmt_date, fmt_volume

STEP = 0.0001               # the price step to start with, and what - / + change it by
SCHWAB = QColor("#2ad4e6")  # Schwab's 1-minute history's volume
BID_ROW = QColor("#0f3d1a")     # the current Bid's row
ASK_ROW = QColor("#4a1014")     # the current Ask's row
BID_TEXT, ASK_TEXT = "#4cff6a", "#ff6b78"
MAX_ROWS = 3000
BAR = Qt.ItemDataRole.UserRole      # the Volume cell's (Schwab's share of the widest row, the recorded share)
BOTH = Qt.ItemDataRole.UserRole + 1     # the Price cell's: the Bid and the Ask in its step (its text in 2 colors)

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




class BarDelegate(QStyledItemDelegate):
    """The Volume column: a bar from the left - Schwab's (cyan), then the recorded (amber) - its length the row's
    shares against the day's most at one price; the shares written at its right - dark where the bar is under them,
    light past it."""

    def paint(self, p, option, index):
        bg = index.data(Qt.ItemDataRole.BackgroundRole)
        if bg is not None:
            p.fillRect(option.rect, bg)
        schwab, rec = index.data(BAR) or (0.0, 0.0)
        r = QRectF(option.rect).adjusted(2, 2, -2, -2)
        w1, w2 = r.width() * schwab, r.width() * rec
        if w1:
            p.fillRect(QRectF(r.left(), r.top(), max(w1, 1.0), r.height()), SCHWAB)
        if w2:
            p.fillRect(QRectF(r.left() + w1, r.top(), max(w2, 1.0), r.height()), RECORDED)
        text = index.data(Qt.ItemDataRole.DisplayRole)
        if text:
            # at the right (over the bar where it reaches them): light on the dark background, dark on the bar
            box = QRectF(r.left(), r.top(), r.width() - 3, r.height())
            align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            p.save()
            p.setPen(QColor("#e8e8e8"))
            p.drawText(box, align, text)
            if w1 + w2:
                p.setClipRect(QRectF(r.left(), r.top(), max(w1 + w2, 1.0), r.height()))
                p.setPen(QColor("#000000"))
                p.drawText(box, align, text)
            p.restore()


def triangle(p, x, cy, w, h, color, left=True):
    """A small even triangle (the ◀ / ▶ glyph is the emoji font's on Windows: blurred, lopsided), its box from x,
    centred on cy, pointing left (else right)."""
    tip, base = (x, x + w) if left else (x + w, x)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawPolygon(QPolygonF([QPointF(tip, cy), QPointF(base, cy - h / 2), QPointF(base, cy + h / 2)]))
    p.restore()


def arrow_icon(left):
    """The day buttons' ◀ / ▶: a drawn triangle (light; gray when the button is disabled)."""
    icon = QIcon()
    for mode, color in ((QIcon.Mode.Normal, "#e8e8e8"), (QIcon.Mode.Disabled, "#5a5f66")):
        pm = QPixmap(24, 24)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        triangle(p, 7, 12, 10, 12, color, left)
        p.end()
        icon.addPixmap(pm, mode)
    return icon


class PriceDelegate(QStyledItemDelegate):
    """The Price column: the price, then a drawn ◀ (the last price's, the Bid's and the Ask's) and "Bid" / "Ask"
    after it; the Bid's and Ask's step (both in one) has "Bid" green and "Ask" red, as their own cells have them."""

    def paint(self, p, option, index):
        text = index.data(Qt.ItemDataRole.DisplayRole) or ""
        if " ◀" not in text:
            super().paint(p, option, index)
            return
        bg = index.data(Qt.ItemDataRole.BackgroundRole)
        if bg is not None:
            p.fillRect(option.rect, bg)
        price, _, side = text.partition(" ◀")
        fg = index.data(Qt.ItemDataRole.ForegroundRole)
        fg = fg.color() if hasattr(fg, "color") else QColor(fg) if fg is not None else QColor("#d8d8d8")
        if index.data(BOTH):
            parts = [(price, QColor("#ffffff")), (None, QColor("#ffffff")), ("Bid", QColor(BID_TEXT)),
                     ("/", QColor("#d8d8d8")), ("Ask", QColor(ASK_TEXT))]
        else:
            parts = [(price, fg), (None, fg)] + ([(side, fg)] if side else [])
        fm = option.fontMetrics
        x = option.rect.left() + 4
        cy = option.rect.center().y() + 0.5
        p.save()
        p.setFont(option.font)
        for part, color in parts:
            if part is None:        # the ◀: a space, the triangle, a hair after it
                h = max(7, round(fm.ascent() * 0.62))
                w = round(h * 0.85)
                x += fm.horizontalAdvance(" ")
                triangle(p, x, cy, w, h, color)
                x += w + 2
                continue
            p.setPen(color)
            r = QRectF(x, option.rect.top(), fm.horizontalAdvance(part) + 1, option.rect.height())
            p.drawText(r, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, part)
            x += fm.horizontalAdvance(part)
        p.restore()


class HistogramTable(QWidget):
    collapsed_changed = pyqtSignal(bool)      # folded (» / «): saved, Level II's tables wider
    condensed_changed = pyqtSignal(bool)      # Condense ticked / unticked by hand: saved
    """◀ the day ▶ and the price step - / + beside the table (Price | Volume, the shares written in it); set_rows() gives it the 1D
    chart's minutes of a ticker (all the days read: the newest shown at first), set_quote() the Bid / Ask / Last."""

    def __init__(self, row_height=None):
        super().__init__()
        self.ticker, self.rows, self.days, self.day = "", [], [], None
        self.step, self.bid, self.ask, self.last = STEP, None, None, None
        self.message, self.shown = "", None
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        # left of the table, one above the other: ◀ the day ▶, then + the price step - (the table: all the height)
        bar = QWidget()
        bar.setObjectName("l2bar")          # (the Level II bar's look)
        bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        col = QVBoxLayout(bar)
        col.setContentsMargins(2, 2, 2, 2)
        col.setSpacing(2)

        def button(text, tip, slot, icon=None):
            b = QPushButton(text)
            if icon is not None:
                b.setIcon(icon)
            b.setFixedSize(44, 20)
            b.setStyleSheet("QPushButton { padding: 0px; }")     # (the app's 12px padding: no room for it)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            col.addWidget(b, 0, Qt.AlignmentFlag.AlignHCenter)
            return b

        def label(tip):
            lb = QLabel()
            lb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lb.setToolTip(tip)
            col.addWidget(lb)
            return lb

        self.collapsed = False
        self.fold_btn = button("»", "Fold the histogram (Level II's tables get its room)",
                               lambda: self.set_collapsed(not self.collapsed, by_hand=True))
        self.fold_btn.setStyleSheet("QPushButton { padding: 0px; font-weight: bold; font-size: 15px; }")
        col.addSpacing(24)      # (the day and step selectors: lower, apart from the fold button)
        self.prev_btn = button("", "The day before", lambda: self.move_day(-1), arrow_icon(True))
        self.day_label = label("The day shown")
        bold = QFont(self.day_label.font())
        bold.setBold(True)
        self.day_label.setFont(bold)
        self.next_btn = button("", "The day after", lambda: self.move_day(1), arrow_icon(False))
        col.addSpacing(10)
        button("+", f"A larger price step (by {STEP:.4f})", lambda: self.change_step(1))
        self.step_label = label("The price step: each row's prices")
        self.less_btn = button("−", f"A smaller price step (by {STEP:.4f})", lambda: self.change_step(-1))
        col.addSpacing(10)
        # Condense: only the prices that traded that day (and the Bid's, the Ask's and the last price's rows)
        self.condensed = False
        tip = "Condense: hide the prices nothing traded at that day (the Bid's, Ask's and last price's rows stay)"
        cond_label = label(tip)
        cond_label.setText("Condense")
        self.condense_box = QCheckBox()
        self.condense_box.setToolTip(tip)
        self.condense_box.toggled.connect(lambda on: self.set_condensed(on, by_hand=True))
        col.addWidget(self.condense_box, 0, Qt.AlignmentFlag.AlignHCenter)
        col.addStretch(1)
        self.folding = [w for w in (col.itemAt(k).widget() for k in range(col.count()))
                        if w is not None and w is not self.fold_btn]       # (hidden when folded)
        lay.addWidget(bar)
        self.selectors = bar

        t = self.table = QTableWidget(0, 2)
        t.setHorizontalHeaderLabels(["Price", "Volume"])
        t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        t.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        t.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        rows = t.verticalHeader()
        rows.setVisible(False)
        rows.setMinimumSectionSize(1)
        rows.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        rows.setDefaultSectionSize(row_height or t.fontMetrics().height() + 4)     # (Level II's rows)
        hdr = t.horizontalHeader()
        hdr.setHighlightSections(False)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        t.setItemDelegateForColumn(0, PriceDelegate(t))
        t.setItemDelegateForColumn(1, BarDelegate(t))
        t.horizontalHeaderItem(0).setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        t.horizontalHeaderItem(1).setToolTip(
            "Each 1-minute candle's volume at its price (a minute that traded at several prices: spread evenly from "
            "its low to its high). Cyan: Schwab's 1m history; amber: the minutes it left out, from our stream's "
            "record (as on the 1D chart).")
        lay.addWidget(t, 1)
        self.show_now()

    def set_collapsed(self, on, by_hand=False):
        """Folded: only the » / « button (a thin strip on Level II's right); open: the selectors and the table."""
        self.collapsed = bool(on)
        for w in self.folding + [self.table]:
            w.setVisible(not self.collapsed)
        self.fold_btn.setText("«" if self.collapsed else "»")
        self.fold_btn.setFixedSize(18 if self.collapsed else 44, 20 if not self.collapsed else 60)    # (folded: a slim strip)
        self.fold_btn.setToolTip("Open the histogram (the day's volume at each price)" if self.collapsed else
                                 "Fold the histogram (Level II's tables get its room)")
        if by_hand:
            self.collapsed_changed.emit(self.collapsed)

    def set_condensed(self, on, by_hand=False):
        """Condensed: only the rows of the prices traded that day, the Bid's, the Ask's and the last price's."""
        on = bool(on)
        if self.condense_box.isChecked() != on:     # (set from here: not as by hand)
            self.condense_box.blockSignals(True)
            self.condense_box.setChecked(on)
            self.condense_box.blockSignals(False)
        if on == self.condensed:
            return
        self.condensed = on
        self.shown = None           # (scrolled to the Bid / Ask again: the rows moved)
        self.show_now()
        if by_hand:
            self.condensed_changed.emit(on)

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

    def set_quote(self, bid, ask, last):
        """The current Bid / Ask / Last (Level II's quote): their rows marked."""
        if (bid, ask, last) != (self.bid, self.ask, self.last):
            self.bid, self.ask, self.last = bid, ask, last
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
        self.day_label.setText(f"{DAY_NAMES[d.weekday()]}\n{fmt_date(d)}" if d else "-")
        bars = volume_at_prices(self.rows, d, self.step) if d else {}
        schwab = sum(v[0] for v in bars.values())
        rec = sum(v[1] for v in bars.values())
        # (the day's total: the day's tooltip; no bars: why, in the table's place)
        self.day_label.setToolTip(f"{fmt_volume(schwab + rec)} shares that day" + (
            f" ({fmt_volume(rec)} from our stream's record)" if rec else "") if bars else "The day shown")
        self.table.setToolTip("" if bars else self.message or (
            f"Reading {self.ticker}'s 1-minute candles..." if self.ticker and not self.rows else
            "No trades that day." if self.ticker else ""))
        self.fill(bars)

    def fill(self, bars):
        """The rows: every step from the lowest price traded (or the Bid) to the highest (or the Ask), the highest
        on top; the Bid's and Ask's rows marked (today's only: they're now)."""
        t = self.table
        today = bool(self.days) and self.day == self.days[-1]
        marks = {}
        if today:
            for price, name in ((self.bid, "bid"), (self.ask, "ask")):
                if price:
                    marks.setdefault(bucket(price, self.step), []).append(name)
        prices = set(bars) | set(marks)
        if not prices:
            t.setRowCount(0)
            return
        lo, hi = min(prices), max(prices)
        n = min(int(round((hi - lo) / self.step)) + 1, MAX_ROWS)
        steps = [round(hi - k * self.step, 6) for k in range(n)]
        top = max((sum(v) for v in bars.values()), default=0.0) or 1.0
        last = bucket(self.last, self.step) if today and self.last else None
        if self.condensed:      # (Condense: the prices nothing traded at, gone - but the Bid's, Ask's and last's)
            steps = [s for s in steps if sum(bars.get(s, (0.0, 0.0))) > 0 or s in marks or s == last]
            n = len(steps)
        decimals = max(4, -int(math.floor(math.log10(self.step) + 1e-9)))
        first = (self.ticker, self.day, self.step) != self.shown
        t.setUpdatesEnabled(False)
        t.setRowCount(n)
        for r, price in enumerate(steps):
            sch, rc = bars.get(price, (0.0, 0.0))
            names = marks.get(price, [])
            bg = (BID_ROW if names == ["bid"] else ASK_ROW if names == ["ask"] else
                  QColor("#3a3410") if names else None)     # (Bid and Ask in one step: both)
            # the Bid's / Ask's price cell (only it) green / red, "◀Bid" / "◀Ask" after the price; the last price's ◀
            side = {("bid",): "Bid", ("ask",): "Ask"}.get(tuple(names), "Bid/Ask" if names else "")
            label = f"{price:.{decimals}f}" + (f" ◀{side}" if side else " ◀" if price == last else "")
            cells = (label, fmt_volume(sch + rc) if sch + rc else "")       # (the shares: the bar's delegate writes)
            for c, text in enumerate(cells):
                item = t.item(r, c)
                if item is None:
                    item = QTableWidgetItem()
                    t.setItem(r, c, item)
                item.setText(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                item.setBackground(bg if bg is not None and c == 0 else QColor(0, 0, 0, 0))
                item.setForeground(QColor(BID_TEXT if names == ["bid"] else ASK_TEXT if names == ["ask"] else
                                          "#ffffff" if price == last else "#d8d8d8") if c == 0 else
                                   QColor("#d8d8d8"))
            t.item(r, 1).setData(BAR, (sch / top, rc / top))
            t.item(r, 0).setData(BOTH, len(names) > 1)
        t.setUpdatesEnabled(True)
        if first and bars:      # a new ticker / day / step (its bars come): the Bid-Ask (else the most traded) in
            self.shown = (self.ticker, self.day, self.step)     # the middle
            at = (sum(marks) / len(marks) if marks else max(bars, key=lambda k: sum(bars[k])))
            row = min(range(len(steps)), key=lambda k: abs(steps[k] - at))
            QTimer.singleShot(0, lambda: row < t.rowCount() and t.scrollToItem(
                t.item(row, 0), QAbstractItemView.ScrollHint.PositionAtCenter))     # (once laid out)
