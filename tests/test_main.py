"""Startup, shutdown and crash handling in main.py.

The event loop and QMessageBox.exec are stubbed: these tests are about what
main() does around them. Database failures are simulated by stubbing the call
that would raise, never by damaging a database file.
"""

import sqlite3
import sys
import threading
from decimal import Decimal

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

import financeguru.db as db
import financeguru.main as app_main
from financeguru.models.debt import Debt
from financeguru.rates import RatesFetcher
from financeguru.repositories import debts, snapshots


@pytest.fixture
def boxes(monkeypatch):
    """Texts of every message box shown, in order."""
    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "exec", lambda self: shown.append(self.text()))
    return shown


@pytest.fixture
def run_main(qapp, temp_db, monkeypatch):
    """Call main() with the event loop and the network stubbed."""
    monkeypatch.setattr(RatesFetcher, "start", lambda self: None)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)  # put back afterwards
    monkeypatch.setattr(sys, "argv", ["financeguru"])

    def run(during_loop=lambda: None):
        monkeypatch.setattr(app_main, "_run_event_loop", lambda app: during_loop() or 0)
        try:
            return app_main.main()
        finally:
            for widget in QApplication.topLevelWidgets():
                widget.close()
                widget.deleteLater()
            qapp.processEvents()

    return run


def _must_not_start():
    pytest.fail("the event loop must not start")


def _raise(exc):
    raise exc


def test_net_worth_is_captured_again_on_exit(run_main):
    def add_a_debt_mid_session():
        debts.add(Debt(id=0, name="Car", balance=Decimal("20000"),
                       interest_rate=Decimal("5"), minimum_payment=Decimal("300"), notes=None))

    assert run_main(add_a_debt_mid_session) == 0
    assert [float(s.net_worth) for s in snapshots.get_all()] == [-20000.0]


def test_a_failed_exit_capture_does_not_change_the_exit_code(run_main, monkeypatch):
    calls = []

    def capture():
        calls.append(True)
        raise RuntimeError("disk full")

    monkeypatch.setattr(snapshots, "capture", capture)
    assert run_main() == 0
    assert len(calls) == 2  # launch and exit


def test_an_unreadable_database_is_explained_instead_of_failing_silently(run_main, boxes, monkeypatch):
    monkeypatch.setattr(db, "init_db", lambda: _raise(sqlite3.DatabaseError("file is not a database")))
    assert run_main(_must_not_start) != 0
    assert len(boxes) == 1
    assert "file is not a database" in boxes[0]
    assert str(db.DB_PATH) in boxes[0]
    assert str(db.DB_DIR / "backups") in boxes[0]


def test_a_window_that_cannot_be_built_is_explained_too(run_main, boxes, monkeypatch):
    # init_db() can succeed on a file whose data pages are damaged; the first
    # real read then happens while the window is being built.
    monkeypatch.setattr(app_main, "MainWindow",
                        lambda: _raise(sqlite3.DatabaseError("database disk image is malformed")))
    assert run_main(_must_not_start) != 0
    assert "malformed" in boxes[0]


@pytest.mark.parametrize("flatpak_id, expected", [
    (None, "financeguru"),
    ("io.github.CommanderBosko.FinanceGuru", "io.github.CommanderBosko.FinanceGuru"),
])
def test_desktop_file_name_matches_the_installed_desktop_file(run_main, qapp, monkeypatch, flatpak_id, expected):
    if flatpak_id is None:
        monkeypatch.delenv("FLATPAK_ID", raising=False)
    else:
        monkeypatch.setenv("FLATPAK_ID", flatpak_id)
    qapp.setDesktopFileName("")
    run_main()
    assert qapp.desktopFileName() == expected


# ── Unhandled errors ────────────────────────────────────────────────────────

@pytest.fixture
def hook(qapp, monkeypatch):
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)  # put back afterwards
    app_main._install_excepthook()
    return sys.excepthook


def _error(message="database is locked"):
    try:
        raise sqlite3.OperationalError(message)
    except sqlite3.OperationalError:
        return sys.exc_info()


def test_an_unhandled_error_is_shown_and_logged(hook, boxes, capsys):
    hook(*_error())
    assert len(boxes) == 1
    assert "may not have been saved" in boxes[0]
    assert "database is locked" in boxes[0]
    assert "OperationalError: database is locked" in capsys.readouterr().err


def test_errors_raised_while_the_box_is_open_do_not_stack(hook, monkeypatch, capsys):
    shown = []

    def exec_and_fail_again(self):
        shown.append(self.text())
        if len(shown) == 1:
            hook(*_error("second"))

    monkeypatch.setattr(QMessageBox, "exec", exec_and_fail_again)
    hook(*_error("first"))
    assert len(shown) == 1
    assert "second" in capsys.readouterr().err  # still logged

    hook(*_error("third"))  # a later, separate error is shown again
    assert len(shown) == 2


def test_worker_thread_errors_are_only_logged(hook, boxes, capsys):
    worker = threading.Thread(target=lambda: hook(*_error()))
    worker.start()
    worker.join()
    assert boxes == []
    assert "database is locked" in capsys.readouterr().err


def test_keyboard_interrupt_goes_to_the_default_hook(hook, boxes, monkeypatch):
    seen = []
    monkeypatch.setattr(sys, "__excepthook__", lambda *args: seen.append(args[0]))
    hook(KeyboardInterrupt, KeyboardInterrupt(), None)
    assert seen == [KeyboardInterrupt]
    assert boxes == []


def test_the_hook_never_raises(hook, monkeypatch):
    monkeypatch.setattr(QMessageBox, "exec", lambda self: _raise(RuntimeError("no display")))
    hook(*_error())


# ── --self-check, used by CI on the packaged builds ─────────────────────────

def test_self_check_passes_and_uses_its_own_database(run_main, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["financeguru", "--self-check"])
    monkeypatch.setattr(app_main, "_platform_name", lambda: "xcb")
    configured, content = (db.DB_DIR, db.DB_PATH), db.DB_PATH.read_bytes()
    used = []
    real_init = db.init_db
    monkeypatch.setattr(db, "init_db", lambda: (used.append(db.DB_PATH), real_init()))

    assert run_main(_must_not_start) == 0

    assert used and configured[1] not in used
    assert (db.DB_DIR, db.DB_PATH) == configured
    assert db.DB_PATH.read_bytes() == content


def test_self_check_rejects_a_platform_that_draws_nothing(run_main, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["financeguru", "--self-check"])
    assert run_main(_must_not_start) != 0  # the test session runs on "offscreen"
    assert "offscreen" in capsys.readouterr().err
