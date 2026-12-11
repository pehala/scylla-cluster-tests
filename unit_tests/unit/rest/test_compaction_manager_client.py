# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
#
# See LICENSE for more details.
#
# Copyright (c) 2022 ScyllaDB


from functools import partial
from types import SimpleNamespace

from sdcm.remote.libssh2_client import Result
from sdcm.rest.compaction_manager_client import CompactionManagerClient


def test_compaction_manager_stop_compaction(fake_node):
    """stop_compaction() POSTs to stop_compaction with the compaction type upper-cased."""
    client = CompactionManagerClient(fake_node)
    result = partial(client.stop_compaction, compaction_type="reshape")()

    assert result.stdout == (
        "curl -v --retry 5 --retry-max-time 300 --connect-timeout 10"
        ' -X POST "http://localhost:10000/compaction_manager/stop_compaction?type=RESHAPE"'
    )


def test_compaction_manager_get_compactions(fake_node, monkeypatch):
    """get_compactions() GETs compactions, failing on an HTTP error, and returns the parsed tasks."""
    tasks = '[{"id": "a1", "ks": "ks1", "cf": "tbl1", "task_type": "SCRUB", "unit": "keys"}]'
    commands = []

    def run(cmd, timeout, retry):
        commands.append(cmd)
        return Result(stdout=tasks, stderr="", exited=0)

    monkeypatch.setattr(type(fake_node), "remoter", property(lambda self: SimpleNamespace(run=run)))

    assert CompactionManagerClient(fake_node).get_compactions() == [
        {"id": "a1", "ks": "ks1", "cf": "tbl1", "task_type": "SCRUB", "unit": "keys"}
    ]
    assert commands == [
        "curl -v --fail --retry 5 --retry-max-time 300 --connect-timeout 10"
        ' -X GET "http://localhost:10000/compaction_manager/compactions"'
    ]
