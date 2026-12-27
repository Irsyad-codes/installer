# SPDX-License-Identifier: GPL-3.0-or-later
"""Nothing is written to a disk before the stick has been read to its end."""
import importlib.util
import json
import pathlib
import re
import signal
import subprocess
import sys
import time
from importlib.machinery import SourceFileLoader

import pytest

REPO = pathlib.Path(__file__).parent.parent
FOLDER = REPO / "usr/lib/calamares/modules/rayedisk"
CHECKER = REPO / "usr/libexec/raye-media-check"
sys.path.insert(0, str(FOLDER))
import rayedisk_stick as stick  # noqa: E402
from test_rayedisk_job import job  # noqa: E402,F401


class World:
    """A clock that only moves when the job sleeps, and a checker that
    leaves the given lines, one a second; None: it leaves nothing new."""

    def __init__(self, folder, lines, dies=False):
        self.file, self.lines, self.dies = folder / "media", list(lines), dies
        self.now, self.hurried, self.stopped, self.left = 0, 0, 0, folder / "leaving"

    def sleep(self, seconds):
        self.now += seconds
        if self.lines:
            line = self.lines.pop(0)
            if line is not None:
                self.file.write_text(line + "\n")

    def hurry(self):
        self.hurried += 1

    def stop(self):
        self.stopped += 1

    def ask(self):
        return stick.verdict(str(self.file), str(self.left), alive=lambda: bool(self.lines) or not self.dies,
                             hurry=self.hurry, stop=self.stop, clock=lambda: self.now, sleep=self.sleep)


@pytest.mark.parametrize("last", ["good", "unknown", "bad"])
def test_a_check_that_has_ended_is_answered_at_once(tmp_path, last):
    world = World(tmp_path, [])
    world.file.write_text(f"state={last} ./casper/x\n")
    assert world.ask() == last and world.now == 0 and not world.hurried


@pytest.mark.parametrize("last", ["good", "bad"])
def test_a_check_still_reading_is_waited_for_and_asked_to_hurry_once(tmp_path, last):
    world = World(tmp_path, ["state=checking 4", "state=checking 8", f"state={last}"])
    assert world.ask() == last
    assert world.hurried == 1 and world.stopped == 0


def test_a_slow_check_that_moves_on_is_never_given_up(tmp_path):
    lines = []
    for part in range(5):
        lines += [f"state=checking {part}"] + [None] * (stick.LONGEST_SILENCE - 10)
    world = World(tmp_path, lines + ["state=good"])
    assert world.ask() == "good" and world.now > 4 * (stick.LONGEST_SILENCE - 10)


def test_a_check_that_hangs_is_given_up_and_ended(tmp_path):
    world = World(tmp_path, ["state=checking 4"])
    assert world.ask() == "none"
    assert stick.LONGEST_SILENCE <= world.now <= stick.LONGEST_SILENCE + 10 and world.stopped == 1


@pytest.mark.parametrize("lines", [["state=checking 4"], []])
def test_a_check_that_died_or_never_began_is_given_up_soon(tmp_path, lines):
    world = World(tmp_path, lines, dies=True)
    assert world.ask() == "none" and world.now <= 15


def test_quitting_ends_the_wait_and_wins_over_a_good_stick(tmp_path):
    world = World(tmp_path, ["state=checking 4", "state=checking 8", None, None])
    world.left.touch()
    assert world.ask() == "left" and world.now <= 1
    world.file.write_text("state=good\n")
    assert world.ask() == "left"


def test_quitting_in_the_middle_of_the_wait_ends_it(tmp_path):
    world = World(tmp_path, ["state=checking 4", "state=checking 8", None, None, "state=good"])
    step = world.sleep
    world.sleep = lambda s: (step(s), world.now == 3 and world.left.touch())
    assert world.ask() == "left" and world.now == 3


