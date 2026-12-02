"""
otc_alert_dialog.py - The price / volume alert dialog (Add alert... on the chart's right-click menu, or a
double-click on an alert's tag), the alerts list (Alerts... on that menu), and the alerts trees (the Monitor
tab's Alerts, per ticker; the chart's Alerts tab under it). The alerts themselves are
in the shared data (otc_alerts.py); the main server checks them.
"""

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout,
                             QHBoxLayout, QHeaderView, QLabel, QMenu, QPushButton, QStackedWidget, QTableWidget,
                             QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

import otc_alerts as A
from otc_checklist import PriceBox
from otc_trade import fmt_price

AMBER = "#f0a020"


class AlertDialog(QDialog):
    """An alert of `ticker`: On (Last / Bid / Ask / Volume), Is (At or above / At or below / Above /
    Below), the value (a price box with +/-, or the volume's ratio to its 30-day average), Clicked (back
    to where the chart was clicked) and Telegram. clicked: ("price", price) or ("volume", volume) where
    the chart was right-clicked; alert: the alert being edited (else a new one). quote: {"last", "bid",
    "ask"} now, for the line under it. After exec(): result() is the alert's fields
    {"field", "cond", "value", "telegram"}, or "delete"."""

    def __init__(self, parent, ticker, clicked, avg_volume, quote=None, alert=None):
        super().__init__(parent)
        self.ticker, self.avg = ticker, avg_volume or 0
        self.quote = quote or {}
        self.answer = None
        kind, at = clicked
        self.clicked_price = at if kind == "price" else (alert or {}).get("value") if alert and alert.get(
            "field") != "volume" else (self.quote.get("last") or 0.0)
        self.clicked_ratio = round(at / self.avg, 1) if kind == "volume" and self.avg else (
            alert.get("value") if alert and alert.get("field") == "volume" else 2.0)
        self.setWindowTitle(f"{'Edit' if alert else 'Add'} alert: {ticker}")
        root = QVBoxLayout(self)
        title = QLabel(f"<b style='font-size:13pt; color:{AMBER}'>Alert on {ticker}</b>")
        root.addWidget(title)
        form = QFormLayout()
        self.field = QComboBox()
        for key, (name, _) in A.FIELDS.items():
            self.field.addItem(name if key != "volume" else f"Volume (x the {A.VOLUME_DAYS}-day average)", key)
        self.cond = QComboBox()
        for key, (name, sign) in A.CONDS.items():
            self.cond.addItem(f"{name}  ({sign})", key)
        # the value: a price box, or the volume's ratio
        self.stack = QStackedWidget()
        price_row = QWidget()
        pl = QHBoxLayout(price_row)
        pl.setContentsMargins(0, 0, 0, 0)
        start = alert["value"] if alert and alert.get("field") != "volume" else (self.clicked_price or 0.0001)
        self.price = PriceBox(start, reset_tip="Back to " + ("its value" if alert else "the clicked point"))
        pl.addWidget(self.price)
        self.price_clicked = QPushButton("Clicked")
        self.price_clicked.setToolTip(f"Back to the price where the chart was clicked ({fmt_price(self.clicked_price)})"
                                      if self.clicked_price else "")
        self.price_clicked.setEnabled(bool(self.clicked_price))
        self.price_clicked.clicked.connect(lambda: self.price.edit.setText(fmt_price(self.clicked_price)))
        pl.addWidget(self.price_clicked)
        pl.addStretch()
        vol_row = QWidget()
        vl = QHBoxLayout(vol_row)
        vl.setContentsMargins(0, 0, 0, 0)
        self.ratio = QDoubleSpinBox()
        self.ratio.setRange(0.1, 1000.0)
        self.ratio.setDecimals(1)
        self.ratio.setSingleStep(0.1)
        self.ratio.setSuffix("x")
        self.ratio.setFixedWidth(100)
        self.ratio.setValue(alert["value"] if alert and alert.get("field") == "volume" else self.clicked_ratio)
        vl.addWidget(self.ratio)
        self.ratio_clicked = QPushButton("Clicked")
        self.ratio_clicked.setToolTip(f"Back to the volume where the chart was clicked ({self.clicked_ratio:.1f}x)")
        self.ratio_clicked.clicked.connect(lambda: self.ratio.setValue(self.clicked_ratio))
        vl.addWidget(self.ratio_clicked)
        vl.addStretch()
        self.stack.addWidget(price_row)
        self.stack.addWidget(vol_row)
        form.addRow("On:", self.field)
        form.addRow("Is:", self.cond)
        form.addRow("Value:", self.stack)
        root.addLayout(form)
        self.info = QLabel("")
        self.info.setStyleSheet("color: #a8a8a8;")
        root.addWidget(self.info)
        self.telegram = QCheckBox("Telegram: tell the account's phones")
        self.telegram.setChecked(alert.get("telegram", True) if alert else True)
        root.addWidget(self.telegram)
        note = QLabel("The main server checks it on the live quotes, in the market's hours. It fires once "
                      "(Alerts... turns it on again).")
        note.setWordWrap(True)
        note.setStyleSheet("color: #8a8a8a;")
        root.addWidget(note)
        buttons = QHBoxLayout()
        if alert:
            delete = QPushButton("Delete")
            delete.clicked.connect(self.delete)
            buttons.addWidget(delete)
        buttons.addStretch()
        self.ok = QPushButton("Save" if alert else "Create")
        self.ok.setDefault(True)
        self.ok.clicked.connect(self.accept_it)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(self.ok)
        buttons.addWidget(cancel)
        root.addLayout(buttons)
        # the start: the alert's, else from where the chart was clicked
        field = alert["field"] if alert else ("volume" if kind == "volume" else "last")
        self.field.setCurrentIndex(self.field.findData(field))
        cond = alert["cond"] if alert else ("ge" if kind == "volume" or not self.quote.get("last")
                                            or at >= self.quote["last"] else "le")
        self.cond.setCurrentIndex(self.cond.findData(cond))
        self.field.currentIndexChanged.connect(self.update_info)
        self.ratio.valueChanged.connect(self.update_info)
        self.price.price_changed.connect(lambda _p: self.update_info())
        self.update_info()

    def update_info(self, *_):
        field = self.field.currentData()
        volume = field == "volume"
        self.stack.setCurrentIndex(1 if volume else 0)
        if volume:
            if self.avg:
                self.info.setText(f"{A.VOLUME_DAYS}-day average volume: {int(self.avg):,}. It fires when today's "
                                  f"volume reaches {int(self.ratio.value() * self.avg):,}.")
            else:
                self.info.setText(f"No volume for {self.ticker} in the last {A.VOLUME_DAYS} days: no volume alert.")
            self.ok.setEnabled(bool(self.avg))
        else:
            q = self.quote
            parts = [f"{n} {fmt_price(q[k])}" for k, n in (("last", "Last"), ("bid", "Bid"), ("ask", "Ask")) if q.get(k)]
            self.info.setText("Now: " + " · ".join(parts) if parts else "")
            self.ok.setEnabled(self.price.price() > 0)

    def accept_it(self):
        volume = self.field.currentData() == "volume"
        value = round(self.ratio.value(), 1) if volume else self.price.price()
        if value <= 0:
            return
        self.answer = {"field": self.field.currentData(), "cond": self.cond.currentData(), "value": value,
                       "telegram": self.telegram.isChecked()}
        self.accept()

    def delete(self):
        self.answer = "delete"
        self.accept()

    def result_alert(self):
        return self.answer


