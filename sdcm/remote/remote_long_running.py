import logging
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

from invoke.exceptions import CommandTimedOut as InvokeCommandTimedOut

from sdcm.remote.libssh2_client.exceptions import CommandTimedOut, UnexpectedExit
from sdcm.remote.libssh2_client.result import Result
from sdcm.remote.remote_cmd_runner import RemoteCmdRunnerBase

logger = logging.getLogger(__name__)

# a timeout is a deadline, not a transient failure — it must never be retried
TIMEOUT_EXCEPTIONS = (CommandTimedOut, InvokeCommandTimedOut)
POLL_MAX_SSH_FAILURES = 10
POLL_INTERVAL = 10  # seconds, the longest delay before a set stop event stops the command
POLL_SSH_GRACE = 30  # seconds the SSH call of one bounded poll may take beyond the poll itself
STOP_TIMEOUT = 10  # seconds a stopped command gets to exit after each signal
STILL_RUNNING_EXIT_CODE = 124  # exit code of `timeout` when the bounded poll ends with the process still running


class CommandStopped(Exception):
    """The stop event of a long running command was set: the command was killed on the host before it ended."""

    def __init__(self, result: Result):
        self.result = result
        super().__init__(f"Command was stopped by its stop event: {result.command}")


def stop_process_group(remoter: RemoteCmdRunnerBase, pid: str, cmd: str, stop_timeout: float = STOP_TIMEOUT):
    """Stop the command started by `setsid` as process group `pid`: SIGTERM, then SIGKILL if it outlives `stop_timeout`.

    The whole group gets the signal, so the children of the command stop with it. A failure to reach the host
    is logged: the caller asked for the stop, and it goes on with it.
    """
    try:
        for signal_name in ("TERM", "KILL"):
            remoter.run(
                f"kill -{signal_name} -- -{pid}", timeout=POLL_SSH_GRACE, ignore_status=True, retry=0, verbose=False
            )
            try:
                _poll_process(
                    remoter,
                    pid,
                    cmd,
                    deadline=time.perf_counter() + stop_timeout,
                    timeout=stop_timeout,
                    whole_group=True,
                )
                return
            except CommandTimedOut:
                logger.warning("<%s> long running command %s outlived SIG%s", remoter.hostname, pid, signal_name)
    except Exception:  # noqa: BLE001
        logger.warning("<%s> failed to stop the long running command %s", remoter.hostname, pid, exc_info=True)


def _poll_process(  # noqa: PLR0913
    remoter: RemoteCmdRunnerBase,
    pid: str,
    cmd: str,
    deadline: float | None,
    timeout: float | None,
    stop_event: threading.Event | None = None,
    poll_interval: float = POLL_INTERVAL,
    stop_timeout: float = STOP_TIMEOUT,
    whole_group: bool = False,
):
    """Wait for the remote process to exit, treating `deadline` as a hard wall-clock limit.

    An SSH disconnect resumes watching the same pid with the remaining time budget,
    while a timeout is a deadline, not a transient failure — it is never retried.

    With `stop_event`, the process is watched in remote polls of at most `poll_interval` seconds, and
    `stop_event` is checked between them: once it is set, the process group is stopped and CommandStopped raised.

    With `whole_group`, it waits for every process of the process group `pid` to exit, not only for `pid`.
    """
    pid = pid.strip()
    result = Result(command=cmd, stdout="", stderr="", exited=-1, hide=("stderr", "stdout"), pty=False)
    ssh_failures = 0
    while True:
        if stop_event is not None and stop_event.is_set():
            stop_process_group(remoter, pid, cmd, stop_timeout)
            raise CommandStopped(result=result)
        remaining = deadline - time.perf_counter() if deadline else None
        if remaining is not None and remaining <= 0:
            raise CommandTimedOut(result=result, timeout=timeout)
        alive_check = f"pgrep -g {pid} >/dev/null" if whole_group else f"[ -e /proc/{pid} ]"
        poll_cmd = f"while {alive_check}; do sleep 0.1; done"
        ssh_timeout = remaining
        if stop_event is not None:
            # the remote side bounds the poll, so a still running process is an exit code, not an SSH timeout
            poll_cmd = f"timeout {poll_interval} sh -c '{poll_cmd}'"
            ssh_timeout = (
                poll_interval + POLL_SSH_GRACE if remaining is None else min(poll_interval + POLL_SSH_GRACE, remaining)
            )
        try:
            poll_result = remoter.run(poll_cmd, timeout=ssh_timeout, ignore_status=True, retry=0, verbose=False)
            if poll_result.exited == 0:
                return
            if poll_result.exited != STILL_RUNNING_EXIT_CODE:
                raise UnexpectedExit(result=poll_result)
        except TIMEOUT_EXCEPTIONS as exc:
            if ssh_timeout == remaining:
                # the poll ran until the deadline; report the actual command rather than the poll one-liner
                raise CommandTimedOut(result=result, timeout=timeout) from exc
            ssh_failures = count_ssh_failure(remoter, ssh_failures, exc)
        except Exception as exc:  # noqa: BLE001
            ssh_failures = count_ssh_failure(remoter, ssh_failures, exc)


