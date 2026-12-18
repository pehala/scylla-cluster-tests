"""Unit tests for the stress commands StressLoadOperations hands to the loaders."""

from unittest.mock import MagicMock, patch

import pytest

from sdcm.mgmt.operations import StressLoadOperations


def make_stress_load_ops(params: dict) -> StressLoadOperations:
    """Builds StressLoadOperations around params, with the loaders mocked out."""
    ops = StressLoadOperations.__new__(StressLoadOperations)
    ops.params = params
    ops.log = MagicMock()
    ops._run_all_stress_cmds = MagicMock(side_effect=lambda queue, params: queue.append(MagicMock()))
    return ops


@pytest.mark.parametrize(
    "stress_cmd",
    [
        ["cassandra-stress write cl=QUORUM duration=1m"],
        ["cassandra-stress write cl=QUORUM duration=1m", "cassandra-stress read cl=QUORUM duration=30s"],
    ],
)
def test_generate_load_runs_every_stress_cmd_on_keyspace(stress_cmd):
    """_generate_load passes all of stress_cmd and the keyspace to the loaders, and returns the first thread."""
    ops = make_stress_load_ops({"stress_cmd": stress_cmd})
    with patch("sdcm.mgmt.operations.time.sleep"):
        thread = ops._generate_load(keyspace_name="test_ks")

    queue, params = ops._run_all_stress_cmds.call_args.args
    assert params == {"stress_cmd": stress_cmd, "keyspace_name": "test_ks", "round_robin": False}
    assert thread is queue[0]


@pytest.mark.parametrize(
    "n_db_nodes,n_loaders,expected_threads",
    [
        ([3], [1], 43998),
        ([3, 3], [2], 43998),
        ([2], [3], 9777),
    ],
)
def test_generate_background_read_load_throttles_every_cmd_per_loader(n_db_nodes, n_loaders, expected_threads):
    """Each read command gets 14666 ops/s per DB node, split evenly across the loaders."""
    stress_read_cmd = [
        "cassandra-stress read -rate threads=<THROTTLE_PLACE_HOLDER>",
        "cassandra-stress mixed -rate threads=<THROTTLE_PLACE_HOLDER>",
    ]
    ops = make_stress_load_ops({"stress_read_cmd": stress_read_cmd, "n_db_nodes": n_db_nodes, "n_loaders": n_loaders})
    with patch("sdcm.mgmt.operations.time.sleep"):
        ops.generate_background_read_load()

    _, params = ops._run_all_stress_cmds.call_args.args
    assert params["stress_cmd"] == [
        f"cassandra-stress read -rate threads={expected_threads}",
        f"cassandra-stress mixed -rate threads={expected_threads}",
    ]