class AlertsDialog(QDialog):
    """The account's alerts: active first. edit(id), rearm(id), delete(id), open(ticker) are the app's."""

    def __init__(self, parent, account, alerts, edit, rearm, delete, open_chart):
        super().__init__(parent)
        self.setWindowTitle(f"Alerts: account ...{account}")
        self.resize(760, 420)
        self.edit_cb, self.rearm_cb, self.delete_cb, self.open_cb = edit, rearm, delete, open_chart
        root = QVBoxLayout(self)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Ticker", "Alert", "State", "Made", "Fired"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.cellDoubleClicked.connect(lambda r, _c: self.open_cb(self.table.item(r, 0).text()))
        root.addWidget(self.table, 1)
        row = QHBoxLayout()
        for text, fn in (("Edit...", self.edit_cb), ("Turn on again", self.rearm_cb), ("Delete", self.delete_cb)):
            b = QPushButton(text)
            b.clicked.connect(lambda _c=False, f=fn: self.selected() and f(self.selected()))
            row.addWidget(b)
        row.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        root.addLayout(row)
        hint = QLabel("Double-click a row to open its chart.")
        hint.setStyleSheet("color: #8a8a8a;")
        root.addWidget(hint)
        self.show_alerts(alerts)

    def selected(self):
        r = self.table.currentRow()
        item = self.table.item(r, 0) if r >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def show_alerts(self, alerts):
        alerts = sorted(alerts, key=lambda a: (a.get("state") != "active", a.get("ticker", ""), a.get("created", "")))
        self.table.setRowCount(len(alerts))
        for r, a in enumerate(alerts):
            fired = a.get("state") == "triggered"
            now = a.get("triggered_value")
            cells = [a.get("ticker", ""), A.describe(a), "Fired" if fired else "Active",
                     str(a.get("created", "")).replace("T", " ")[:16],
                     (str(a.get("triggered_at", "")).replace("T", " ")[:16]
                      + (f" ({A.value_text(a, now / a['avg_volume']) if a.get('field') == 'volume' and a.get('avg_volume') else fmt_price(now)})"
                         if now is not None else "")) if fired else ""]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if c == 0:
                    item.setData(Qt.ItemDataRole.UserRole, a.get("id"))
                if c == 2:
                    item.setForeground(Qt.GlobalColor.gray if fired else Qt.GlobalColor.green)
                self.table.setItem(r, c, item)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)


