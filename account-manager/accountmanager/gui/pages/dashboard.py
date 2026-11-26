"""Customizable financial dashboard with interactive charts."""

from __future__ import annotations

from datetime import date, timedelta

from PySide6.QtCharts import (QBarCategoryAxis, QBarSeries, QBarSet, QChart, QChartView,
                              QPieSeries, QValueAxis)
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QCursor, QPainter
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFrame,
                               QGridLayout, QHBoxLayout, QLabel, QProgressBar, QPushButton,
                               QScrollArea, QToolTip, QVBoxLayout, QWidget)

from ...dates import add_months, period_range
from ...i18n import tr
from ...ledger import DEFAULT_SETTINGS
from ...money import format_amount, to_decimal
from .. import ui
from ..theme import colors
from .base import Page

WIDGETS = DEFAULT_SETTINGS["dashboard_widgets"]


class Card(QFrame):
    def __init__(self, title: str):
        super().__init__()
        self.setObjectName("card")
        lay = QVBoxLayout(self)
        t = QLabel(title)
        t.setObjectName("cardTitle")
        self.value = QLabel("-")
        self.value.setObjectName("cardValue")
        self.value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(t)
        lay.addWidget(self.value)


class DashboardPage(Page):
    page_key = "dashboard"

    def __init__(self, main):
        super().__init__(main)
        bar = QHBoxLayout()
        self.currency = QComboBox()
        self.currency.setObjectName("dashCurrency")
        self.period = QComboBox()
        for key in ("this_month", "last_month", "this_year", "all_time"):
            self.period.addItem(tr(f"period_{key}"), key)
        bar.addWidget(QLabel(tr("f_currency")))
        bar.addWidget(self.currency)
        bar.addWidget(QLabel(tr("col_period")))
        bar.addWidget(self.period)
        bar.addStretch(1)
        self.btn_customize = QPushButton(tr("btn_customize"))
        self.btn_customize.clicked.connect(self.customize)
        bar.addWidget(self.btn_customize)
        self.layout_.addLayout(bar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        self.body = QVBoxLayout(body)
        scroll.setWidget(body)
        self.layout_.addWidget(scroll, 1)

        # cards
        self.cards_box = QWidget()
        grid = QGridLayout(self.cards_box)
        grid.setContentsMargins(0, 0, 0, 0)
        self.cards = {}
        for i, key in enumerate(("balance", "income", "expense", "net", "net_worth")):
            c = Card(tr(f"card_{key}"))
            c.setObjectName("card")
            self.cards[key] = c
            grid.addWidget(c, 0, i)
        self.converted = QLabel("")
        self.converted.setObjectName("muted")
        self.converted.setWordWrap(True)
        grid.addWidget(self.converted, 1, 0, 1, 5)
        self.body.addWidget(self.cards_box)

        charts = QHBoxLayout()
        self.trend_view = QChartView()
        self.trend_view.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.trend_view.setMinimumHeight(300)
        self.cat_view = QChartView()
        self.cat_view.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.cat_view.setMinimumHeight(300)
        charts.addWidget(self.trend_view, 3)
        charts.addWidget(self.cat_view, 2)
        self.body.addLayout(charts)

        lists = QHBoxLayout()
        self.budget_box = QFrame()
        self.budget_box.setObjectName("card")
        self.budget_lay = QVBoxLayout(self.budget_box)
        self.renew_box = QFrame()
        self.renew_box.setObjectName("card")
        self.renew_lay = QVBoxLayout(self.renew_box)
        lists.addWidget(self.budget_box, 1)
        lists.addWidget(self.renew_box, 1)
        self.body.addLayout(lists)
        self.body.addStretch(1)
        self.trend_months: list[str] = []

        self.currency.currentIndexChanged.connect(self.refresh)
        self.period.currentIndexChanged.connect(self.refresh)

    # ------------------------------------------------------------------
    def range(self) -> tuple[str | None, str | None]:
        key = self.period.currentData()
        t = date.today()
        if key == "this_month":
            s, e = period_range("monthly", t)
        elif key == "last_month":
            s, e = period_range("monthly", add_months(t.replace(day=1), -1))
        elif key == "this_year":
            s, e = period_range("yearly", t)
        else:
            return None, None
        return s.isoformat(), e.isoformat()

    def _fill_currencies(self, summary: dict) -> None:
        cur = self.currency.currentData() or self.ledger.get_setting("base_currency")
        codes = sorted(set(summary) | {self.ledger.get_setting("base_currency")})
        self.currency.blockSignals(True)
        self.currency.clear()
        for c in codes:
            self.currency.addItem(c, c)
        idx = self.currency.findData(cur)
        self.currency.setCurrentIndex(idx if idx >= 0 else 0)
        self.currency.blockSignals(False)

    def refresh(self) -> None:
        widgets = set(self.ledger.get_setting("dashboard_widgets") or WIDGETS)
        s, e = self.range()
        ok, summary = ui.guarded(self, self.ledger.summary, s, e)
        if not ok:
            return
        cur_sum = summary["currencies"]
        self._fill_currencies(cur_sum)
        code = self.currency.currentData()
        vals = cur_sum.get(code, {k: 0 for k in ("balance", "income", "expense", "net",
                                                   "net_worth")})
        dec = self.ledger.decimals(code)
        for k, card in self.cards.items():
            card.value.setText(format_amount(vals[k], dec, code=code))
            card.value.setObjectName("neg" if vals[k] < 0 and k in ("net", "balance",
                                                                    "net_worth")
                                     else "cardValue")
            card.value.setStyleSheet("")
            card.value.style().unpolish(card.value)
            card.value.style().polish(card.value)
            card.setVisible("cards" in widgets and (k != "net_worth" or "net_worth" in widgets))
        self.cards_box.setVisible("cards" in widgets or "net_worth" in widgets)
        for k, card in self.cards.items():
            if k == "net_worth":
                card.setVisible("net_worth" in widgets)
            else:
                card.setVisible("cards" in widgets)
        self._converted(summary, s, e, "net_worth" in widgets)
        self.trend_view.setVisible("trend_chart" in widgets)
        self.cat_view.setVisible("category_chart" in widgets)
        self.budget_box.setVisible("budgets" in widgets)
        self.renew_box.setVisible("renewals" in widgets)
        if "trend_chart" in widgets:
            self._trend(code)
        if "category_chart" in widgets:
            self._categories(code, s, e)
        if "budgets" in widgets:
            self._budgets()
        if "renewals" in widgets:
            self._renewals()

    def _converted(self, summary, s, e, show):
        codes = list(summary["currencies"])
        base = self.ledger.get_setting("base_currency")
        if not show or len(codes) < 2 and (not codes or codes[0] == base):
            self.converted.setText("")
            return
        res = self.ledger.converted_summary(base, "net_worth", s, e)
        text = tr("converted_total", base=base,
                  total=self.ledger.fmt(res["total"], base))
        if res["rates"]:
            text += "  " + tr("converted_rates", rates=", ".join(
                f"{c}→{base} {v['rate'][:10]} ({v['as_of']})" for c, v in res["rates"].items()))
        if res["missing"]:
            text += "  " + tr("converted_missing", codes=", ".join(res["missing"]))
        self.converted.setText(text)

    def _chart(self) -> QChart:
        ch = QChart()
        theme = self.ledger.get_setting("theme")
        ch.setTheme(QChart.ChartTheme.ChartThemeDark if theme == "dark"
                    else QChart.ChartTheme.ChartThemeLight)
        ch.setAnimationOptions(QChart.AnimationOption.SeriesAnimations)
        ch.setBackgroundBrush(QColor(colors(theme)["panel"]))
        return ch

    def _trend(self, code: str) -> None:
        t = date.today().replace(day=1)
        months = [add_months(t, -i) for i in range(11, -1, -1)]
        start = months[0].isoformat()
        end = (add_months(t, 1) - timedelta(days=1)).isoformat()
        rows = self.ledger.conn.execute(
            "SELECT substr(date,1,7) m, kind, SUM(amount_minor) s FROM transactions WHERE "
            "currency=? AND date>=? AND date<=? AND kind IN ('income','expense') "
            "GROUP BY m, kind", (code, start, end)).fetchall()
        data = {(r["m"], r["kind"]): r["s"] for r in rows}
        dec = self.ledger.decimals(code)
        inc = QBarSet(tr("col_income"))
        exp = QBarSet(tr("col_expense"))
        inc.setColor(QColor("#16a34a"))
        exp.setColor(QColor("#dc2626"))
        self.trend_months = [m.strftime("%Y-%m") for m in months]
        mx = 0.0
        for m in self.trend_months:
            a = float(to_decimal(data.get((m, "income"), 0), dec))
            b = float(to_decimal(data.get((m, "expense"), 0), dec))
            inc.append(a)
            exp.append(b)
            mx = max(mx, a, b)
        series = QBarSeries()
        series.append(inc)
        series.append(exp)
        series.hovered.connect(self._bar_hover)
        series.clicked.connect(self._bar_click)
        ch = self._chart()
        ch.addSeries(series)
        ch.setTitle(tr("chart_trend", currency=code))
        ax = QBarCategoryAxis()
        ax.append([m[2:] for m in self.trend_months])
        ay = QValueAxis()
        ay.setRange(0, mx * 1.1 if mx else 1)
        ay.setLabelFormat("%.0f")
        ch.addAxis(ax, Qt.AlignmentFlag.AlignBottom)
        ch.addAxis(ay, Qt.AlignmentFlag.AlignLeft)
        series.attachAxis(ax)
        series.attachAxis(ay)
        ch.legend().setAlignment(Qt.AlignmentFlag.AlignBottom)
        self._trend_code = code
        self.trend_view.setChart(ch)

    def _bar_hover(self, status: bool, index: int, barset: QBarSet) -> None:
        if status:
            code = self._trend_code
            QToolTip.showText(QCursor.pos(), tr("chart_bar_tip", label=barset.label(),
                                                month=self.trend_months[index],
                                                value=f"{barset.at(index):,.2f} {code}"))
        else:
            QToolTip.hideText()

    def _bar_click(self, index: int, barset: QBarSet) -> None:
        m = self.trend_months[index]
        y, mo = int(m[:4]), int(m[5:])
        s, e = period_range("monthly", date(y, mo, 1))
        kind = "income" if barset.label() == tr("col_income") else "expense"
        self.main.show_transactions_for(kind=kind, date_from=s.isoformat(),
                                        date_to=e.isoformat(), currency=self._trend_code)

    def _categories(self, code, s, e) -> None:
        sql = ("SELECT t.category_id cid, COALESCE(c.name, ?) n, SUM(t.amount_minor) v "
               "FROM transactions t LEFT JOIN categories c ON c.id=t.category_id "
               "WHERE t.kind='expense' AND t.currency=?")
        args = [tr("uncategorized"), code]
        if s:
            sql += " AND t.date>=? AND t.date<=?"
            args += [s, e]
        sql += " GROUP BY t.category_id ORDER BY v DESC"
        rows = self.ledger.conn.execute(sql, args).fetchall()
        dec = self.ledger.decimals(code)
        series = QPieSeries()
        series.setHoleSize(0.35)
        self._slice_meta = {}
        for r in rows:
            sl = series.append(r["n"], float(to_decimal(r["v"], dec)))
            self._slice_meta[id(sl)] = (r["cid"], format_amount(r["v"], dec, code=code))
            sl.hovered.connect(lambda st, sl=sl: self._slice_hover(sl, st))
            sl.clicked.connect(lambda sl=sl: self._slice_click(sl))
        ch = self._chart()
        ch.addSeries(series)
        ch.setTitle(tr("chart_categories", currency=code) if rows else
                    tr("chart_no_expenses"))
        ch.legend().setAlignment(Qt.AlignmentFlag.AlignRight)
        self._cat_range = (s, e, code)
        self.cat_view.setChart(ch)

    def _slice_hover(self, sl, state: bool) -> None:
        sl.setExploded(state)
        sl.setLabelVisible(state)
        if state:
            meta = self._slice_meta.get(id(sl), (None, ""))
            sl.setLabel(f"{sl.label().split('  ')[0]}  {meta[1]} ({sl.percentage() * 100:.1f}%)")
        else:
            sl.setLabel(sl.label().split("  ")[0])

    def _slice_click(self, sl) -> None:
        cid = self._slice_meta.get(id(sl), (None,))[0]
        s, e, code = self._cat_range
        self.main.show_transactions_for(kind="expense", category_id=cid, date_from=s,
                                        date_to=e, currency=code)

    def _clear(self, lay) -> None:
        while lay.count():
            it = lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

    def _budgets(self) -> None:
        self._clear(self.budget_lay)
        t = QLabel(tr("dash_budgets"))
        t.setObjectName("cardTitle")
        self.budget_lay.addWidget(t)
        items = self.ledger.budget_status()
        if not items:
            self.budget_lay.addWidget(QLabel(tr("dash_no_budgets")))
        for b in items:
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            h.addWidget(QLabel(b["name"]), 2)
            pb = QProgressBar()
            pb.setRange(0, 100)
            pb.setValue(min(100, b["used_percent"]))
            pb.setFormat(f"{b['used_percent']}%")
            pb.setProperty("status", b["status"])
            h.addWidget(pb, 3)
            h.addWidget(QLabel(f"{self.ledger.fmt(b['spent'], b['currency'])} / "
                               f"{self.ledger.fmt(b['amount'], b['currency'])}"), 2)
            self.budget_lay.addWidget(row)
        self.budget_lay.addStretch(1)

    def _renewals(self) -> None:
        self._clear(self.renew_lay)
        t = QLabel(tr("dash_renewals"))
        t.setObjectName("cardTitle")
        self.renew_lay.addWidget(t)
        items = self.ledger.upcoming_renewals(30)
        if not items:
            self.renew_lay.addWidget(QLabel(tr("dash_no_renewals")))
        for r in items:
            when = tr("days_overdue", days=-r["days_left"]) if r["days_left"] < 0 else \
                tr("days_left", days=r["days_left"])
            lbl = QLabel(f"{r['next_renewal']}  {r['name']}  "
                         f"{self.ledger.fmt(r['amount_minor'], r['currency'])}  ({when})")
            if r["due"]:
                lbl.setObjectName("neg")
            self.renew_lay.addWidget(lbl)
        self.renew_lay.addStretch(1)

    def customize(self) -> QDialog:
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("btn_customize"))
        lay = QVBoxLayout(dlg)
        current = set(self.ledger.get_setting("dashboard_widgets") or WIDGETS)
        boxes = {}
        for w in WIDGETS:
            cb = QCheckBox(tr(f"widget_{w}"))
            cb.setChecked(w in current)
            boxes[w] = cb
            lay.addWidget(cb)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                              QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Save).setText(tr("btn_save"))
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("btn_cancel"))
        lay.addWidget(bb)

        def save():
            chosen = [w for w, cb in boxes.items() if cb.isChecked()]
            ok, _ = ui.guarded(self, self.ledger.set_setting, "dashboard_widgets", chosen)
            if ok:
                dlg.accept()
                self.refresh()
        bb.accepted.connect(save)
        bb.rejected.connect(dlg.reject)
        dlg.boxes = boxes
        dlg.open()
        self.main.last_dialog = dlg
        return dlg
