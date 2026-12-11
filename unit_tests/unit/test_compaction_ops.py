"""Tests for the compaction watchers of sdcm.utils.compaction_ops."""

import threading
from unittest.mock import MagicMock

import pytest

from sdcm.utils.compaction_ops import CompactionOps


@pytest.fixture()
def node(tmp_path):
    """A node whose system log is a local file."""
    db_node = MagicMock()
    db_node.name = "node1"
    db_node.system_log = str(tmp_path / "system.log")
    return db_node


def test_watcher_stops_the_logged_compaction(node):
    """The stop function runs once the compaction shows up in the log, and its result is returned."""
    with open(node.system_log, "w", encoding="utf-8") as log_file:
        log_file.write(
            "INFO compaction - other message\nINFO compaction - User initiated compaction started on behalf of ks1.tbl1\n"
        )
    stop_func = MagicMock(return_value="stopped")

    result = CompactionOps.stop_on_user_compaction_logged(
        node=node, watch_for="User initiated compaction started", timeout=5, stop_func=stop_func
    )

    assert result == "stopped"
    stop_func.assert_called_once_with()


def test_watcher_fails_when_compaction_is_never_logged(node):
    """A compaction that never shows up in the log fails the watcher instead of passing silently."""
    with open(node.system_log, "w", encoding="utf-8") as log_file:
        log_file.write("INFO compaction - other message\n")
    stop_func = MagicMock()

    with pytest.raises(TimeoutError, match="'Scrubbing' was not logged"):
        CompactionOps.stop_on_user_compaction_logged(node=node, watch_for="Scrubbing", timeout=1, stop_func=stop_func)

    stop_func.assert_not_called()


@pytest.fixture()
def compaction_ops():
    """``CompactionOps`` of a data node, with the node's compaction tasks mocked."""
    db_node = MagicMock()
    db_node.name = "node1"
    db_node._is_zero_token_node = False
    ops = CompactionOps(cluster=MagicMock(), node=db_node)
    ops.compaction_manager_client = MagicMock()
    return ops


def test_polling_watcher_stops_the_running_compaction(compaction_ops):
    """The stop function runs once the node runs the compaction of the table, quoted names included."""
    compaction_ops.compaction_manager_client.get_compactions.side_effect = [
        [{"task_type": "COMPACTION", "ks": "ks1", "cf": "MixedCase"}],
        [{"task_type": "SCRUB", "ks": "ks1", "cf": "MixedCase"}],
    ]
    stop_func = MagicMock(return_value="stopped")

    result = compaction_ops.stop_on_compaction_running(
        compaction_type="SCRUB",
        keyspace="ks1",
        cf='"MixedCase"',
        timeout=5,
        stop_func=stop_func,
        trigger_done=threading.Event(),
        poll_interval=0,
    )

    assert result == "stopped"
    stop_func.assert_called_once_with()


def test_polling_watcher_returns_none_when_the_trigger_is_done(compaction_ops):
    """A compaction that ended before it was seen running leaves nothing to stop: the watcher returns None."""
    compaction_ops.compaction_manager_client.get_compactions.return_value = []
    trigger_done = threading.Event()
    trigger_done.set()
    stop_func = MagicMock()

    result = compaction_ops.stop_on_compaction_running(
        compaction_type="SCRUB",
        keyspace="ks1",
        cf="tbl1",
        timeout=5,
        stop_func=stop_func,
        trigger_done=trigger_done,
        poll_interval=0,
    )

    assert result is None
    stop_func.assert_not_called()


def test_polling_watcher_fails_when_the_compaction_never_runs(compaction_ops):
    """A trigger still running at the timeout with no compaction of the table seen fails the watcher."""
    compaction_ops.compaction_manager_client.get_compactions.return_value = [
        {"task_type": "SCRUB", "ks": "ks1", "cf": "other"}
    ]
    stop_func = MagicMock()

    with pytest.raises(TimeoutError, match="No SCRUB compaction of ks1.tbl1 ran on node1 within 0.2s"):
        compaction_ops.stop_on_compaction_running(
            compaction_type="SCRUB",
            keyspace="ks1",
            cf="tbl1",
            timeout=0.2,
            stop_func=stop_func,
            trigger_done=threading.Event(),
            poll_interval=0.05,
        )

    stop_func.assert_not_called()
