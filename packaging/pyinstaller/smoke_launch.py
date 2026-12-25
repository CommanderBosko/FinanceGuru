"""Check that a frozen build works on this machine's real display, then exits cleanly.

Two passes, because neither proves enough alone:

1. ``--self-check``: the app opens its window against a throwaway database and
   imports the libraries that normal startup leaves until the first price fetch.
2. A normal launch must still be running when it is stopped, the same rule as the
   flake.nix qt-launch check. It uses neither GNU timeout nor xvfb-run, which
   aren't present on Windows runners.
"""

import argparse
import os
import subprocess
import sys
import time

# main.py's _self_check exit codes. A windowed Windows build has no stderr, so
# the code may be all there is to go on.
_SELF_CHECK_FAILURES = {
    2: "Qt picked a platform that draws nothing",
    3: "yfinance or curl_cffi could not be loaded",
    4: "the database or the main window failed",
}


def _self_check(executable: str, env: dict[str, str], timeout: float) -> None:
    try:
        code = subprocess.run([executable, "--self-check"], env=env, timeout=timeout).returncode
    except subprocess.TimeoutExpired:
        # On Windows, Qt reports a missing platform plugin in a message box and
        # waits for a click that never comes here.
        sys.exit(f"{executable} --self-check hung for {timeout:.0f}s (is it showing an error box?)")
    if code != 0:
        reason = _SELF_CHECK_FAILURES.get(code, "it crashed")
        sys.exit(f"{executable} --self-check failed with code {code}: {reason}")
    print("Self-check passed.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("executable")
    parser.add_argument("--seconds", type=float, default=5.0)
    parser.add_argument("--self-check-timeout", type=float, default=180.0)
    args = parser.parse_args()

    # Leave the choice to Qt, as on a user's machine: forcing "offscreen" would
    # pass even with the native platform plugin missing from the build.
    env = {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"}
    _self_check(args.executable, env, args.self_check_timeout)

    proc = subprocess.Popen([args.executable], env=env)
    time.sleep(args.seconds)
    still_running = proc.poll() is None
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()

    if not still_running:
        sys.exit(
            f"{args.executable} exited early (code {proc.returncode}) "
            "instead of staying up under the timeout"
        )
    print("Launch smoke check passed: process stayed alive under the timeout.")


if __name__ == "__main__":
    main()
