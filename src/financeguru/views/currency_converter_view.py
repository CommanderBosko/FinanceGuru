import sys
import traceback
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from PySide6.QtWidgets import (
    QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel,
    QPushButton, QVBoxLayout, QWidget,
)

from financeguru.currencies import (
    CURRENCIES, DEFAULT_FROM, DEFAULT_TO, PIVOT_BASE, ZERO_DECIMAL_CURRENCIES,
)
from financeguru.models.currency_rates import CurrencyRates
from financeguru.money import cents
from financeguru.rates import RatesFetcher, cancel_fetcher, stop_fetcher
from financeguru.repositories import currency_rates as rates_repo
from financeguru.repositories import preferences as prefs_repo

_PREF_FROM = "currency_converter.from"
_PREF_TO = "currency_converter.to"
_PREF_AMOUNT = "currency_converter.amount"

_DEFAULT_AMOUNT = Decimal("100.00")


def _format_rate(rate: Decimal) -> str:
    """Four decimals, or four significant digits for a rate below 0.1.

    A fixed four decimals turned e.g. rupiah to pounds (0.0000454) into 0.0000.
    """
    places = 4 if rate >= Decimal("0.1") else 3 - rate.adjusted()
    return f"{rate:.{places}f}"


class CurrencyConverterView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._rates: dict[str, Decimal] = {}
        self._rates_date: str = ""
        self._fetcher: RatesFetcher | None = None
        # Outcome of the latest fetch, kept apart from the label it is shown in:
        # refresh() re-renders the label on every visit to this tab, which must
        # not lose the fact that the launch-time fetch failed.
        self._fetching = False
        self._fetch_error: str | None = None

        layout = QVBoxLayout(self)

        form = QHBoxLayout()
        self._amount = QDoubleSpinBox()
        self._amount.setRange(0.0, 999_999_999.99)
        self._amount.setDecimals(2)
        self._amount.setMinimumWidth(140)

        self._from_combo = QComboBox()
        self._to_combo = QComboBox()
        for combo in (self._from_combo, self._to_combo):
            for code, name in CURRENCIES:
                combo.addItem(name, code)

        self._swap_btn = QPushButton("⇄")
        self._swap_btn.setToolTip("Swap currencies")
        self._swap_btn.setFixedWidth(36)

        form.addWidget(QLabel("Amount"))
        form.addWidget(self._amount)
        form.addWidget(QLabel("From"))
        form.addWidget(self._from_combo, 1)
        form.addWidget(self._swap_btn)
        form.addWidget(QLabel("To"))
        form.addWidget(self._to_combo, 1)
        layout.addLayout(form)

        self._result = QLabel("—")
        result_font = self._result.font()
        result_font.setPointSize(result_font.pointSize() + 6)
        result_font.setBold(True)
        self._result.setFont(result_font)
        layout.addWidget(self._result)

        self._rate_label = QLabel("")
        self._rate_label.setStyleSheet("color: gray;")
        layout.addWidget(self._rate_label)

        status_bar = QHBoxLayout()
        self._status = QLabel("")
        self._status.setStyleSheet("color: gray;")
        self._refresh_btn = QPushButton("Refresh Rates")
        status_bar.addWidget(self._status, 1)
        status_bar.addWidget(self._refresh_btn)
        layout.addLayout(status_bar)

        layout.addStretch()

        # Populate from saved state and the on-disk rate cache before wiring
        # any signals, so restoring a preference doesn't immediately re-save
        # itself or recompute against an empty rate table.
        self._load_preferences()
        self._load_cached_rates()
        self._render_status()
        self._recompute()

        self._amount.valueChanged.connect(self._on_input_changed)
        self._from_combo.currentIndexChanged.connect(self._on_input_changed)
        self._to_combo.currentIndexChanged.connect(self._on_input_changed)
        self._swap_btn.clicked.connect(self._on_swap)
        self._refresh_btn.clicked.connect(lambda: self._fetch_rates(force=True))

        self._fetch_rates(force=False)

    # ---- preferences / cache ----

    def _load_preferences(self) -> None:
        # Block signals while loading: refresh() calls this with the widgets'
        # signals already connected, and without this, setting the From combo
        # fires _on_input_changed -> _save_preferences() before the To combo
        # and amount are updated -- persisting their still-stale values and
        # clobbering the very preferences this is meant to load.
        widgets = (self._from_combo, self._to_combo, self._amount)
        for widget in widgets:
            widget.blockSignals(True)
        try:
            self._set_combo_code(self._from_combo, prefs_repo.get(_PREF_FROM, DEFAULT_FROM), DEFAULT_FROM)
            self._set_combo_code(self._to_combo, prefs_repo.get(_PREF_TO, DEFAULT_TO), DEFAULT_TO)
            amount_str = prefs_repo.get(_PREF_AMOUNT)
            try:
                amount = Decimal(amount_str) if amount_str else _DEFAULT_AMOUNT
            except Exception:
                amount = _DEFAULT_AMOUNT
            self._amount.setValue(float(amount))
        finally:
            for widget in widgets:
                widget.blockSignals(False)

    @staticmethod
    def _set_combo_code(combo: QComboBox, code: str | None, default_code: str) -> None:
        # A stored code can miss (key never written) or simply no longer match
        # any entry (CURRENCIES edited since, or a hand-edited/corrupted row);
        # either way fall back to the caller's actual default, not whatever
        # happens to sit at index 0 (alphabetically "Baht (Thailand)").
        index = combo.findData(code) if code else -1
        if index < 0:
            index = combo.findData(default_code)
        combo.setCurrentIndex(index if index >= 0 else 0)

    def _save_preferences(self) -> None:
        from_code = self._from_combo.currentData()
        to_code = self._to_combo.currentData()
        if from_code is None or to_code is None:
            return  # combo not yet populated/selected; nothing sensible to persist
        prefs_repo.set_many({
            _PREF_FROM: from_code,
            _PREF_TO: to_code,
            _PREF_AMOUNT: str(cents(self._amount.value())),
        })

    def _load_cached_rates(self) -> None:
        cached = rates_repo.get_cached(PIVOT_BASE)
        if cached is not None:
            self._rates = cached.rates
            self._rates_date = cached.fetched_at

    # ---- fetch ----

    def _render_status(self) -> None:
        if self._fetching:
            text = "Fetching latest rates…"
        elif self._fetch_error is None:
            text = f"Rates as of {self._rates_date}" if self._rates else ""
        elif self._rates:
            text = f"Offline — showing rates as of {self._rates_date}"
        else:
            text = self._fetch_error
        self._status.setText(text)
        self._refresh_btn.setEnabled(not self._fetching)

    def _fetch_rates(self, force: bool) -> None:
        if self._fetcher is not None and self._fetcher.isRunning():
            return
        # Frankfurter publishes once a day; skip the network round-trip if
        # today's rates are already cached, unless the user explicitly asked.
        if not force and self._rates_date == date.today().isoformat():
            return
        if self._fetcher is not None:
            self._fetcher.deleteLater()
        self._fetching = True
        self._render_status()
        fetcher = RatesFetcher(PIVOT_BASE, self)
        self._fetcher = fetcher
        fetcher.rates_ready.connect(self._on_rates_ready)
        fetcher.fetch_error.connect(self._on_fetch_error)
        fetcher.start()

    def _on_rates_ready(self, rates: dict, rate_date: str) -> None:
        # The state (and with it the Refresh button) changes here rather than on
        # the fetcher's `finished` signal, so it follows the outcome we actually
        # handle, not a second QThread-level signal that success/error implies.
        self._fetching = False
        self._fetch_error = None
        self._rates = rates
        self._rates_date = rate_date or date.today().isoformat()
        try:
            rates_repo.save(CurrencyRates(PIVOT_BASE, self._rates, self._rates_date))
        except Exception:
            # Best-effort cache write: a fetch that succeeded should still
            # update the UI even if persisting it (disk full, locked file on
            # these multi-user machines) fails.
            traceback.print_exc(file=sys.stderr)
        self._render_status()
        self._recompute()

    def _on_fetch_error(self, message: str) -> None:
        self._fetching = False
        self._fetch_error = message
        self._render_status()
        self._recompute()

    # ---- conversion ----

    def _on_input_changed(self) -> None:
        self._save_preferences()
        self._recompute()

    def _on_swap(self) -> None:
        from_index = self._from_combo.currentIndex()
        to_index = self._to_combo.currentIndex()
        # Block signals for both index changes so swapping fires exactly one
        # save+recompute cycle instead of two (one per combo, transiently with
        # from==to in between).
        self._from_combo.blockSignals(True)
        self._to_combo.blockSignals(True)
        self._from_combo.setCurrentIndex(to_index)
        self._to_combo.setCurrentIndex(from_index)
        self._from_combo.blockSignals(False)
        self._to_combo.blockSignals(False)
        self._on_input_changed()

    def _recompute(self) -> None:
        from_code = self._from_combo.currentData()
        to_code = self._to_combo.currentData()
        missing = [c for c in dict.fromkeys((from_code, to_code)) if c not in self._rates]
        if missing:
            self._result.setText("—")
            # With no table at all the status line already says why.
            self._rate_label.setText(
                f"No rate published for {' or '.join(missing)}" if self._rates else ""
            )
            return
        try:
            rate = self._rates[to_code] / self._rates[from_code]
            raw = Decimal(str(self._amount.value())) * rate
            if to_code in ZERO_DECIMAL_CURRENCIES:
                converted = raw.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                result = f"{converted:,.0f} {to_code}"
            else:
                result = f"{cents(raw):,.2f} {to_code}"
        except ArithmeticError:
            # A finite but absurd rate overflows Decimal's precision. This runs
            # while the main window is being built, so it must not raise.
            self._result.setText("—")
            self._rate_label.setText(f"No usable rate from {from_code} to {to_code}")
            return
        self._result.setText(result)
        self._rate_label.setText(f"1 {from_code} = {_format_rate(rate)} {to_code}")

    # ---- MainWindow contract ----

    def refresh(self) -> None:
        # DB-local only, matching the Stocks/Stock Tips convention (network
        # fetch is triggered by construction and the explicit Refresh Rates
        # button, not by refresh()) — and reloads preferences too, so a DB
        # restore's from/to/amount actually take effect instead of leaving
        # this tab showing pre-restore selections against post-restore data.
        self._load_preferences()
        self._load_cached_rates()
        self._render_status()
        self._recompute()

    def cancel_threads(self) -> None:
        # Called by MainWindow.closeEvent on every view before it waits on any.
        cancel_fetcher(self._fetcher)

    def stop_threads(self) -> None:
        # Called by MainWindow.closeEvent on quit; this view is nested in a
        # QTabWidget and never receives its own close event.
        stop_fetcher(self._fetcher)
