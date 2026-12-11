import logging
import threading
import time
from typing import Callable, NamedTuple, Optional, Union

from fabric.runners import Result

from sdcm.cluster import BaseCluster, BaseNode, BaseScyllaCluster
from sdcm.rest.compaction_manager_client import CompactionManagerClient
from sdcm.rest.storage_service_client import StorageServiceClient

LOGGER = logging.getLogger(__name__)


class CompactionTypes(NamedTuple):
    COMPACTION: str = "COMPACTION"
    CLEANUP: str = "CLEANUP"
    SCRUB: str = "SCRUB"
    RESHAPE: str = "RESHAPE"
    UPGRADE: str = "UPGRADE"


class ScrubModes(NamedTuple):
    ABORT: str = "ABORT"
    SKIP: str = "SKIP"
    SEGREGATE: str = "SEGREGATE"
    VALIDATE: str = "VALIDATE"


class NodetoolCommands(NamedTuple):
    flush: str = "flush"
    stop_major_compaction: str = "stop COMPACTION"
    stop_scrub_compaction: str = "stop SCRUB"
    stop_upgrade_compaction: str = "stop UPGRADE"
    stop_reshape_compaction: str = "stop RESHAPE"


class CompactionOps:
    NODETOOL_CMD = NodetoolCommands()
    SCRUB_MODES = ScrubModes()

    def __init__(self, cluster: Union[BaseCluster, BaseScyllaCluster], node: Optional[BaseNode] = None):
        self.cluster = cluster
        self.node = node if node and not node._is_zero_token_node else self.cluster.data_nodes[0]
        self.storage_service_client = StorageServiceClient(node=self.node)
        self.compaction_manager_client = CompactionManagerClient(node=self.node)

    def trigger_major_compaction(self, keyspace: str = "keyspace1", cf: str = "standard1") -> Result:
        return self.storage_service_client.compact_ks_cf(keyspace=keyspace, cf=cf)

    def trigger_scrub_compaction(
        self, keyspace: str = "keyspace1", cf: str = "standard1", scrub_mode: Optional[str] = None
    ) -> Result:
        params = {"keyspace": keyspace, "cf": cf, "scrub_mode": scrub_mode}

        return self.storage_service_client.scrub_ks_cf(**params, fail_on_http_error=True)

    def trigger_validation_compaction(self, keyspace: str = "keyspace1", cf: str = "standard1") -> Result:
        return self.storage_service_client.scrub_ks_cf(keyspace=keyspace, cf=cf, scrub_mode=self.SCRUB_MODES.VALIDATE)

    def trigger_upgrade_compaction(self, keyspace: str = "keyspace1", cf: str = "standard1") -> Result:
        return self.storage_service_client.upgrade_sstables(keyspace=keyspace, cf=cf)

    def trigger_flush(self):
        self.node.run_nodetool(self.NODETOOL_CMD.flush)

    def stop_major_compaction(self) -> Result:
        LOGGER.info("Stopping major compaction with <nodetool stop>")
        return self._stop_compaction(self.NODETOOL_CMD.stop_major_compaction)

    def stop_scrub_compaction(self) -> Result:
        return self._stop_compaction(self.NODETOOL_CMD.stop_scrub_compaction)

    def stop_upgrade_compaction(self) -> Result:
        return self._stop_compaction(self.NODETOOL_CMD.stop_upgrade_compaction)

    def stop_reshape_compaction(self) -> Result:
        return self._stop_compaction(self.NODETOOL_CMD.stop_reshape_compaction)

    def stop_validation_compaction(self) -> Result:
        return self.stop_scrub_compaction()

    def disable_autocompaction_on_ks_cf(self, node: BaseNode, keyspace: str = "", cf: Optional[str] = ""):
        node = node if node else self.node
        node.run_nodetool(f"disableautocompaction {keyspace} {cf}")

    def _stop_compaction(self, nodetool_cmd: str) -> Result:
        LOGGER.info("Stopping compaction with nodetool %s", nodetool_cmd)
        return self.node.run_nodetool(nodetool_cmd)

    @staticmethod
    def stop_on_user_compaction_logged(
        node: BaseNode, watch_for: str, timeout: int, stop_func: Callable, mark: Optional[int] = None
    ) -> Result:
        """Follow the node's system log from ``mark``, call ``stop_func`` once a line contains ``watch_for``
        and return its result.

        Raises TimeoutError when no complete log line contains ``watch_for`` within ``timeout`` seconds.
        """
        LOGGER.info("Starting to watch for user compaction logged...")
        start_time = time.time()
        with open(node.system_log, encoding="utf-8") as log_file:
            if mark:
                log_file.seek(mark)

            pending_line = ""
            while time.time() - start_time < timeout:
                pending_line += log_file.readline()
                if not pending_line.endswith("\n"):
                    # end of the log, or a line still being written: wait for Scylla to log more
                    time.sleep(0.5)
                    continue
                line, pending_line = pending_line, ""

                if watch_for in line:
                    func_return = stop_func()
                    LOGGER.info("Grepped expression found: %s in log line %s", watch_for, line)
                    return func_return

        raise TimeoutError(f"'{watch_for}' was not logged by {node.name} within {timeout}s")

    def stop_on_compaction_running(
        self,
        compaction_type: str,
        keyspace: str,
        cf: str,
        timeout: int,
        stop_func: Callable,
        trigger_done: threading.Event,
        poll_interval: float = 1,
    ) -> Result | None:
        """Poll the node's compaction tasks, call ``stop_func`` once a ``compaction_type`` task of ``keyspace.cf``
        shows up and return its result.

        Returns None when the trigger is done (``trigger_done`` is set) and the poll that follows finds no
        such task: the compaction ended before it could be stopped.
        Raises TimeoutError when neither happens within ``timeout`` seconds.
        """
        keyspace, cf = keyspace.strip('"'), cf.strip('"')
        start_time = time.time()
        while time.time() - start_time < timeout:
            trigger_was_done = trigger_done.is_set()
            for task in self.compaction_manager_client.get_compactions():
                if (task["task_type"], task["ks"], task["cf"]) == (compaction_type, keyspace, cf):
                    LOGGER.info("%s compaction of %s.%s is running, stopping it", compaction_type, keyspace, cf)
                    return stop_func()
            if trigger_was_done:
                return None
            time.sleep(poll_interval)

        raise TimeoutError(
            f"No {compaction_type} compaction of {keyspace}.{cf} ran on {self.node.name} within {timeout}s"
        )


class StartStopCompactionArgs(NamedTuple):
    """
    NamedTuple for passing around common arguments
    in the start-stop compaction tests.
    """

    keyspace: str
    columnfamily: str
    timeout: int
    target_node: BaseNode
    compaction_ops: CompactionOps


COMPACTION_TYPES = CompactionTypes()
