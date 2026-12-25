import os
import sys
import tempfile
import threading
import traceback
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox

from financeguru import db
from financeguru.repositories import snapshots
from financeguru.views.main_window import MainWindow


def _show_error(title: str, text: str) -> None:
    box = QMessageBox(QMessageBox.Icon.Critical, title, text, parent=QApplication.activeWindow())
    # Error text can quote user data and file names; never render it as HTML.
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.exec()


def _install_excepthook() -> None:
    """Report errors no code handled, which PySide routes to sys.excepthook.

    Qt carries on after a slot raises, so without this a failed save (database
    locked, disk full) closes its dialog and looks exactly like a success.
    """
    showing = False

    def hook(exc_type, exc, tb):
        nonlocal showing
        if not issubclass(exc_type, Exception):  # KeyboardInterrupt, SystemExit
            sys.__excepthook__(exc_type, exc, tb)
            return
        traceback.print_exception(exc_type, exc, tb)
        # Widgets belong to the GUI thread, and one failure can trigger more
        # while its box is open (e.g. a refresh): those are only logged.
        if showing or threading.current_thread() is not threading.main_thread():
            return
        showing = True
        try:
            _show_error(
                "Something Went Wrong",
                "Something went wrong, and your last change may not have been saved.\n\n"
                f"{exc_type.__name__}: {exc}",
            )
        except Exception:
            traceback.print_exc()
        finally:
            showing = False

    sys.excepthook = hook


def _capture_snapshot() -> None:
    """Record today's net worth. Never blocks starting or quitting the app."""
    try:
        snapshots.capture()
    except Exception:
        traceback.print_exc()


def _run_event_loop(app: QApplication) -> int:
    return app.exec()


def _platform_name() -> str:
    return QGuiApplication.platformName()


def _self_check(app: QApplication) -> int:
    """``financeguru --self-check``: prove a packaged build works, then exit.

    CI runs this on every packaged build. Watching the process stay alive isn't
    enough: it also does while showing an error box, and the network libraries
    are only imported on the first price refresh. Uses a throwaway database. The
    exit code names the failed part, as a windowed Windows build has no stderr.
    """
    if _platform_name() in ("offscreen", "minimal"):
        print(f"self-check: nothing is drawn on {_platform_name()!r}", file=sys.stderr)
        return 2
    try:
        import yfinance  # noqa: F401
        from curl_cffi import requests

        requests.Session(impersonate="chrome").close()  # loads the bundled libcurl
    except Exception:
        traceback.print_exc()
        return 3
    configured = db.DB_DIR, db.DB_PATH
    try:
        with tempfile.TemporaryDirectory(
            prefix="financeguru-check-", ignore_cleanup_errors=True
        ) as tmp:
            db.DB_DIR = Path(tmp)
            db.DB_PATH = db.DB_DIR / "finance.db"
            db.init_db()
            window = MainWindow()
            window.show()
            app.processEvents()
            window.close()
            # Deliver whatever the launch-time fetch queued while the throwaway
            # database is still the configured one.
            app.processEvents()
    except Exception:
        traceback.print_exc()
        return 4
    finally:
        db.DB_DIR, db.DB_PATH = configured
    return 0


def main() -> int:
    # Wayland matches a window to its .desktop file (icon, grouping, window
    # rules) by this name; unset, the app shows up as "python3". The Flatpak
    # installs that file under its own id.
    QGuiApplication.setDesktopFileName(os.environ.get("FLATPAK_ID") or "financeguru")
    # Before anything that can fail, so a failure can be shown: launched from an
    # app menu, a traceback on stderr looks like nothing happened at all.
    app = QApplication.instance() or QApplication(sys.argv)
    if "--self-check" in sys.argv[1:]:
        return _self_check(app)
    _install_excepthook()

    # Daily rotating backup, deliberately BEFORE init_db(): it must capture
    # the pre-migration database so a bad migration in a new release can be
    # rolled back. A failure must never block the app from starting.
    try:
        db.auto_backup()
    except Exception:
        traceback.print_exc()
    try:
        db.init_db()
        # Launch-time hooks live here, not in MainWindow, so constructing the
        # window in tests never writes snapshots.
        _capture_snapshot()
        # Every tab reads its data while being built, so a damaged file that
        # init_db() got past can still fail here.
        window = MainWindow()
    except Exception as exc:
        traceback.print_exc()
        _show_error(
            "Finance Guru Can't Start",
            "Your data could not be opened.\n\n"
            f"{type(exc).__name__}: {exc}\n\n"
            f"Database: {db.DB_PATH}\n"
            f"Automatic backups: {db.DB_DIR / 'backups'}\n\n"
            "If the database is damaged, move it somewhere safe and put a copy of the"
            " newest good backup in its place, named finance.db.",
        )
        return 1
    window.show()
    code = _run_event_loop(app)
    # Again on the way out, so today's point includes what was changed since
    # launch and trend history doesn't depend on refreshing the Stocks tab.
    _capture_snapshot()
    return code


if __name__ == "__main__":
    sys.exit(main())