# ---- the alerts as a tree: the Monitor tab's Alerts (tickers, each with its alerts) and the chart's Alerts tab ----
FIELD_ORDER = {"bid": 0, "ask": 1, "last": 2, "volume": 3}     # an alert's type: the sublist's order
TICKER_COLOR = "#e3b23c"
FIRED_COLOR = "#8a8a8a"


def alert_sort_key(a):
    """By type (Bid / Ask / Last / Volume), the active before the fired, then its value (highest first)."""
    return (FIELD_ORDER.get(a.get("field"), 9), a.get("state") != "active", -(a.get("value") or 0),
            a.get("created", ""))


def fired_text(a):
    """When it fired, and the value then ("" while active)."""
    if a.get("state") != "triggered":
        return ""
    now = a.get("triggered_value")
    at = str(a.get("triggered_at", "")).replace("T", " ")[:16]
    if now is None:
        return at
    shown = (A.value_text(a, now / a["avg_volume"]) if a.get("field") == "volume" and a.get("avg_volume")
             else f"{int(now):,}" if a.get("field") == "volume" else fmt_price(now))
    return f"{at} ({shown})"


class AlertsTree(QTreeWidget):
    """The alerts. grouped: a line per ticker (its counts) with its alerts under it, sorted by type; else (the chart's
    one ticker) only the alerts. Double-click: an alert edited, a ticker's chart opened; right-click: Edit / Turn on
    again / Delete / Open chart; each alert's Clear button deletes it (no question), a ticker's Clear all its alerts
    (asked first). edit(id), rearm(id), delete(id), open_chart(ticker), clear_all(ticker) are the app's. fit: as tall as
    all its rows (no scroll bar of its own: the Monitor tab's page scrolls)."""

    COLUMNS = ["Alert", "Condition", "State", "Made", "Fired", "Note", "", ""]
    REARM_COL = 6           # a fired alert's Re-enable button (its value asked: rearm(id))
    CLEAR_COL = 7           # each alert's Clear button; a ticker's Clear all

    def __init__(self, edit, rearm, delete, open_chart, grouped=True, fit=False, clear_all=None):
        super().__init__()
        self.edit_cb, self.rearm_cb, self.delete_cb, self.open_cb = edit, rearm, delete, open_chart
        self.clear_all_cb = clear_all
        self.grouped, self.fit = grouped, fit
        self.folded = set()             # the tickers closed (kept while the list is rebuilt)
        self.setColumnCount(len(self.COLUMNS))
        self.setHeaderLabels(["Ticker / Alert" if grouped else "Alert"] + self.COLUMNS[1:])
        self.setRootIsDecorated(grouped)
        self.header().setStretchLastSection(False)      # (the Clear column only as wide as its button)
        self.setUniformRowHeights(True)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self.on_menu)
        self.itemDoubleClicked.connect(self.on_double)
        self.itemExpanded.connect(lambda it: self.on_fold(it, False))
        self.itemCollapsed.connect(lambda it: self.on_fold(it, True))
        if fit:
            self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.fit_height()

    def on_fold(self, it, folded):
        d = it.data(0, Qt.ItemDataRole.UserRole)
        if d and d[0] == "ticker":
            (self.folded.add if folded else self.folded.discard)(d[1])
        self.fit_height()

    def show_alerts(self, alerts, flt=""):
        """The alerts (the chosen account's); flt: only the tickers holding it (the Monitor tab's filter)."""
        flt = (flt or "").strip().upper()
        alerts = [a for a in alerts if isinstance(a, dict) and flt in str(a.get("ticker", "")).upper()]
        picked = self.picked()
        self.blockSignals(True)         # (no fold signals while rebuilt)
        self.clear()
        bold = QFont(self.font())
        bold.setBold(True)
        if self.grouped:
            by = {}
            for a in alerts:
                by.setdefault(a.get("ticker", "?"), []).append(a)
            for ticker in sorted(by):
                rows = sorted(by[ticker], key=alert_sort_key)
                on = sum(a.get("state") == "active" for a in rows)
                top = QTreeWidgetItem([ticker, f"{len(rows)} alert{'s' if len(rows) != 1 else ''}",
                                       f"{on} active" + (f", {len(rows) - on} fired" if len(rows) > on else "")])
                top.setData(0, Qt.ItemDataRole.UserRole, ("ticker", ticker))
                top.setFont(0, bold)
                top.setForeground(0, QColor(TICKER_COLOR))
                top.setToolTip(0, "Double-click: its chart")
                self.addTopLevelItem(top)
                for a in rows:
                    top.addChild(self.alert_item(a))
                top.setExpanded(ticker not in self.folded)
        else:
            for a in sorted(alerts, key=alert_sort_key):
                self.addTopLevelItem(self.alert_item(a))
        self.blockSignals(False)
        self.add_clear_buttons()
        for c in range(self.columnCount()):
            self.resizeColumnToContents(c)
        self.setColumnWidth(self.REARM_COL, QPushButton("Re-enable").sizeHint().width() + 6)
        self.setColumnWidth(self.CLEAR_COL, QPushButton("Clear all" if self.grouped and self.clear_all_cb
                                                        else "Clear").sizeHint().width() + 6)
        if picked:
            it = self.find(picked)
            if it is not None:
                self.setCurrentItem(it)
        self.fit_height()

    def alert_item(self, a):
        fired = a.get("state") == "triggered"
        sign = A.CONDS.get(a.get("cond"), ("", "?"))[1]
        cond = f"{sign} {A.value_text(a)}" + (f" the {A.VOLUME_DAYS}-day average" if a.get("field") == "volume" else "")
        it = QTreeWidgetItem([A.FIELDS.get(a.get("field"), ("?",))[0], cond, "Fired" if fired else "Active",
                              str(a.get("created", "")).replace("T", " ")[:16], fired_text(a), str(a.get("note") or "")])
        it.setData(0, Qt.ItemDataRole.UserRole, ("alert", a.get("id"), a.get("ticker"), fired))
        it.setForeground(2, QColor(FIRED_COLOR if fired else "#1db31d"))
        if fired:
            for c in (0, 1, 3, 4, 5):
                it.setForeground(c, QColor(FIRED_COLOR))
        it.setToolTip(1, f"{a.get('ticker', '')} {A.describe(a)}\nDouble-click: edit it")
        return it

    def add_clear_buttons(self):
        """Each alert's line: a small Clear button (its own column), a fired one's Re-enable; a ticker's line: Clear
        all (its alerts)."""
        row_h = self.fontMetrics().height() + 4
        for i in range(self.topLevelItemCount()):
            top = self.topLevelItem(i)
            for it in [top] + [top.child(j) for j in range(top.childCount())]:
                d = it.data(0, Qt.ItemDataRole.UserRole)
                if not d or (d[0] == "ticker" and self.clear_all_cb is None):
                    continue
                alert = d[0] == "alert"
                b = QPushButton("Clear" if alert else "Clear all")
                b.setToolTip("Clear this alert (delete it)" if alert else f"Clear all of {d[1]}'s alerts (asked first)")
                b.setFixedHeight(row_h)
                b.setStyleSheet("QPushButton { padding: 0px 8px; }" if alert
                                else "QPushButton { padding: 0px 8px; color: #ff7070; }")
                b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                # (later: the list is rebuilt, this button with it)
                fn = self.delete_cb if alert else self.clear_all_cb
                b.clicked.connect(lambda _c=False, key=d[1], f=fn: QTimer.singleShot(0, lambda: f(key)))
                self.setItemWidget(it, self.CLEAR_COL, b)
                if alert and d[3]:          # (fired)
                    r = QPushButton("Re-enable")
                    r.setToolTip("Turn it on again: its value asked (the same to start with)")
                    r.setFixedHeight(row_h)
                    r.setStyleSheet("QPushButton { padding: 0px 8px; color: #1db31d; }")
                    r.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                    r.clicked.connect(lambda _c=False, key=d[1]: QTimer.singleShot(0, lambda: self.rearm_cb(key)))
                    self.setItemWidget(it, self.REARM_COL, r)

    def picked(self):
        """The selected line's (kind, id): kept while the list is rebuilt."""
        d = self.currentItem().data(0, Qt.ItemDataRole.UserRole) if self.currentItem() else None
        return d[:2] if d else None

    def find(self, key):
        for i in range(self.topLevelItemCount()):
            top = self.topLevelItem(i)
            for it in [top] + [top.child(j) for j in range(top.childCount())]:
                d = it.data(0, Qt.ItemDataRole.UserRole)
                if d and tuple(d[:2]) == tuple(key):
                    return it
        return None

    def on_double(self, it, _col):
        d = it.data(0, Qt.ItemDataRole.UserRole)
        if d and d[0] == "ticker":
            self.open_cb(d[1])
        elif d:
            self.edit_cb(d[1])

    def on_menu(self, pos):
        it = self.itemAt(pos)
        d = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        if not d:
            return
        menu = QMenu(self)
        if d[0] == "alert":
            menu.addAction("Edit...", lambda: self.edit_cb(d[1]))
            if d[3]:
                menu.addAction("Re-enable...", lambda: self.rearm_cb(d[1]))
            menu.addAction("Delete", lambda: self.delete_cb(d[1]))
            if self.grouped:
                menu.addSeparator()
                menu.addAction(f"Open {d[2]}'s chart", lambda: self.open_cb(d[2]))
        else:
            menu.addAction(f"Open {d[1]}'s chart", lambda: self.open_cb(d[1]))
            if self.clear_all_cb is not None:
                menu.addAction(f"Clear all of {d[1]}'s alerts...", lambda: self.clear_all_cb(d[1]))
        menu.exec(self.viewport().mapToGlobal(pos))

    def fit_height(self):
        """fit: as tall as its rows shown (none: a row's room)."""
        if not self.fit:
            return
        rows, it = 0, self.topLevelItem(0)
        while it is not None:
            rows += 1
            it = self.itemBelow(it)
        row_h = self.sizeHintForRow(0) if self.topLevelItemCount() else 0
        row_h = row_h if row_h > 0 else self.fontMetrics().height() + 6
        bar = self.horizontalScrollBar()
        extra = bar.sizeHint().height() if bar.maximum() > 0 else 0
        self.setFixedHeight(self.header().sizeHint().height() + max(rows, 1) * row_h + 2 * self.frameWidth()
                            + extra + 2)


