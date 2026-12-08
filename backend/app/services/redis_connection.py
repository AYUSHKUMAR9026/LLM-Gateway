"""Redis TCP connections whose connect deadline includes hostname resolution."""

import socket
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, cast

from redis.connection import Connection, SSLConnection


class DeadlineConnection(Connection):
    def __init__(self, *, resolver: ThreadPoolExecutor, **options: Any) -> None:
        cast(Callable[..., None], super().__init__)(**options)
        self.resolver = resolver

    def _connect(self) -> socket.socket:
        timeout = self.socket_connect_timeout or 0.025
        deadline = time.monotonic() + timeout
        resolution = self.resolver.submit(
            socket.getaddrinfo, self.host, self.port, self.socket_type, socket.SOCK_STREAM
        )
        try:
            addresses = resolution.result(timeout=timeout)
        except TimeoutError:
            # An OS lookup already running is bounded in count; remove queued lookups.
            resolution.cancel()
            raise
        failure: OSError = OSError("Redis hostname has no addresses")
        for family, kind, protocol, _, address in addresses:
            connection = socket.socket(family, kind, protocol)
            try:
                connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                if self.socket_keepalive:
                    connection.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                    for option, value in self.socket_keepalive_options.items():
                        connection.setsockopt(socket.IPPROTO_TCP, option, value)
                connection.settimeout(max(0.000001, deadline - time.monotonic()))
                connection.connect(address)
                connection.settimeout(self.socket_timeout)
                return connection
            except OSError as error:
                failure = error
                connection.close()
        raise failure


class DeadlineSSLConnection(SSLConnection, DeadlineConnection):
    """Retain Redis TLS validation and SNI using the configured hostname."""
