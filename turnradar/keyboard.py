from contextlib import contextmanager
import os
import select
import sys
import time


def foreground_tty():
    if not sys.stdin or not sys.stdin.isatty() or not sys.stdout.isatty():
        return None
    try:
        fd = sys.stdin.fileno()
        if not os.path.samestat(os.fstat(fd), os.fstat(sys.stdout.fileno())):
            return None
        if os.tcgetpgrp(fd) != os.getpgrp():
            return None
    except OSError:
        # A detached process can inherit both streams without owning the terminal.
        return None
    return fd


@contextmanager
def quit_key(enabled):
    fd = foreground_tty() if enabled and os.name == "posix" else None
    if fd is None:
        yield None
        return

    import termios
    import tty

    try:
        original = termios.tcgetattr(fd)
        tty.setcbreak(fd, termios.TCSANOW)
    except termios.error:
        yield None
        return
    try:
        yield fd
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSANOW, original)
        except termios.error:
            pass  # The terminal may have disconnected.


def wait_for_refresh(stop, interval, fd, on_keys=None):
    if fd is None:
        stop.wait(interval)
        return
    deadline = time.monotonic() + interval
    while not stop.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        # Python retries select after the SIGINT/SIGTERM handler sets stop.
        if select.select([fd], [], [], min(remaining, 0.2))[0]:
            keys = os.read(fd, 1024)
            if not keys or b"q" in keys:
                stop.set()
            elif on_keys:
                on_keys(keys)
