from datetime import date
from decimal import Decimal

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from financeguru.models.stock import Stock
from financeguru.money import ZERO
from financeguru.prices import (
    FETCH_FAILED_HINT, PriceFetcher, Quote, cancel_fetcher, load_rates,
    no_rate_reason, stop_fetcher, to_usd,
)
from financeguru.repositories import snapshots as snapshot_repo
from financeguru.repositories import stocks as stock_repo
from financeguru.views._table import (
    center, money, repopulating, right, selected_record, setup_record_table,
)
from financeguru.views.context_menu import attach_row_menu
from financeguru.views.stock_dialog import StockDialog

_PLACEHOLDER = "—"
_GREEN = QColor("#2d9e2d")
_RED = QColor("#c0392b")


class StocksView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._stocks: list[Stock] = []
        # Dollar prices fetched this session. A position missing from here falls
        # back to its stored last_price, labelled with the date it was fetched.
        self._prices: dict[str, Decimal] = {}
        # {ticker: why it has no price}, from the last refresh.
        self._price_problems: dict[str, str] = {}
        self._fetcher: PriceFetcher | None = None

        layout = QVBoxLayout(self)

        btn_bar = QHBoxLayout()
        self._btn_add = QPushButton("Add Position")
        self._btn_edit = QPushButton("Edit")
        self._btn_delete = QPushButton("Delete")
        self._btn_refresh = QPushButton("Refresh Prices")
        for btn in (self._btn_edit, self._btn_delete):
            btn.setEnabled(False)
        btn_bar.addWidget(self._btn_add)
        btn_bar.addWidget(self._btn_edit)
        btn_bar.addWidget(self._btn_delete)
        btn_bar.addStretch()
        btn_bar.addWidget(self._btn_refresh)
        layout.addLayout(btn_bar)

        self._table = QTableWidget(0, 9)
        self._table.setHorizontalHeaderLabels([
            "Ticker", "Shares", "Avg Cost", "Cost Basis",
            "Current Price", "Market Value", "Gain/Loss $", "Gain/Loss %", "Notes",
        ])
        self._table.horizontalHeader().setSectionResizeMode(8, QHeaderView.ResizeMode.Stretch)
        setup_record_table(self._table)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self._table.setSortingEnabled(True)
        layout.addWidget(self._table)

        self._footer = QLabel()
        self._footer.setAlignment(Qt.AlignmentFlag.AlignRight)
        # The notes under the totals list tickers; unwrapped, a long list would
        # set the window's minimum width.
        self._footer.setWordWrap(True)
        layout.addWidget(self._footer)

        self._btn_add.clicked.connect(self._on_add)
        self._btn_edit.clicked.connect(self._on_edit)
        self._btn_delete.clicked.connect(self._on_delete)
        self._btn_refresh.clicked.connect(self._on_refresh)
        self._table.itemSelectionChanged.connect(self._on_selection_changed)
        self._table.doubleClicked.connect(self._on_edit)

        attach_row_menu(self._table, [
            ("Add Position", self._on_add, False),
            None,
            ("Edit", self._on_edit, True),
            ("Delete", self._on_delete, True),
            None,
            ("Refresh Prices", self._on_refresh, False),
        ])

        self._refresh()

    def refresh(self) -> None:
        # Public hook MainWindow calls after a DB restore / on tab switch.
        self._refresh()

    def _refresh(self) -> None:
        self._stocks = stock_repo.get_all()
        with repopulating(self._table):
            self._fill_table()
        self._update_footer()

    def _current_price(self, stock: Stock) -> Decimal | None:
        """This session's price if there is one, else the stored one."""
        return self._prices.get(stock.ticker, stock.last_price)

    def _fill_table(self) -> None:
        self._table.setRowCount(len(self._stocks))
        for row, stock in enumerate(self._stocks):
            cost_basis = stock.shares * stock.purchase_price
            current = self._current_price(stock)

            shares_str = f"{stock.shares:,.4f}".rstrip("0").rstrip(".")
            ticker_item = center(stock.ticker)
            ticker_item.setData(Qt.ItemDataRole.UserRole, stock)
            self._table.setItem(row, 0, ticker_item)
            self._table.setItem(row, 1, right(shares_str, float(stock.shares)))
            self._table.setItem(row, 2, right(money(stock.purchase_price), float(stock.purchase_price)))
            self._table.setItem(row, 3, right(money(cost_basis), float(cost_basis)))

            if current is not None:
                market_value = stock.shares * current
                gain = market_value - cost_basis
                gain_pct = (gain / cost_basis * 100) if cost_basis else 0.0
                color = _GREEN if gain >= 0 else _RED

                price_item = right(money(current), float(current))
                if stock.ticker not in self._prices:
                    price_item.setToolTip(
                        f"Saved price as of {stock.last_price_date or 'an earlier refresh'}"
                    )
                mv_item = right(money(market_value), float(market_value))
                gain_item = right(f"${gain:+,.2f}", float(gain))
                pct_item = right(f"{gain_pct:+.2f}%", float(gain_pct))
                for item in (gain_item, pct_item):
                    item.setForeground(color)

                self._table.setItem(row, 4, price_item)
                self._table.setItem(row, 5, mv_item)
                self._table.setItem(row, 6, gain_item)
                self._table.setItem(row, 7, pct_item)
            else:
                # Give the placeholder a sort_key too so the column stays
                # uniformly SortableItem — otherwise comparing a placeholder
                # against a real numeric item falls back to text order.
                reason = self._price_problems.get(stock.ticker, "not fetched yet")
                for col in range(4, 8):
                    item = center(_PLACEHOLDER, float("-inf"))
                    item.setToolTip(f"No price: {reason}")
                    self._table.setItem(row, col, item)

            self._table.setItem(row, 8, QTableWidgetItem(stock.notes or ""))

    def _update_footer(self) -> None:
        total_cost = sum((s.shares * s.purchase_price for s in self._stocks), ZERO)
        # Gain/loss only means something over positions with both a cost and a
        # value; counting an unpriced one's cost would show it as a total loss.
        priced_cost = ZERO
        market = ZERO
        unpriced: dict[str, None] = {}  # ordered, and one entry per ticker
        stale: dict[str, str] = {}
        for stock in self._stocks:
            price = self._current_price(stock)
            if price is None:
                unpriced[stock.ticker] = None
                continue
            priced_cost += stock.shares * stock.purchase_price
            market += stock.shares * price
            if stock.ticker not in self._prices:
                stale[stock.ticker] = stock.last_price_date or ""

        parts = [f"Cost basis: {money(total_cost)}"]
        if market:
            gain = market - priced_cost
            pct = (gain / priced_cost * 100) if priced_cost else 0.0
            parts.append(f"Market value: {money(market)}")
            parts.append(f"Total gain/loss: ${gain:+,.2f} ({pct:+.2f}%)")
        lines = ["   |   ".join(parts)]
        if unpriced and market:
            lines.append("Market value and gain/loss leave out positions with no price: " + ", ".join(unpriced))
        for ticker in unpriced:
            if ticker in self._price_problems:
                lines.append(f"{ticker}: {self._price_problems[ticker]}")
        if stale:
            dates = sorted(d for d in stale.values() if d)
            as_of = "an earlier refresh"
            if dates:
                as_of = dates[0] if dates[0] == dates[-1] else f"{dates[0]} to {dates[-1]}"
            lines.append(f"Saved prices as of {as_of}: " + ", ".join(stale))
        self._footer.setText("\n".join(lines))

    def _selected_stock(self) -> Stock | None:
        return selected_record(self._table)

    def _on_selection_changed(self) -> None:
        enabled = bool(self._table.selectedItems())
        for btn in (self._btn_edit, self._btn_delete):
            btn.setEnabled(enabled)

    def _on_add(self) -> None:
        dialog = StockDialog(self)
        if dialog.exec():
            stock_repo.add(dialog.stock())
            self._refresh()
        dialog.deleteLater()  # parented to this view, so it would outlive its use

    def _on_edit(self) -> None:
        stock = self._selected_stock()
        if stock is None:
            return
        dialog = StockDialog(self, stock)
        if dialog.exec():
            stock_repo.update(dialog.stock())
            self._refresh()
        dialog.deleteLater()

    def _on_delete(self) -> None:
        stock = self._selected_stock()
        if stock is None:
            return
        answer = QMessageBox.question(
            self, "Delete Position",
            f"Delete {stock.ticker} position ({stock.shares} shares)?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            stock_repo.delete(stock.id)
            self._refresh()

    def _on_refresh(self) -> None:
        # The toolbar button is disabled while a fetch is in flight, but the
        # row context menu's "Refresh Prices" entry has no such guard and can
        # still invoke this handler — without this check it would tear down
        # self._fetcher (a QThread that isRunning()) via deleteLater() below,
        # which is exactly the "QThread destroyed while still running" crash
        # stop_fetcher() elsewhere in the app is built to avoid.
        if self._fetcher is not None and self._fetcher.isRunning():
            return
        if not self._stocks:
            return
        tickers = list({s.ticker for s in self._stocks})
        self._btn_refresh.setEnabled(False)
        self._btn_refresh.setText("Fetching…")
        # The previous fetcher (guaranteed finished — the button is re-enabled
        # only on finish) stays parented to this view; free it so repeated
        # refreshes don't pile up dead QThread children.
        if self._fetcher is not None:
            self._fetcher.deleteLater()
        fetcher = PriceFetcher(tickers, self)
        self._fetcher = fetcher
        fetcher.prices_ready.connect(self._on_prices_ready)
        fetcher.fetch_error.connect(self._on_fetch_error)
        fetcher.partial_error.connect(self._on_partial_error)
        fetcher.finished.connect(self._restore_refresh_button)
        fetcher.start()

    def _restore_refresh_button(self) -> None:
        self._btn_refresh.setEnabled(True)
        self._btn_refresh.setText("Refresh Prices")

    def cancel_threads(self) -> None:
        # Called by MainWindow.closeEvent on every view before stop_threads(),
        # so several fetchers wind down together rather than one by one.
        cancel_fetcher(self._fetcher)

    def stop_threads(self) -> None:
        # Called by MainWindow.closeEvent on quit. This view is nested in a
        # QTabWidget and never receives its own close event, so cleanup can't
        # live in closeEvent — the parent window drives it.
        stop_fetcher(self._fetcher)

    def _on_prices_ready(self, quotes: dict[str, Quote | None]) -> None:
        # Converted here rather than in the fetcher because the rates come from
        # the database, which stays on the GUI thread.
        rates = load_rates()
        fetched: dict[str, Decimal] = {}
        unconvertible: list[str] = []
        self._price_problems = {}
        for ticker, quote in quotes.items():
            if quote is None:
                # Keep whatever price was already showing.
                self._price_problems[ticker] = "Yahoo Finance returned no price"
                continue
            price = to_usd(quote.price, quote.currency, rates)
            if price is None:
                unconvertible.append(ticker)
                self._price_problems[ticker] = no_rate_reason(quote.currency)
            else:
                fetched[ticker] = price
        self._prices.update(fetched)
        for ticker in unconvertible:
            self._prices.pop(ticker, None)
        # Persist the fetched prices and fold them into today's net-worth
        # snapshot. Runs once per completed fetch (this signal fires after all
        # tickers finish); failed tickers keep their previously stored price.
        if fetched or unconvertible:
            stock_repo.clear_last_prices(unconvertible)
            stock_repo.set_last_prices(fetched, date.today().isoformat())
            snapshot_repo.capture()
        self._refresh()
        self._btn_refresh.setEnabled(True)
        self._btn_refresh.setText("Refresh Prices")

    def _on_fetch_error(self, message: str) -> None:
        self._btn_refresh.setEnabled(True)
        self._btn_refresh.setText("Refresh Prices")
        QMessageBox.warning(self, "Price Fetch Failed", f"Could not fetch prices:\n{message}")

    def _on_partial_error(self, tickers: list) -> None:
        QMessageBox.warning(
            self,
            "Some Prices Unavailable",
            "Could not fetch a price for: "
            + ", ".join(tickers)
            + f".\n\n{FETCH_FAILED_HINT}",
        )
