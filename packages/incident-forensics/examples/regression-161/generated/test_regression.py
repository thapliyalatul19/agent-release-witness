# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Generated regression test. Run with python -m pytest from your project environment.

The saved replies drive a local FunctionModel. The target supplies the application
and isolated test dependencies. The assertion receives the application result and
the actual outbound message histories observed at each model request.
"""
import asyncio
from copy import deepcopy
from importlib import import_module
import inspect
import ipaddress
import json
from pathlib import Path
import socket


TARGET = 'issue161_case:run_case'
ASSERTION = 'issue161_case:assert_case'
ALLOW_REQUEST_BOUNDARY = True


def _load(reference):
    module, name = reference.split(":")
    return getattr(import_module(module), name)


def _resolve(value):
    if inspect.isawaitable(value):
        async def wait_for_value():
            return await value
        return asyncio.run(wait_for_value())
    return value


def _block_network(monkeypatch):
    """Keep normal Python socket traffic local, including Windows asyncio's wakeup sockets."""
    def local_host(host, family=socket.AF_UNSPEC):
        if isinstance(host, bytes):
            host = host.decode("ascii")
        if isinstance(host, str) and host.lower().rstrip(".") == "localhost":
            return "::1" if family == socket.AF_INET6 else "127.0.0.1"
        try:
            if ipaddress.ip_address(host).is_loopback:
                return host
        except ValueError:
            pass
        raise AssertionError("Offline replay attempted external network I/O; supply an isolated dependency")

    def local_address(sock, address):
        return (local_host(address[0], sock.family), *address[1:])

    def guard_socket(name, method):
        def guarded(sock, *args, **kwargs):
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                if name in ("connect", "connect_ex"):
                    args = (local_address(sock, args[0]), *args[1:])
                elif name == "sendto":
                    args = (*args[:-1], local_address(sock, args[-1]))
                elif name == "sendmsg" and len(args) == 4:
                    args = (*args[:-1], local_address(sock, args[-1]))
                else:
                    local_address(sock, sock.getpeername())
            return method(sock, *args, **kwargs)
        return guarded

    for name in ("connect", "connect_ex", "sendto", "send", "sendall", "sendmsg"):
        method = getattr(socket.socket, name, None)
        if method is not None:
            monkeypatch.setattr(socket.socket, name, guard_socket(name, method))

    getaddrinfo = socket.getaddrinfo

    def resolve_local(host, port, family=0, type=0, proto=0, flags=0):
        return getaddrinfo(local_host(host, family), port, family, type, proto, flags)

    monkeypatch.setattr(socket, "getaddrinfo", resolve_local)
    for name in ("gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
        method = getattr(socket, name)
        monkeypatch.setattr(socket, name, lambda host, fn=method: fn(local_host(host)))


class _EndOfCapture(Exception):
    """A user-selected observation point immediately before the next model response."""


def _responses(case):
    from pydantic_ai import messages

    if case["format"] == "pydantic-ai-legacy":
        name = "MessagesTypeAdapter"
    elif case["format"] == "pydantic-ai":
        name = "ModelMessagesTypeAdapter"
    else:
        raise ValueError("Unknown replay fixture format")
    adapter = getattr(messages, name, None)
    if adapter is None:
        raise RuntimeError(f"This history requires a Pydantic AI version with messages.{name}")
    return adapter.validate_python(case["responses"])


def _output_value(result):
    if callable(getattr(result, "all_messages", None)) and hasattr(result, "output"):
        result = result.output
    elif callable(getattr(result, "all_messages", None)) and hasattr(result, "data"):
        result = result.data
    if hasattr(result, "model_dump"):
        return result.model_dump(mode="json")
    return result


def test_regression(monkeypatch):
    if not __debug__:
        raise RuntimeError("Run pytest without Python -O so application assertions are active")
    _block_network(monkeypatch)
    from pydantic_ai import models
    from pydantic_ai.models.function import FunctionModel

    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", False)
    case = json.loads(Path(__file__).with_name("replay.json").read_text(encoding="utf-8"))
    replies = _responses(case)
    requests = []
    consumed = 0
    overran = False

    async def recorded_model(messages, _info):
        nonlocal consumed, overran
        # The framework may append to the supplied list after request() returns.
        if ASSERTION is not None:
            requests.append(deepcopy(list(messages)))
        if consumed == len(replies):
            if ALLOW_REQUEST_BOUNDARY and not overran:
                overran = True
                raise _EndOfCapture()
            overran = True
            raise AssertionError("Application requested an unrecorded model response")
        response = replies[consumed]
        consumed += 1
        return response

    run_case = _load(TARGET)
    try:
        result = _resolve(run_case(FunctionModel(recorded_model), case["prompt"]))
    except _EndOfCapture:
        if not ALLOW_REQUEST_BOUNDARY or not overran:
            raise
        result = None
    else:
        if overran:
            raise AssertionError("Application intercepted an unrecorded model request")
    if consumed != len(replies):
        raise AssertionError(f"Application consumed {consumed} of {len(replies)} recorded model responses")

    if ASSERTION is not None:
        returned = _resolve(_load(ASSERTION)(result, requests))
        if returned is not None:
            raise AssertionError("Assertion hook must raise on failure and return None on success")
    else:
        observed = _output_value(result)
        expected = case["expected_output"]
        # JSON encoding preserves the distinction between true, 1 and "1".
        assert json.dumps(observed, sort_keys=True, allow_nan=False) == json.dumps(
            expected, sort_keys=True, allow_nan=False
        ), f"Expected {expected!r}, got {observed!r}"
