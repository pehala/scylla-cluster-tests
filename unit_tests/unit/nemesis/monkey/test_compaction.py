"""Tests for sdcm.nemesis.monkey.compaction module."""

from contextlib import nullcontext
from unittest.mock import ANY, MagicMock, call, patch

import pytest

from sdcm.exceptions import UnsupportedNemesis, WatcherCallableException
from sdcm.nemesis.monkey.compaction import (
    CorruptThenScrubMonkey,
    MajorCompactionMonkey,
    StartStopMajorCompaction,
    StartStopScrubCompaction,
    StartStopValidationCompaction,
)
from sdcm.rest.remote_curl_client import ScyllaApiException

MODULE = "sdcm.nemesis.monkey.compaction"
COMMON_MODULE = "sdcm.nemesis.utils.common"

pytestmark = pytest.mark.usefixtures("events")


@pytest.fixture()
def runner(base_runner):
    """``base_runner`` with one non-system table and two test keyspaces."""
    base_runner.cluster.get_non_system_ks_cf_list.return_value = ["ks1.tbl1"]
    base_runner.cluster.get_test_keyspaces.return_value = ["ks1", "ks2"]
    return base_runner


@pytest.fixture()
def compaction_ops():
    """The ``CompactionOps`` of the target node, its REST and nodetool calls mocked."""
    with patch(f"{MODULE}.CompactionOps") as mock_compaction_ops:
        yield mock_compaction_ops.return_value


@pytest.fixture(autouse=True)
def mock_adaptive_timeout():
    """Patch adaptive_timeout for all tests so nodetool calls go through."""
    with (
        patch(f"{MODULE}.adaptive_timeout") as mock_timeout,
        patch(f"{COMMON_MODULE}.adaptive_timeout", mock_timeout),
    ):
        mock_timeout.return_value.__enter__ = MagicMock()
        mock_timeout.return_value.__exit__ = MagicMock(return_value=False)
        yield mock_timeout


@pytest.fixture(autouse=True)
def mock_clear():
    """Stub ``clear_snapshots``, which runs nodetool on the nodes."""
    with patch(f"{MODULE}.clear_snapshots") as mock_clear:
        yield mock_clear


@pytest.mark.parametrize(
    ("monkey_class", "trigger", "watch_for", "stop", "clears_snapshots"),
    [
        pytest.param(
            StartStopMajorCompaction,
            "trigger_major_compaction",
            "User initiated compaction started on behalf of",
            "stop_major_compaction",
            False,
            id="major",
        ),
        pytest.param(
            StartStopValidationCompaction,
            "trigger_validation_compaction",
            "Scrubbing ",
            "stop_validation_compaction",
            True,
            id="validation",
        ),
    ],
)
def test_start_stop_compaction_seen_in_log(
    runner, compaction_ops, mock_clear, monkey_class, trigger, watch_for, stop, clears_snapshots
):
    """The major and validation nemeses start their compaction, stop it once it is logged, and clear the scrub snapshots."""
    monkey_class(runner).disrupt()

    getattr(compaction_ops, trigger).assert_called_once_with(keyspace="ks1", cf="tbl1")
    compaction_ops.stop_on_user_compaction_logged.assert_called_once_with(
        node=runner.target_node,
        mark=runner.target_node.mark_log.return_value,
        watch_for=watch_for,
        timeout=360,
        stop_func=getattr(compaction_ops, stop),
    )
    if clears_snapshots:
        mock_clear.assert_called_once_with([runner.target_node], "pre-scrub-", "ks1", "tbl1")
    else:
        mock_clear.assert_not_called()


def test_start_stop_scrub_compaction(runner, compaction_ops, mock_clear):
    """The scrub nemesis starts a scrub of the picked table, stops it once the node runs it, and clears its snapshot.

    Scylla logs the start of a scrub at debug level only, so it is found in the node's compaction tasks.
    """
    StartStopScrubCompaction(runner).disrupt()

    compaction_ops.trigger_scrub_compaction.assert_called_once_with(keyspace="ks1", cf="tbl1")
    compaction_ops.stop_on_compaction_running.assert_called_once_with(
        compaction_type="SCRUB",
        keyspace="ks1",
        cf="tbl1",
        timeout=360,
        stop_func=compaction_ops.stop_scrub_compaction,
        trigger_done=ANY,
    )
    assert compaction_ops.stop_on_compaction_running.call_args.kwargs["trigger_done"].is_set()
    mock_clear.assert_called_once_with([runner.target_node], "pre-scrub-", "ks1", "tbl1")


@pytest.mark.parametrize(
    ("failing_call", "expectation"),
    [
        pytest.param("trigger_major_compaction", nullcontext(), id="interrupted-trigger-is-tolerated"),
        pytest.param(
            "stop_on_user_compaction_logged",
            pytest.raises(WatcherCallableException),
            id="failed-watcher-fails-the-nemesis",
        ),
    ],
)
def test_start_stop_compaction_failures(runner, compaction_ops, failing_call, expectation):
    """The trigger call may fail once its compaction is stopped, but a watcher that did not stop it fails the nemesis."""
    getattr(compaction_ops, failing_call).side_effect = TimeoutError("timed out")

    with expectation:
        StartStopMajorCompaction(runner).disrupt()


@pytest.mark.parametrize(
    ("trigger_error", "expectation"),
    [
        pytest.param(None, nullcontext(), id="compaction-ended-first-passes"),
        pytest.param(
            ScyllaApiException("HTTP 500"),
            pytest.raises(WatcherCallableException, match="No compaction was stopped and its trigger failed"),
            id="rejected-compaction-fails-the-nemesis",
        ),
    ],
)
def test_start_stop_compaction_nothing_to_stop(runner, compaction_ops, trigger_error, expectation):
    """With no running compaction to stop, the nemesis passes if the trigger succeeded and fails if it failed."""
    compaction_ops.stop_on_compaction_running.return_value = None
    compaction_ops.trigger_scrub_compaction.side_effect = trigger_error

    with expectation:
        StartStopScrubCompaction(runner).disrupt()


def test_start_stop_compaction_unsupported_without_tables(runner, compaction_ops):
    """With no non-system table to compact, the nemesis is skipped before any compaction is started."""
    runner.cluster.get_non_system_ks_cf_list.return_value = []

    with pytest.raises(UnsupportedNemesis, match="No non-system keyspaces"):
        StartStopMajorCompaction(runner).disrupt()

    compaction_ops.trigger_major_compaction.assert_not_called()


def test_corrupt_then_scrub(runner, mock_clear):
    """Every test keyspace is scrubbed with --skip-corrupted and its pre-scrub snapshots are cleared."""
    CorruptThenScrubMonkey(runner).disrupt()

    assert runner.target_node.run_nodetool.call_args_list == [
        call("scrub", args="--skip-corrupted ks1"),
        call("scrub", args="--skip-corrupted ks2"),
    ]
    assert mock_clear.call_args_list == [
        call([runner.target_node], "pre-scrub-", "ks1"),
        call([runner.target_node], "pre-scrub-", "ks2"),
    ]


def test_major_compaction(runner):
    """The nemesis runs nodetool compact on the target node."""
    MajorCompactionMonkey(runner).disrupt()

    runner.target_node.run_nodetool.assert_called_once_with("compact")
