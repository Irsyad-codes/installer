# SPDX-License-Identifier: GPL-3.0-or-later
"""The stick's verdict, before the disk step writes anything.

raye-media-check reads the stick while the person answers. Whoever is quicker
than the stick waits here: a damaged file does not always give a read error,
so the copy alone would not notice it."""
import os
import subprocess
import time

CHECKER = "/usr/libexec/raye-media-check"
ENDED = ("state=good", "state=bad", "state=unknown")
# a bad spot can hold a USB stick for minutes before the kernel gives up
LONGEST_SILENCE = 300
# time for a check that has just begun to leave its first line
LONGEST_START = 10


def first_word(path):
    """(first word, whole line), both empty without a file."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            line = f.read(4096).strip()
    except OSError:
        line = ""
    return (line.split() or [""])[0], line


def checker_runs():
    return subprocess.run(["pgrep", "-f", CHECKER], capture_output=True).returncode == 0


def tell_checker(name):
    subprocess.run(["pkill", "-" + name, "-f", CHECKER], capture_output=True)


def verdict(media, leaving, alive=checker_runs, hurry=lambda: tell_checker("USR1"),
            stop=lambda: tell_checker("KILL"), clock=time.monotonic, sleep=time.sleep):
    """good, bad, unknown (no checksums), left (the person quit), or none: the
    check died or hangs, and a hanging one is ended."""
    last, moved, hurried = None, clock(), False
    while True:
        word, line = first_word(media)
        if os.path.exists(leaving):
            return "left"
        if word in ENDED:
            return word[len("state="):]
        if line != last:
            last, moved = line, clock()
        if word == "state=checking" and not hurried:
            hurry()
            hurried = True
        if clock() - moved > (LONGEST_SILENCE if alive() else LONGEST_START):
            stop()
            return "none"
        sleep(1)
