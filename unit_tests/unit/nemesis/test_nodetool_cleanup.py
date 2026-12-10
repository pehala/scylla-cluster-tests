import threading
from unittest.mock import MagicMock, call, patch

import pytest
from invoke import Result

from sdcm.nemesis import NemesisRunner
from sdcm.remote.remote_long_running import CommandStopped
from sdcm.utils.parallel_object import ParallelObjectException
from unit_tests.unit.nemesis import TestRunner, make_mock_node


@pytest.mark.usefixtures("events")
def test_stopped_cleanup_is_stopped_in_scylla():
    """A cleanup stopped by the termination event also runs 'nodetool stop CLEANUP', as Scylla goes on without it."""
    runner = TestRunner()
    runner.termination_event = threading.Event()
    node = make_mock_node()
    node.run_nodetool = MagicMock(
        side_effect=[CommandStopped(result=Result(command="nodetool cleanup")), Result(command="stop CLEANUP")]
    )
    runner.cluster.nodes = [node]

    with patch("sdcm.nemesis.adaptive_timeout"), pytest.raises(ParallelObjectException, match="stopped"):
        NemesisRunner.nodetool_cleanup_on_all_nodes_parallel(runner)

    assert node.run_nodetool.call_args_list == [
        call(sub_cmd="cleanup", long_running=True, retry=0, stop_event=runner.termination_event),
        call("stop CLEANUP", timeout=120, ignore_status=True, retry=0),
    ]
