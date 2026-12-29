"""Tests never reach the network: only loopback connections (a local test server) are allowed."""

import socket

import pytest

_LOOPBACK = ("127.0.0.1", "::1", "localhost")


def _host(address) -> str:
    return address[0] if isinstance(address, tuple) else str(address)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    connect = socket.socket.connect
    create_connection = socket.create_connection
    getaddrinfo = socket.getaddrinfo

    def refuse(host):
        if host not in _LOOPBACK:
            raise RuntimeError(f"tests must not use the network ({host})")

    def guarded_connect(self, address):
        refuse(_host(address))
        return connect(self, address)

    def guarded_create(address, *args, **kwargs):
        refuse(_host(address))
        return create_connection(address, *args, **kwargs)

    def guarded_getaddrinfo(host, *args, **kwargs):
        refuse(host)
        return getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "create_connection", guarded_create)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
