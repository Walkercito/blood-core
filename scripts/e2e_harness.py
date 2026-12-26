"""The harness itself: nothing that a runner started stays when the runner is gone."""
import os
import signal
import subprocess
import sys

from harness import BC, inside, until

RUNNER = """import signal, sys
sys.path.insert(0, sys.argv[2])
from harness import Bc
bc = Bc()
bc("run", "--bg", "cat")
print(bc.root, flush=True)
"""
AGAIN = """bc.__exit__()
bc("server", "start")
"""


def runner(rest):
    here = os.path.dirname(os.path.abspath(__file__))
    one = subprocess.Popen([sys.executable, "-B", "-c", RUNNER + rest, BC, here], stdout=subprocess.PIPE, text=True)
    return one, one.stdout.readline().strip()


def a_killed_runner_leaves_nothing(_):
    for how in (signal.SIGTERM, signal.SIGKILL):
        one, root = runner("signal.pause()")
        with one:
            assert inside(root), "nothing ran"
            one.send_signal(how)
        until(lambda: not inside(root) and not os.path.exists(root), f"everything to end after {how.name}")


def a_core_that_starts_after_its_end_leaves_nothing(_):
    """A machine that still dials a finished core starts it again."""
    one, root = runner(AGAIN)
    with one:
        assert one.wait(30) == 0
    until(lambda: not inside(root) and not os.path.exists(root), "the late core to end")


SCENARIOS = [a_killed_runner_leaves_nothing, a_core_that_starts_after_its_end_leaves_nothing]
