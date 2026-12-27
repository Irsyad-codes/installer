# SPDX-License-Identifier: GPL-3.0-or-later
"""Setup's two looks at the disks take turns.

raye-preflight lays a layer over the Windows partition for a moment. Read at
that moment, a healthy disk was "in use" and Setup offered nothing: 2 times
out of 20 on a real Windows 10 (2026-12-27).
"""
import json
import os
import pathlib
import re
import subprocess
import time

RUN = pathlib.Path(__file__).parent.parent / "usr/libexec/raye-setup-run"

# the layer is there while the look at Windows runs, as on a PC
SUDO = """#!/bin/bash
T={tmp}
case "$*" in
    *raye-preflight) touch $T/layer; sleep {look}; rm -f $T/layer; {left} echo "hibernated /dev/sda3" ;;
    *raye-disks) echo read >> $T/reads
        [ -e $T/layer ] && b=in-use || b=
        sleep 0.2; echo "{{\\"disks\\": [{{\\"blocked\\": \\"$b\\"}}]}}" ;;
esac
"""


def functions():
    text = RUN.read_text()
    found = [re.search(rf"^{name}\(\) {{\n.*?^}}\n", text, re.M | re.S)[0]
             for name in ("look_at_windows", "read_disks")]
    return "\n".join(found)


def play(tmp_path, script, look="1", wait="20", left=""):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (tmp_path / "run").mkdir()
    (bin_ / "sudo").write_text(SUDO.format(tmp=tmp_path, look=look, left=left))
    (bin_ / "logger").write_text(f'#!/bin/bash\necho "$*" >> {tmp_path}/logged\n')
    for stub in bin_.iterdir():
        stub.chmod(0o755)
    started = time.monotonic()
    subprocess.run(["bash", "-uc", f"dir={tmp_path}/run; look_wait={wait}\n{functions()}\n{script}"],
                   env={**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}"}, timeout=40, check=True)
    return time.monotonic() - started


def blocked(tmp_path):
    return json.loads((tmp_path / "run/disks.json").read_text())["disks"][0]["blocked"]


def test_the_disks_are_not_read_while_the_look_at_windows_runs(tmp_path):
    play(tmp_path, "look_at_windows & sleep 0.3; read_disks & wait")
    assert blocked(tmp_path) == ""
    assert (tmp_path / "run/preflight").read_text() == "hibernated /dev/sda3\nchecked\n"
    assert not (tmp_path / "logged").exists()


def test_a_look_that_hangs_does_not_end_in_no_disk(tmp_path):
    """The turn never comes: read anyway, and again while the layer may be ours."""
    play(tmp_path, "look_at_windows & sleep 0.3; read_disks; wait", look="3", wait="1")
    assert blocked(tmp_path) == ""
    assert "in use" in (tmp_path / "logged").read_text()
    assert (tmp_path / "reads").read_text().count("read") in (2, 3)


def test_a_disk_really_in_use_is_read_once(tmp_path):
    play(tmp_path, f"touch {tmp_path}/layer; read_disks")
    assert blocked(tmp_path) == "in-use"
    assert (tmp_path / "reads").read_text().count("read") == 1


def test_what_the_look_leaves_running_does_not_keep_the_turn(tmp_path):
    took = play(tmp_path, "look_at_windows; read_disks", look="0", left="sleep 15 >/dev/null 2>&1 &")
    assert blocked(tmp_path) == "" and took < 5


def test_two_refreshes_never_leave_half_a_list(tmp_path):
    play(tmp_path, "read_disks & read_disks & read_disks & wait")
    assert blocked(tmp_path) == ""
    assert not list((tmp_path / "run").glob("*.tmp"))
