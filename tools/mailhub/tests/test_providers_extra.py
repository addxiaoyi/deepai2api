"""Tests for the three new providers: icloud, mailhub, authinbox."""

from __future__ import annotations

import json

import httpx
import pytest

from mailhub.providers_extra import (
    AuthInboxProvider,
    IcloudMailProvider,
    MailHubProvider,
)


def _client(handler):
    return httpx.MockTransport(handler)


def test_icloud_acquire():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/pool/claim"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "leases": [
                            {
                                "id": "lease-1",
                                "mailbox": {
                                    "email": "abc@icloud.com",
                                    "api_key": "key-1",
                                },
                            }
                        ]
                    }
                },
            )
        return httpx.Response(404)

    provider = IcloudMailProvider(
        base="https://api.icloud.com",
        pool_key="pool-key",
        transport=_client(handler),
    )
    box = provider.acquire()
    assert box.address == "abc@icloud.com"
    assert box.token == "key-1"


def test_mailhub_acquire():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/inbox"):
            return httpx.Response(200, json={"id": "box-1", "address": "abc@mailhub"})
        return httpx.Response(404)

    provider = MailHubProvider(
        base="http://localhost:3100",
        api_key="api-key",
        transport=_client(handler),
    )
    box = provider.acquire()
    assert box.address == "abc@mailhub"
    assert box.token == "box-1"


def test_authinbox_acquire():
    provider = AuthInboxProvider(
        base="https://authinbox.workers.dev",
        api_key="api-key",
        domain="example.com",
    )
    box = provider.acquire()
    assert box.address.endswith("@example.com")


def test_authinbox_wait_code():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/mcp"):
            body = json.loads(request.content)
            if body["method"] == "initialize":
                return httpx.Response(200, json={"result": {}})
            if body["method"] == "tools/call":
                return httpx.Response(
                    200,
                    json={"result": {"content": [{"type": "text", "text": json.dumps({"code": "123456"})}]}},
                )
        return httpx.Response(404)

    provider = AuthInboxProvider(
        base="https://authinbox.workers.dev",
        api_key="api-key",
        domain="example.com",
        transport=_client(handler),
    )
    assert provider.wait_code("abc@example.com", timeout=10) == "123456"