def fired_button(clicked):
    """Clear all fired (under an alerts list): the fired alerts deleted (asked first)."""
    b = QPushButton("Clear all fired")
    b.setToolTip("Delete the alerts that fired (asked first); the active ones stay")
    b.clicked.connect(clicked)
    return b


class TickerAlerts(QWidget):
    """The chart's Alerts tab (under the chart, beside Level II and News): the chart's ticker's alerts, sorted by
    type, and Add alert... add(ticker) and the tree's callbacks are the app's."""

    def __init__(self, add, edit, rearm, delete, open_chart, clear_all=None, clear_fired=None):
        super().__init__()
        self.ticker = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 2, 4, 2)
        top = QHBoxLayout()
        self.title = QLabel()
        top.addWidget(self.title)
        top.addStretch()
        self.add_btn = QPushButton("Add alert...")
        self.add_btn.setToolTip("A price or volume alert on the chart's ticker (also on the chart's right-click menu)")
        self.add_btn.clicked.connect(lambda: self.ticker and add(self.ticker))
        top.addWidget(self.add_btn)
        self.clear_all_btn = QPushButton("Clear all")
        self.clear_all_btn.setToolTip("Clear all of the ticker's alerts (asked first)")
        self.clear_all_btn.setStyleSheet("QPushButton { color: #ff7070; }")
        self.clear_all_btn.clicked.connect(lambda: self.ticker and clear_all and clear_all(self.ticker))
        self.clear_all_btn.setVisible(clear_all is not None)
        top.addWidget(self.clear_all_btn)
        lay.addLayout(top)
        self.tree = AlertsTree(edit, rearm, delete, open_chart, grouped=False)
        lay.addWidget(self.tree, 1)
        self.clear_fired_btn = fired_button(lambda: self.ticker and clear_fired and clear_fired(self.ticker))
        self.clear_fired_btn.setVisible(clear_fired is not None)
        under = QHBoxLayout()
        under.addWidget(self.clear_fired_btn)
        under.addStretch()
        lay.addLayout(under)

    def show_alerts(self, ticker, alerts):
        """The ticker's alerts (of the chosen account's); returns how many are active."""
        self.ticker = ticker or ""
        mine = [a for a in alerts if isinstance(a, dict) and a.get("ticker") == self.ticker]
        on = sum(a.get("state") == "active" for a in mine)
        if not self.ticker:
            self.title.setText("No ticker on the chart")
        else:
            self.title.setText(f"<b style='color:{TICKER_COLOR}'>{self.ticker}</b>: " + (
                f"{on} active" + (f", {len(mine) - on} fired" if len(mine) > on else "") if mine else "no alerts"))
        self.add_btn.setEnabled(bool(self.ticker))
        self.clear_all_btn.setEnabled(bool(mine))
        self.clear_fired_btn.setEnabled(len(mine) > on)
        self.tree.show_alerts(mine)
        return on


