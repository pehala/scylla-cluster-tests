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
# Copyright (c) 2026 ScyllaDB

"""Tests for the main-process publisher of sdcm.db_log_reader.DbLogReader: nemesis labels and its lifecycle."""

import json
import multiprocessing
import os
import signal

import pytest

from sdcm.db_log_reader import DbLogReader
from sdcm.sct_events.database import SYSTEM_ERROR_EVENTS_PATTERNS, DatabaseLogEvent
from sdcm.sct_events.nemesis import DisruptionEvent
from sdcm.wait import wait_for
from unit_tests.lib.dummy_remote import DummyRemote
from unit_tests.lib.events_utils import EventsUtilsMixin
from unit_tests.lib.fake_cluster import DummyNode

NEMESIS_CHANGES = pytest.mark.parametrize(
    "running_at_fork, running_now",
    [
        pytest.param(["old"], ["new"], id="another-nemesis-since-fork"),
        pytest.param(["old"], [], id="nemesis-ended-since-fork"),
        pytest.param([], ["new"], id="forked-before-any-nemesis"),
        pytest.param(["old"], ["new1", "new2"], id="parallel-nemeses"),
    ],
)


class BrokenInTransit:
    """An object that fails to unpickle on the publisher side of the queue."""

    def __reduce__(self):
        return int, ("not a number",)


@pytest.fixture
def error_line():
    """A system log line that DbLogReader turns into a DATABASE_ERROR event."""
    return "2026-12-12T10:00:23.692 node-7  !ERR | scylla[9533]  [shard 0:strm] raft_topology - Decommission failed"


@pytest.fixture
def error_event(error_line):
    """The DATABASE_ERROR event the reader process builds from error_line, as it puts it on events_queue."""
    event = DatabaseLogEvent.DATABASE_ERROR().clone().add_info(node="n1", line=error_line, line_number=1)
    event.dont_publish()
    return event


@pytest.fixture
def raw_events_log():
    """Start the real events device and return its raw log.

    The real device, unlike the fake one, also logs events published from the forked reader process,
    so on code that publishes there a test fails on the label, not on a missing event.
    """
    EventsUtilsMixin.setup_events_processes(events_device=False, events_main_device=True, registry_patcher=True)
    yield EventsUtilsMixin.events_main_device.raw_events_log
    EventsUtilsMixin.teardown_events_processes()


@pytest.fixture
def database_errors(raw_events_log):
    """Callable returning the DATABASE_ERROR events the real events device logged so far."""

    def read():
        if not raw_events_log.exists():
            return []
        events = [json.loads(line) for line in raw_events_log.read_text().splitlines()]
        return [event for event in events if event["type"] == "DATABASE_ERROR"]

    return read


@pytest.fixture
def system_log(tmp_path):
    """An empty system log for the reader to follow."""
    path = tmp_path / "system.log"
    path.touch()
    return path


@pytest.fixture
def decoding_queue(request):
    """The backtrace decoding queue of the reader: a real one when the test parametrizes it with True, else None."""
    return multiprocessing.Queue() if getattr(request, "param", False) else None


@pytest.fixture
def reader(system_log, decoding_queue):
    """A DbLogReader of node n1 following system_log, not started; stopped after the test if it was started."""
    db_log_reader = DbLogReader(
        system_log=str(system_log),
        remoter=None,
        node_name="n1",
        system_event_patterns=SYSTEM_ERROR_EVENTS_PATTERNS,
        decoding_queue=decoding_queue,
        log_lines=False,
    )
    yield db_log_reader
    if db_log_reader.pid is not None:
        db_log_reader.stop()
        db_log_reader.join(timeout=30)
        db_log_reader.publisher.join(timeout=30)


@pytest.fixture
def reader_forked_before_nemesis_change(reader, running_at_fork, running_now):
    """The reader, started while `running_at_fork` ran; since then those nemeses ended and `running_now` began."""
    nemeses_at_fork = [
        DisruptionEvent(node="n1", nemesis_name=name, publish_event=False).begin_event() for name in running_at_fork
    ]
    reader.start()
    for nemesis in nemeses_at_fork:
        nemesis.end_event()
    for name in running_now:
        DisruptionEvent(node="n1", nemesis_name=name, publish_event=False).begin_event()
    return reader


@pytest.fixture
def reader_with_unreceivable_event(reader, error_event):
    """The reader with an item that fails to unpickle queued before error_event."""
    reader.events_queue.put(BrokenInTransit())
    reader.events_queue.put({"event": error_event, "build_id": None})
    return reader


@pytest.fixture
def node_with_draining_publisher(tmp_path, reader, error_event):
    """A node whose reader process is not alive, while its publisher thread still has error_event to publish."""
    node = DummyNode(name="n1", parent_cluster=None, base_logdir=str(tmp_path))
    node.remoter = DummyRemote()
    reader.events_queue.put({"event": error_event, "build_id": None})
    reader.publisher.start()
    node._db_log_reader_thread = reader
    yield node
    reader.publisher.join(timeout=30)


def nemesis_names(subcontext: list[dict]) -> list[str]:
    """Return the nemesis names of an event subcontext."""
    return [nemesis["nemesis_name"] for nemesis in subcontext]


@NEMESIS_CHANGES
def test_published_event_names_nemeses_running_now(
    database_errors, reader_forked_before_nemesis_change, system_log, error_line, running_now
):
    """An event names the nemeses running when its line is read, not those running when the reader was forked."""
    system_log.write_text(f"{error_line}\n")

    events = wait_for(database_errors, timeout=30, step=0.1)
    assert [nemesis_names(event["subcontext"]) for event in events] == [running_now]


@pytest.mark.usefixtures("events_function_scope")
@pytest.mark.parametrize("decoding_queue", [pytest.param(True, id="decoding")], indirect=True)
@NEMESIS_CHANGES
def test_event_sent_to_decoding_names_nemeses_running_now(
    reader_forked_before_nemesis_change, decoding_queue, system_log, error_line, running_now
):
    """An event is labelled before its backtrace is decoded, since decoding can outlast the nemesis."""
    system_log.write_text(f"{error_line}. Backtrace: 0x1 0x2\n")

    sent = decoding_queue.get(timeout=30)
    assert (sent["node"], sent["build_id"], nemesis_names(sent["event"].subcontext)) == ("n1", None, running_now)


def test_publisher_publishes_events_after_one_it_failed_to_receive(
    events_function_scope, reader_with_unreceivable_event, error_line
):
    """An event that can't be received costs only itself, the events queued after it are still published."""
    reader_with_unreceivable_event.publish_events()

    assert [event["line"] for event in events_function_scope.published_events] == [error_line]


@pytest.mark.usefixtures("events_function_scope")
def test_publisher_stops_when_reader_is_killed(reader):
    """The publisher thread ends with its reader process, also when the process is killed."""
    reader.start()

    os.kill(reader.pid, signal.SIGKILL)

    reader.publisher.join(timeout=30)
    assert not reader.publisher.is_alive()


def test_node_teardown_waits_for_publisher_of_exited_reader(
    events_function_scope, node_with_draining_publisher, reader, error_line
):
    """Node teardown returns after the events found by an exited reader are published, not before."""
    node_with_draining_publisher.wait_till_tasks_threads_are_stopped()

    assert not reader.publisher.is_alive()
    assert [event["line"] for event in events_function_scope.published_events] == [error_line]
