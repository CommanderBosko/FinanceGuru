"""MainWindow behaviour that isn't about the month selector or the icon."""

from decimal import Decimal

import pytest
from PySide6.QtWidgets import QFileDialog, QMessageBox

from financeguru import db
from financeguru.models.bill import Bill
from financeguru.models.debt import Debt
from financeguru.rates import RatesFetcher
from financeguru.repositories import bills, debts, snapshots
from financeguru.views.main_window import MainWindow


@pytest.fixture
def window(qapp, monkeypatch):
    # No network from tests: the converter fetches rates on construction.
    monkeypatch.setattr(RatesFetcher, "start", lambda self: None)
    window = MainWindow()
    yield window
    window.close()
    window.deleteLater()


def test_opening_charts_brings_todays_net_worth_up_to_date(window):
    debts.add(Debt(id=0, name="Loan", balance=Decimal("20000"), interest_rate=Decimal("5"),
                   minimum_payment=Decimal("100"), notes=None))
    window._tabs.setCurrentWidget(window._charts)
    assert snapshots.get_all()[-1].net_worth == Decimal("-20000")


def test_close_cancels_every_fetch_before_waiting_on_any(window, monkeypatch):
    calls = []
    for name in ("_stock_tips", "_charts"):
        view = getattr(window, name)
        monkeypatch.setattr(view, "cancel_threads", lambda: calls.append("cancel"), raising=False)
        monkeypatch.setattr(
            view, "stop_threads",
            lambda: calls.append(("stop", window.isVisible())), raising=False,
        )
    window.show()
    window.close()
    assert calls == ["cancel", "cancel", ("stop", False), ("stop", False)]


def test_a_rejected_restore_says_nothing_changed(window, monkeypatch, tmp_path):
    bills.add(Bill(name="Power", amount=Decimal("80"), due_day=1))
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"not a database" * 500)
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(junk), ""))
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: shown.append(a[2]))

    window._restore_database()

    assert "has not been changed" in shown[0]
    assert [b.name for b in bills.get_all()] == ["Power"]


def test_a_restore_says_where_the_old_data_went(window, monkeypatch, tmp_path):
    backup = tmp_path / "b.db"
    db.backup_database(backup)
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(backup), ""))
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: shown.append(a[2]))

    window._restore_database()

    assert "pre-restore" in shown[0]