class RearmDialog(QDialog):
    """Re-enable a fired alert: its value (a price box with +/-, or the volume's ratio), its own value to start with.
    quote: {"last", "bid", "ask"} now, for the line under it. After exec(): value."""

    def __init__(self, parent, alert, quote=None, avg_volume=None):
        super().__init__(parent)
        self.alert = alert
        self.value = None
        volume = alert.get("field") == "volume"
        self.setWindowTitle(f"Re-enable alert: {alert.get('ticker', '')}")
        root = QVBoxLayout(self)
        root.addWidget(QLabel(f"<b style='font-size:13pt; color:{AMBER}'>Re-enable: {alert.get('ticker', '')}</b>"))
        fired = fired_text(alert)
        if fired:
            was = QLabel(f"It fired {fired}: {A.describe(alert)}")
            was.setStyleSheet("color: #a8a8a8;")
            root.addWidget(was)
        row = QHBoxLayout()
        name, sign = A.FIELDS.get(alert.get("field"), ("?",))[0], A.CONDS.get(alert.get("cond"), ("", "?"))[1]
        row.addWidget(QLabel(f"<b>{name} {sign}</b>"))
        if volume:
            self.ratio = QDoubleSpinBox()
            self.ratio.setRange(0.1, 1000.0)
            self.ratio.setDecimals(1)
            self.ratio.setSingleStep(0.1)
            self.ratio.setSuffix("x")
            self.ratio.setFixedWidth(100)
            self.ratio.setValue(float(alert.get("value") or 2.0))
            row.addWidget(self.ratio)
            row.addWidget(QLabel(f"the {A.VOLUME_DAYS}-day average"))
        else:
            self.price = PriceBox(float(alert.get("value") or 0.0001), reset_tip="Back to its value")
            row.addWidget(self.price)
        row.addStretch()
        root.addLayout(row)
        q = quote or {}
        parts = [f"{n} {fmt_price(q[k])}" for k, n in (("last", "Last"), ("bid", "Bid"), ("ask", "Ask")) if q.get(k)]
        if volume and avg_volume:
            parts = [f"{A.VOLUME_DAYS}-day average volume: {int(avg_volume):,}"]
        if parts:
            info = QLabel(("Now: " if not volume else "") + " · ".join(parts))
            info.setStyleSheet("color: #a8a8a8;")
            root.addWidget(info)
        buttons = QHBoxLayout()
        buttons.addStretch()
        ok = QPushButton("Re-enable")
        ok.setDefault(True)
        ok.clicked.connect(self.accept_it)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(ok)
        buttons.addWidget(cancel)
        root.addLayout(buttons)

    def accept_it(self):
        value = round(self.ratio.value(), 1) if self.alert.get("field") == "volume" else self.price.price()
        if value > 0:
            self.value = value
            self.accept()
