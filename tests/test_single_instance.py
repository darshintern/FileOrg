import os
import subprocess
import sys
import threading
import time

from file_watcher.single_instance import _pid_alive, acquire_or_replace


def test_acquire_when_unlocked_succeeds_and_records_our_pid(tmp_path):
    lock_path = tmp_path / "backend.lock"
    fd = acquire_or_replace(lock_path)
    try:
        assert lock_path.exists()
        os.lseek(fd, 0, os.SEEK_SET)
        recorded_pid = int(os.read(fd, 64).decode().strip())
        assert recorded_pid == os.getpid()
    finally:
        os.close(fd)


def test_replaces_a_live_process_holding_the_lock(tmp_path):
    """The core regression case: a previous backend instance is still alive
    and holding the lock (simulating an orphaned sidecar). Reacquiring must
    kill it, not just fail or block forever.
    """
    lock_path = tmp_path / "backend.lock"

    holder_script = (
        "import os, fcntl, time, sys\n"
        f"fd = os.open({str(lock_path)!r}, os.O_RDWR | os.O_CREAT, 0o644)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX)\n"
        "os.write(fd, str(os.getpid()).encode())\n"
        "sys.stdout.write('locked\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(30)\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", holder_script], stdout=subprocess.PIPE, text=True)
    try:
        line = proc.stdout.readline()
        assert line.strip() == "locked"
        assert _pid_alive(proc.pid)

        # Since this test is `proc`'s direct parent, a killed child becomes a
        # zombie (still visible to os.kill(pid, 0)) until reaped. In the real
        # orphan scenario this guards against, the process has been
        # reparented to init/launchd, which reaps it immediately on death --
        # mirror that here with a background wait() so `_pid_alive` behaves
        # the same way it would in production.
        reaper = threading.Thread(target=proc.wait, daemon=True)
        reaper.start()

        fd = acquire_or_replace(lock_path)
        try:
            assert not _pid_alive(proc.pid)
            os.lseek(fd, 0, os.SEEK_SET)
            recorded_pid = int(os.read(fd, 64).decode().strip())
            assert recorded_pid == os.getpid()
        finally:
            os.close(fd)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)


def test_reclaims_a_lock_left_by_an_already_dead_process(tmp_path):
    """A lock file whose recorded pid has already exited (the OS already
    released the flock at that point) must be reclaimed immediately, not
    treated as still held.
    """
    lock_path = tmp_path / "backend.lock"
    dead_proc = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_proc.wait()
    assert not _pid_alive(dead_proc.pid)

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o644)
    os.write(fd, str(dead_proc.pid).encode())
    os.close(fd)

    start = time.monotonic()
    fd = acquire_or_replace(lock_path)
    elapsed = time.monotonic() - start
    try:
        assert elapsed < 2.0  # must not block waiting on an already-dead pid
    finally:
        os.close(fd)


def test_pid_alive_false_for_a_finished_process():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    assert _pid_alive(proc.pid) is False


def test_pid_alive_true_for_the_current_process():
    assert _pid_alive(os.getpid()) is True
