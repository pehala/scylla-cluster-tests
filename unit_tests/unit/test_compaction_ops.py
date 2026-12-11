"""Tests for the user compaction log watcher of sdcm.utils.compaction_ops."""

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
