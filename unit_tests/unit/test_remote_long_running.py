import subprocess
import threading
import time
from pathlib import Path

import pytest

from sdcm.remote import LOCALRUNNER
from sdcm.remote.libssh2_client import UnexpectedExit
from sdcm.remote.libssh2_client.exceptions import CommandTimedOut
from sdcm.remote.remote_long_running import CommandStopped, run_long_running_cmd
from sdcm.utils.common import raise_exception_in_thread
from sdcm.utils.parallel_object import ParallelObject


@pytest.fixture(scope="function", autouse=True)
def fixture_check_tmp_files_cleared():
    """After each test, assert no remoter_* temp files are left in /tmp."""
    yield
    assert list(Path("/tmp").glob("remoter_*")) == []


def test_long_command_failing():
    """A failing long-running command raises UnexpectedExit carrying its command, stderr, exit code and duration."""
    with pytest.raises(UnexpectedExit, match=r".*Exit code: 127.*") as exc_info:
        run_long_running_cmd(LOCALRUNNER, cmd="sleep 1 && bbb", timeout=100)

    assert exc_info.value.result.command == "sleep 1 && bbb"
    assert "bbb" in exc_info.value.result.stderr  # message is locale-dependent; only check the command name
    assert exc_info.value.result.stdout == ""
    assert exc_info.value.result.exited == 127
    assert exc_info.value.result.return_code == 127
    assert exc_info.value.result.duration > 1


def test_long_command_timeout():
    """A long-running command exceeding its timeout raises CommandTimedOut promptly at the deadline."""
    start = time.perf_counter()
    try:
        with pytest.raises(CommandTimedOut) as exc_info:
            run_long_running_cmd(LOCALRUNNER, cmd="sleep 30.123", timeout=2)
    finally:
        # the timed-out command keeps running in the background and would recreate its
        # exit-code log after the cleanup callback ran — kill it and sweep the leftovers
        LOCALRUNNER.run("pkill -f 'sleep 30.123'", ignore_status=True, verbose=False)
        time.sleep(0.5)
        LOCALRUNNER.run("rm -f /tmp/remoter_*", ignore_status=True, verbose=False)

    # the timeout is a deadline: it must not be amplified by poll retries
    assert time.perf_counter() - start < 15
    assert exc_info.value.timeout == 2
    assert exc_info.value.result.command == "sleep 30.123"


def test_long_command_success():
    """A successful long-running command returns its stdout, exit code 0 and duration."""
    result = run_long_running_cmd(LOCALRUNNER, cmd="sleep 1 && echo 'cmd is done'", timeout=100)
    assert result.ok
    assert result.stdout == "cmd is done\n"
    assert result.stderr == ""
    assert result.exited == 0
    assert result.return_code == 0
    assert result.duration > 1


def is_process_running(pattern: str) -> bool:
    """Whether a local process matches `pattern` (pgrep -f)."""
    return subprocess.run(["pgrep", "-f", pattern], capture_output=True, check=False).returncode == 0


def test_stop_event_kills_command_and_its_children():
    """Setting the stop event kills the command and its child processes, and raises CommandStopped within an interval."""
    stop_event = threading.Event()
    threading.Timer(1, stop_event.set).start()
    start = time.perf_counter()
    try:
        with pytest.raises(CommandStopped) as exc_info:
            run_long_running_cmd(LOCALRUNNER, cmd="sleep 30.456", timeout=60, stop_event=stop_event, poll_interval=0.5)
        command_running = is_process_running("sleep 30.456")
    finally:
        LOCALRUNNER.run("pkill -f 'sleep 30.456'", ignore_status=True, verbose=False)

    assert time.perf_counter() - start < 10
    assert not command_running
    assert exc_info.value.result.command == "sleep 30.456"


def test_stop_event_not_set_returns_result_across_polls():
    """A command that outlives several polls returns its result when the stop event stays clear."""
    result = run_long_running_cmd(
        LOCALRUNNER, cmd="sleep 1.5 && echo done", timeout=60, stop_event=threading.Event(), poll_interval=0.3
    )

    assert result.ok
    assert result.stdout == "done\n"


def test_stop_event_keeps_the_timeout():
    """With a stop event, a command past its timeout raises CommandTimedOut at the deadline."""
    start = time.perf_counter()
    try:
        with pytest.raises(CommandTimedOut) as exc_info:
            run_long_running_cmd(
                LOCALRUNNER, cmd="sleep 30.789", timeout=2, stop_event=threading.Event(), poll_interval=0.5
            )
    finally:
        LOCALRUNNER.run("pkill -f 'sleep 30.789'", ignore_status=True, verbose=False)
        time.sleep(0.5)
        LOCALRUNNER.run("rm -f /tmp/remoter_*", ignore_status=True, verbose=False)

    assert time.perf_counter() - start < 10
    assert exc_info.value.timeout == 2


class FakeKillNemesis(BaseException):
    """Stands for KillNemesis, which stop_nemesis() raises in the nemesis thread after it sets the termination event."""


def test_stop_event_ends_parallel_object_wait_and_lets_the_kill_in():
    """The nemesis teardown order: set the stop event, then raise the kill in the waiting thread.

    The workers stop their commands, so ParallelObject.run() returns, and the waiting thread gets the kill and ends,
    with no command left running on the host.
    """
    stop_event = threading.Event()
    killed = []

    def run_command(_):
        run_long_running_cmd(LOCALRUNNER, cmd="sleep 31.234", timeout=60, stop_event=stop_event, poll_interval=0.5)

    def wait_for_commands():
        try:
            ParallelObject([1, 2], timeout=None).run(run_command, ignore_exceptions=True)
            time.sleep(5)  # the kill gets in here, once run() is back in Python code
        except FakeKillNemesis:
            killed.append(True)

    waiter = threading.Thread(target=wait_for_commands)
    waiter.start()
    time.sleep(1)
    try:
        stop_event.set()
        raise_exception_in_thread(waiter, FakeKillNemesis)
        waiter.join(10)
        waiter_running = waiter.is_alive()
        command_running = is_process_running("sleep 31.234")
    finally:
        LOCALRUNNER.run("pkill -f 'sleep 31.234'", ignore_status=True, verbose=False)
        waiter.join()

    assert not waiter_running
    assert killed == [True]
    assert not command_running


def test_stop_event_kills_command_ignoring_sigterm():
    """A command that ignores SIGTERM is killed with SIGKILL once it outlives the stop timeout."""
    stop_event = threading.Event()
    threading.Timer(1, stop_event.set).start()
    start = time.perf_counter()
    try:
        with pytest.raises(CommandStopped):
            run_long_running_cmd(
                LOCALRUNNER,
                cmd="trap '' TERM; sleep 30.567",
                timeout=60,
                stop_event=stop_event,
                poll_interval=0.5,
                stop_timeout=1,
            )
        command_running = is_process_running("^sleep 30.567")
    finally:
        LOCALRUNNER.run("pkill -f '^sleep 30.567'", ignore_status=True, verbose=False)

    assert time.perf_counter() - start < 10
    assert not command_running