def test_the_real_signals_reach_a_real_check(tmp_path, monkeypatch):
    fake = tmp_path / "raye-media-check-of-this-test"
    fake.write_text("import signal, sys, time\nsignal.signal(signal.SIGUSR1, lambda *_: print('hurry', flush=True))\n"
                    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\nprint('here', flush=True)\n"
                    "while True: time.sleep(.1)\n")
    monkeypatch.setattr(stick, "CHECKER", str(fake))
    assert not stick.checker_runs()
    process = subprocess.Popen([sys.executable, "-I", str(fake)], stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline() == "here\n" and stick.checker_runs()
        stick.tell_checker("USR1")
        assert process.stdout.readline() == "hurry\n"
        (tmp_path / "media").write_text("state=checking 4\n")
        times = iter([0, 0, stick.LONGEST_SILENCE + 1])
        assert stick.verdict(str(tmp_path / "media"), str(tmp_path / "leaving"), clock=lambda: next(times)) == "none"
        assert process.wait(10) == -signal.SIGKILL
    finally:
        process.kill()


def test_the_check_looked_for_is_the_one_that_is_shipped():
    assert CHECKER.samefile(REPO / stick.CHECKER.lstrip("/"))


# ------------------------------------------------------------------ the job
@pytest.mark.parametrize("verdict", ["none", "left"])
def test_no_verdict_means_no_disk_is_touched_and_no_password_stays(job, monkeypatch, verdict):  # noqa: F811
    (job.folder / "answer-disk-passphrase").write_text("s3cret words")
    monkeypatch.setattr(job.stick, "verdict", lambda *a, **k: verdict)
    monkeypatch.setattr(job, "read_machine", lambda *a, **k: pytest.fail("the disks were read"))
    title, text = job.run()
    assert text.split("\n") == [job.TEXT["en"]["unchecked-stick"], "SETUP-REFUSED", "SETUP-UNTOUCHED"]
    assert not (job.folder / "answer-disk-passphrase").exists()


def test_the_pages_know_when_the_job_waits(job, monkeypatch):  # noqa: F811
    seen = []
    monkeypatch.setattr(job.stick, "verdict", lambda *a, **k: seen.append(job.stored["rayeStickWait"]) or "none")
    job.run()
    assert seen == [True] and job.stored["rayeStickWait"] is False


def waits(job, monkeypatch, seconds, quits):  # noqa: F811
    """A check that ends well after so many seconds, and what the job does then."""
    now, slept = [0.0], []
    monkeypatch.setattr(job.time, "monotonic", lambda: now[0])

    def verdict(*_a, **_k):
        now[0] += seconds
        return "good"

    def sleep(length):
        # the box "Quit Setup?" may still be open: the pages look once a second
        assert job.stored["rayeStickWait"] is False
        slept.append(length)
        if quits:
            (job.folder / "leaving").touch()
    monkeypatch.setattr(job.stick, "verdict", verdict)
    monkeypatch.setattr(job.time, "sleep", sleep)
    return job.stick_verdict(), slept


def test_a_restart_pressed_just_as_the_wait_ends_still_counts(job, monkeypatch):  # noqa: F811
    answer, slept = waits(job, monkeypatch, 40, quits=True)
    assert answer == "left" and slept and slept[0] > 2


def test_after_a_wait_the_job_goes_on_and_without_one_it_loses_no_time(job, monkeypatch):  # noqa: F811
    assert waits(job, monkeypatch, 40, quits=False)[0] == "good"
    assert waits(job, monkeypatch, 0, quits=False) == ("good", [])


def test_a_list_of_checksums_that_cannot_be_read_is_a_damaged_stick(tmp_path, monkeypatch):
    loader = SourceFileLoader("media_check_list", str(CHECKER))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("media_check_list", loader))
    loader.exec_module(module)
    assert module.check(tmp_path) == "state=unknown"
    (tmp_path / "md5sum.txt").write_bytes(bytes(4096))
    assert module.check(tmp_path) == "state=bad ./md5sum.txt"

    def broken(*_a, **_k):
        raise OSError(5, "Input/output error")
    monkeypatch.setattr(module.pathlib.Path, "read_text", broken)
    assert module.check(tmp_path) == "state=bad ./md5sum.txt"


def test_every_language_says_it():
    text = (FOLDER / "main.py").read_text(encoding="utf-8")
    assert text.count('"unchecked-stick":') == text.count('"bad-stick":') == 9


# -------------------------------------------------- the launcher and the check
def test_the_real_check_hurries_on_the_signal_and_ends_with_a_verdict(tmp_path):
    casper = tmp_path / "top/casper"
    casper.mkdir(parents=True)
    (casper / "a").write_bytes(b"raye")
    import hashlib
    (tmp_path / "top/md5sum.txt").write_text(hashlib.md5(b"raye").hexdigest() + "  ./casper/a\n")
    loader = SourceFileLoader("media_check", str(CHECKER))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("media_check", loader))
    loader.exec_module(module)
    before = signal.getsignal(signal.SIGUSR1)
    slept, said = [], []
    try:
        pace = module.Pace(sleep=slept.append)
        pace.rest(0.5)
        signal.raise_signal(signal.SIGUSR1)
        pace.rest(0.5)
        assert slept == [0.5]
        assert module.check(tmp_path / "top", rest=pace.rest, moved=said.append) == "state=good"
        assert said and all(isinstance(n, int) for n in said)
    finally:
        signal.signal(signal.SIGUSR1, before)
    result = tmp_path / "media"
    subprocess.run([str(CHECKER), str(result), str(tmp_path / "top")], check=True, timeout=30)
    assert result.read_text() == "state=good\n"


def launcher():
    return (REPO / "usr/libexec/raye-setup-run").read_text()


def test_the_launcher_starts_no_second_check_beside_one_that_reads(tmp_path):
    body = re.search(r"^check_media\(\) \{.*?^\}", launcher(), re.S | re.M).group(0)
    fake = tmp_path / "check"
    fake.write_text(f"#!/bin/sh\necho one >> {tmp_path}/count\nexec sleep 3\n")
    fake.chmod(0o755)
    script = body.replace("/usr/libexec/raye-media-check", str(fake))
    (tmp_path / "media").write_text("state=good\n")
    subprocess.run(["bash", "-uc", f'dir={tmp_path}\n{script}\ncheck_media\nsleep .5\ncheck_media\nsleep .5\n'
                    'kill "$checker"; wait "$checker" 2>/dev/null\ncheck_media\nsleep .5\nkill "$checker"'], timeout=20)
    assert (tmp_path / "count").read_text().split() == ["one", "one"]
    # an old verdict never speaks for a check that has just begun
    assert not (tmp_path / "media").exists()


def test_leaving_is_marked_before_the_pc_restarts_and_forgotten_by_the_next_setup():
    run = launcher()
    power = run[run.index("            power)"):]
    assert power.index('touch "$dir/leaving"') < power.index("systemctl")
    close = run[run.index("            close)"):]
    assert close.index('touch "$dir/leaving"') < close.index("pkill")
    assert run.index('rm -f "$dir/leaving"', run.index("while :; do\n    sudo")) < run.index("        calamares\n")


def test_nothing_ends_a_check_that_still_reads():
    assert "pkill" not in (REPO / "usr/lib/calamares/modules/rayecopy/main.py").read_text()
