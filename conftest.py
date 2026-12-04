"""Offline guard for the whole test suite: any attempt to reach a host other than loopback fails at once.

Loopback stays allowed (a local Qdrant answers there, and the tests that need it read it only). Anything else raises before a
packet leaves the machine, so a test can never spend OpenAI or other paid quota, nor fetch a file, by accident. A test that
really needs a network does not belong in the default suite.
"""

from __future__ import annotations

import socket

_LOOPBACK_NAMES = {"", "localhost", "0.0.0.0", "::1"}
_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex
_real_getaddrinfo = socket.getaddrinfo


def _is_loopback(host) -> bool:
    return isinstance(host, str) and (host in _LOOPBACK_NAMES or host.startswith("127."))


def _guarded_connect(self, address):
    host = address[0] if isinstance(address, tuple) else str(address)
    if not _is_loopback(host):
        raise OSError(f"network blocked in tests: connection to {host} (only loopback is allowed)")
    return _real_connect(self, address)


def _guarded_connect_ex(self, address):
    host = address[0] if isinstance(address, tuple) else str(address)
    if not _is_loopback(host):
        raise OSError(f"network blocked in tests: connection to {host} (only loopback is allowed)")
    return _real_connect_ex(self, address)


def _guarded_getaddrinfo(host, port, *args, **kwargs):
    if not _is_loopback(host):
        raise socket.gaierror(f"network blocked in tests: DNS lookup for {host}")
    return _real_getaddrinfo(host, port, *args, **kwargs)


def pytest_configure(config) -> None:
    socket.socket.connect = _guarded_connect
    socket.socket.connect_ex = _guarded_connect_ex
    socket.getaddrinfo = _guarded_getaddrinfo


def pytest_unconfigure(config) -> None:
    socket.socket.connect = _real_connect
    socket.socket.connect_ex = _real_connect_ex
    socket.getaddrinfo = _real_getaddrinfo
