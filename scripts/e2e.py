#!/usr/bin/env python3
"""Drives a built bc through its CLI and socket. `e2e.py <bc> [scenario...]` runs some of them. A scenario returns what
this computer did not let it check."""
import os
import signal
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

import e2e_config
import e2e_desktop
import e2e_disk
import e2e_display
import e2e_drafts
import e2e_events
import e2e_families
import e2e_far
import e2e_faults
import e2e_harness
import e2e_holder
import e2e_import
import e2e_import_hc
import e2e_silent
import e2e_records
import e2e_two_holders
import e2e_keep
import e2e_kin
import e2e_limits
import e2e_viewers
import e2e_docs
import e2e_machines
import e2e_local
import e2e_puts
import e2e_logout
import e2e_places
import e2e_restart
import e2e_login
import e2e_resume
import e2e_schema
import e2e_seen
import e2e_service
import e2e_space
import e2e_stitch
import e2e_streams
import e2e_runs
import e2e_update
import e2e_work
from harness import Bc, Client, learn

AT_ONCE = min(8, os.cpu_count() or 1)
STATUS = r"printf '\033]7501;state=working\033\\'; sleep 0.3; printf '\033]7501;state=idle\033\\'; exec sleep 60"


def programs_and_restarts(bc):
    out = bc("run", "sh", "-c", "echo $BC_TERMINAL_ID; pwd; grep SigIgn /proc/self/status; exit 5", code=5)
    assert out.split() == ["t1", os.getcwd(), "SigIgn:", "0" * 16, *"[bc] t1 exited (exit 5)".split()], out
    assert "No such file" in bc("run", "/nope", code=1)

    bc("run", "--bg", "--name", "cat", "--label", "a=b", "--cwd", "/tmp", "cat")
    assert "already" in bc("run", "--bg", "--name", "cat", "cat", code=1)
    bc("send", "cat", "first")
    bc.reads("cat", "first\nfirst")
    assert bc.json("wait", "cat", "--timeout", "0")["reason"] == "timeout"
    bc("run", "--bg", "--name", "st", "sh", "-c", STATUS)
    waited = bc.json("wait", "st", "--timeout", "5")
    assert (waited["status"], waited["turn"]) == ("idle", 1)

    bc.crash()
    bc.reads("cat", "first\nfirst")
    seen = bc.json("get", "cat")
    assert (seen["state"], seen["screen"], seen["labels"]) == ("live", "inexact", {"a": "b"}), seen
    assert bc.json("get", "st")["turn"] == 1
    bc("send", "cat", "second")
    bc.reads("cat", "second\nsecond")

    assert "already runs" in bc("core", code=1)
    assert "still running" in bc("rm", "cat", code=1)
    assert bc.json("kill", "cat")["reason"] == "killed"
    bc("rm", "cat")
    assert "no terminal" in bc("get", "cat", code=3)

    assert os.stat(bc.run).st_mode & 0o777 == 0o700
    assert os.stat(f"{bc.run}/core.sock").st_mode & 0o777 == 0o600
    c = Client(f"{bc.run}/core.sock")
    c.sock.sendall(b'nonsense\n{"id":7,"method":"server.status"}\n')
    assert c.read()["error"]["code"] == -32700
    assert c.read()["id"] == 7

    bc("server", "stop")
    assert not bc.processes(), "a process was left behind"
    assert {t["reason"] for t in bc.json("ls", "--all")["terminals"]} == {"exited", "server_stop"}


SCENARIOS = [
    *e2e_disk.SCENARIOS, *e2e_config.SCENARIOS, *e2e_display.SCENARIOS, *e2e_drafts.SCENARIOS, *e2e_families.SCENARIOS, *e2e_keep.SCENARIOS, *e2e_faults.SCENARIOS, *e2e_holder.SCENARIOS, *e2e_silent.SCENARIOS, *e2e_two_holders.SCENARIOS, *e2e_import.SCENARIOS, *e2e_import_hc.SCENARIOS, *e2e_records.SCENARIOS, *e2e_limits.SCENARIOS,
    *e2e_resume.SCENARIOS, *e2e_login.SCENARIOS, *e2e_machines.SCENARIOS, *e2e_far.SCENARIOS, *e2e_puts.SCENARIOS, *e2e_local.SCENARIOS, *e2e_kin.SCENARIOS, programs_and_restarts, *e2e_work.SCENARIOS, *e2e_viewers.SCENARIOS, *e2e_events.SCENARIOS, *e2e_docs.SCENARIOS, *e2e_schema.SCENARIOS, *e2e_restart.SCENARIOS, *e2e_stitch.SCENARIOS,
    *e2e_runs.SCENARIOS, *e2e_places.SCENARIOS, *e2e_logout.SCENARIOS, *e2e_desktop.SCENARIOS, *e2e_service.SCENARIOS,
    *e2e_update.SCENARIOS, *e2e_space.SCENARIOS, *e2e_streams.SCENARIOS, *e2e_harness.SCENARIOS, *e2e_seen.SCENARIOS,
]


def attempt(scenario):
    began = time.monotonic()
    try:
        with Bc() as bc:
            left_out = scenario(bc)
        note = f", left out: {left_out}" if left_out else ""
        return f"ok: {scenario.__name__} ({time.monotonic() - began:.1f} s){note}", True
    except Exception:
        return f"FAILED: {scenario.__name__}\n{traceback.format_exc()}", False


def main():
    """Starts the scenarios in the order of the list: the slow files come first, so that no long one ends alone. A shell gives its
    background jobs a SIGINT that does nothing, and the programs of the tests would inherit that."""
    signal.signal(signal.SIGINT, signal.default_int_handler)
    wanted = sys.argv[2:]
    chosen = [s for s in SCENARIOS if not wanted or s.__name__ in wanted]
    assert len(chosen) == len(wanted) or not wanted, f"there is no scenario {wanted}"
    with Bc() as bc:
        learn(bc.json("schema"))
    with ThreadPoolExecutor(AT_ONCE) as pool:
        failed = 0
        for line, fine in pool.map(attempt, chosen):
            print(line, flush=True)
            failed += not fine
    sys.exit(failed > 0)


main()