def count_ssh_failure(remoter: RemoteCmdRunnerBase, ssh_failures: int, exc: Exception) -> int:
    """Count one failed poll: raise `exc` at the POLL_MAX_SSH_FAILURES-th, else wait 5 s to reconnect."""
    ssh_failures += 1
    if ssh_failures >= POLL_MAX_SSH_FAILURES:
        raise exc
    logger.warning(
        "<%s> polling long running command was interrupted (attempt %d/%d), reconnecting",
        remoter.hostname,
        ssh_failures,
        POLL_MAX_SSH_FAILURES,
    )
    time.sleep(5)
    return ssh_failures


def run_long_running_cmd(
    remoter: RemoteCmdRunnerBase,
    cmd: str,
    timeout: float | None = None,
    ignore_status: bool = False,
    verbose: bool = True,
    retry: int = 0,
    stop_event: threading.Event | None = None,
    poll_interval: float = POLL_INTERVAL,
    stop_timeout: float = STOP_TIMEOUT,
):
    """
    Run a long-running command on the remote host. The command is executed in the background and the function waits
    for the process of the command to finish.

    this function is useful for running commands that take a long time to finish, and we might get ssh disconnects during
    the command, this is designed to be able to keep on check on the remote process after the ssh reconnects.
    hence this function doesn't support retrying of the commands, and aiming at command that can be executed only once.
    i.e. nodetool decommission or nodetool darin

    The function returns the result of the command, same as remote.run() or remote.sudo() functions.

    When `stop_event` is set, within `poll_interval` seconds the command and its child processes get SIGTERM on the
    host, and SIGKILL if they outlive `stop_timeout` seconds; then CommandStopped is raised. Killing the command stops only its processes: an operation it started in
    Scylla, like a cleanup started by `nodetool cleanup`, goes on until the caller stops it.
    """
    assert retry == 0, "retry is not supported for long running commands, always use it with retry=0"

    cmd_uuid = uuid4()
    cmd_stdout_log = Path("/tmp") / f"remoter_stdout_{cmd_uuid}.log"
    cmd_stderr_log = Path("/tmp") / f"remoter_stderr_{cmd_uuid}.log"
    cmd_exit_log = Path("/tmp") / f"remoter_exit_{cmd_uuid}.log"
    cmd_bash = Path("/tmp") / f"remoter_cmd_{cmd_uuid}.sh"

    with ExitStack() as stack:

        def clear_tmp_files():
            for log_file in (cmd_stdout_log, cmd_stderr_log, cmd_exit_log, cmd_bash):
                remoter.run(f"rm {log_file}", verbose=False, ignore_status=True)

        stack.callback(clear_tmp_files)
        remoter.run(f'echo "{cmd}" > {cmd_bash}')

        start_time = time.perf_counter()

        # setsid makes the pid of the command the id of its process group, which a stop kills as a whole
        remote_command = f"setsid bash -c 'bash -o pipefail {cmd_bash} ; echo $? > {cmd_exit_log}' >& {cmd_stdout_log} 2> {cmd_stderr_log} </dev/null  &  echo $!"
        if verbose:
            logger.debug("<%s> execute run_long_running_cmd: %s", remoter.hostname, remote_command)
        pid = remoter.run(remote_command, retry=0, verbose=verbose).stdout

        _poll_process(
            remoter,
            pid,
            cmd,
            deadline=start_time + timeout if timeout else None,
            timeout=timeout,
            stop_event=stop_event,
            poll_interval=poll_interval,
            stop_timeout=stop_timeout,
        )

        stdout = str(remoter.run(f"cat {cmd_stdout_log}", verbose=False).stdout)
        stderr = str(remoter.run(f"cat {cmd_stderr_log}", verbose=False).stdout)
        exit_code = int(remoter.run(f"cat {cmd_exit_log}", verbose=False).stdout)
        result = Result(
            command=cmd, stdout=stdout, stderr=stderr, exited=exit_code, hide=("stderr", "stdout"), pty=False
        )

        result.duration = time.perf_counter() - start_time
        result.exit_status = exit_code  # for compatibility with subprocess.run

        if not ignore_status and exit_code != 0:
            raise UnexpectedExit(result=result)

        return result
