"""Addresses at which the test process reaches the ports of docker containers."""

import socket

from cassandra.auth import PlainTextAuthProvider
from cassandra.cluster import Cluster
from cassandra.policies import AddressTranslator

from sdcm.cluster import BaseNode

BRIDGE_CONNECT_TIMEOUT = 2


def container_endpoint(node, port: int) -> tuple[str, int]:
    """Return the host and port at which the test process reaches the container's port.

    The container's bridge IP and port when a TCP connection to them succeeds: inside a container (CI) and on a
    host with a routable docker bridge. Otherwise the host port docker published it on, which is the only way in
    for rootless docker, Docker Desktop and a remote docker daemon.
    """
    try:
        with socket.create_connection((node.internal_ip_address, port), timeout=BRIDGE_CONNECT_TIMEOUT):
            return node.internal_ip_address, port
    except OSError:
        host, published_port = node.get_port(str(port)).rsplit(":", 1)
        return ("127.0.0.1" if host == "0.0.0.0" else host), int(published_port)


class FixedHostTranslator(AddressTranslator):
    """Translates every node address the driver discovers to one host.

    The driver learns the node's address from the node itself, the bridge IP, and reconnects there on the cluster
    port. Through a published port that pair is unreachable, so every address goes to the published host.
    """

    def __init__(self, host: str):
        self.host = host

    def translate(self, addr: str) -> str:
        """Return the fixed host for any discovered address."""
        return self.host


def cql_cluster(node) -> Cluster:
    """Return a driver Cluster for the container's CQL port, authenticating as cassandra."""
    host, port = container_endpoint(node, BaseNode.CQL_PORT)
    return Cluster(
        [host],
        port=port,
        address_translator=FixedHostTranslator(host),
        auth_provider=PlainTextAuthProvider(username="cassandra", password="cassandra"),
    )
