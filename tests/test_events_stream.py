"""Events requests and push frames over the real server's in-memory JSON-RPC transport."""

from __future__ import annotations

from contextlib import asynccontextmanager

import anyio
import mcp_types
import pytest
from mcp.client._memory import InMemoryTransport
from mcp.shared.message import SessionMessage

from evolution_api_mcp import events, ratelimit, tenant
from evolution_api_mcp.server import build_server
from tests.fakes import program_directory

pytestmark = pytest.mark.anyio

CHAT = "393331234567@s.whatsapp.net"
OTHER_CHAT = "393339876543@s.whatsapp.net"
META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientInfo": {"name": "events-test", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


class EventsHost:
    """Send modern envelopes without a ClientSession consuming extension notifications."""

    def __init__(self, streams):
        self.read, self.write = streams

    async def request(self, method, id=1, **params):
        message = mcp_types.JSONRPCRequest(jsonrpc="2.0", id=id, method=method, params={**params, "_meta": META})
        await self.write.send(SessionMessage(message))

    async def receive(self):
        with anyio.fail_after(0.5):
            message = await self.read.receive()
        assert not isinstance(message, Exception), message
        return message.message.model_dump(by_alias=True, exclude_none=True)


@pytest.fixture
async def host(evo, bound, monkeypatch):
    monkeypatch.setattr(events, "SOURCE_POLL_SECONDS", 0.001)
    monkeypatch.setattr(events, "HOSTED_POLL_SECONDS", 0.001)
    monkeypatch.setattr(events, "MIN_HEARTBEAT_MS", 1)
    monkeypatch.setattr(events, "MAX_HEARTBEAT_MS", 5)
    monkeypatch.setattr(events, "_open_streams", {})
    monkeypatch.setattr(tenant, "_generations", {})
    ratelimit.reset()

    @asynccontextmanager
    async def connect(**connection):
        with bound(evo, **connection):
            async with InMemoryTransport(build_server(mode="local")) as streams:
                yield EventsHost(streams)

    yield connect
    ratelimit.reset()


HOSTED = {"mode": "hosted", "subject": "t1", "max_reads_per_minute": 120}


async def _next_not_heartbeat(client):
    """The next frame that is not a heartbeat (streams keep heartbeating while the test waits)."""
    while True:
        frame = await client.receive()
        if frame.get("method") != "notifications/events/heartbeat":
            return frame


def _row(message_id):
    return {
        "key": {
            "id": message_id,
            "fromMe": False,
            "remoteJid": CHAT,
            "remoteJidAlt": None,
            "participant": None,
            "participantAlt": None,
        },
        "pushName": "Untrusted message name",
        "messageType": "conversation",
        "message": {"conversation": "Hello"},
        "messageTimestamp": 1735689600,
    }


def _polling_messages(evo, baseline, later):
    """Evolution keeps returning the later snapshot, including previously delivered rows."""
    polls = []

    def answer(request):
        polls.append(request)
        rows = baseline if len(polls) == 1 else later
        return 200, {"messages": {"total": len(rows), "pages": 1, "currentPage": 1, "records": rows}}

    evo.on("POST", "/chat/findMessages/inst", handler=answer)
    return polls


async def _through_heartbeats(host, count=2):
    frames = []
    heartbeats = 0
    with anyio.fail_after(0.5):
        while heartbeats < count:
            frame = await host.receive()
            assert frame.get("method") in {
                "notifications/events/event",
                "notifications/events/heartbeat",
            }, frame
            frames.append(frame)
            heartbeats += frame["method"] == "notifications/events/heartbeat"
    return frames


async def test_events_list_exposes_message_filter_schema(host):
    async with host() as client:
        await client.request("events/list")
        reply = await client.receive()
    assert reply["id"] == 1
    (event,) = reply["result"]["events"]
    assert event["name"] == "message.received"
    assert set(event["inputSchema"]["properties"]) == {
        "chats",
        "kind",
        "mentions_me",
        "senders_allow",
        "senders_deny",
        "types_ignore",
    }


async def test_unknown_event_is_not_found(host):
    async with host() as client:
        await client.request("events/stream", name="unknown.event")
        reply = await client.receive()
    assert reply["error"]["code"] == -32023


async def test_invalid_filter_is_invalid_params(host):
    async with host() as client:
        await client.request("events/stream", name="message.received", arguments={"kind": "bogus"})
        reply = await client.receive()
    assert reply["error"]["code"] == -32602
    assert reply["error"]["message"].startswith("Invalid arguments for message.received")


async def test_stream_requires_chats_toolset(host):
    async with host(toolsets=frozenset({"contacts"})) as client:
        await client.request("events/stream", name="message.received")
        reply = await client.receive()
    assert reply["error"]["code"] == -32024


async def test_stream_skips_baseline_and_delivers_new_message_once_with_contact_name(host, evo):
    baseline = _row("already-present")
    new = _row("arrives-later")
    polls = _polling_messages(evo, [baseline], [baseline, new])
    evo.on("POST", "/chat/findContacts/inst", json=[{"remoteJid": CHAT, "pushName": "Saved contact"}])

    async with host() as client:
        await client.request("events/stream", name="message.received", heartbeat_ms=5)
        first = await client.receive()
        assert first["method"] == "notifications/events/active"
        assert first["params"]["_meta"] == {"io.modelcontextprotocol/subscriptionId": 1}
        frames = await _through_heartbeats(client)

    assert len(polls) >= 3  # Baseline, arrival and at least one repeated snapshot.
    delivered = [frame for frame in frames if frame["method"] == "notifications/events/event"]
    (event,) = delivered
    assert event["params"] == {
        "eventId": "arrives-later",
        "name": "message.received",
        "timestamp": "2025-01-01T00:00:00Z",
        "data": {
            "chat_id": CHAT,
            "message_id": "arrives-later",
            "type": "text",
            "timestamp": "2025-01-01T00:00:00Z",
            "is_group": False,
            "sender_name": "Saved contact",
        },
        "_meta": {"io.modelcontextprotocol/subscriptionId": 1},
    }


async def test_stream_does_not_deliver_messages_outside_selected_chats(host, evo):
    polls = _polling_messages(evo, [], [_row("excluded-message")])
    async with host() as client:
        await client.request(
            "events/stream", name="message.received", arguments={"chats": [OTHER_CHAT]}, heartbeat_ms=5
        )
        first = await client.receive()
        assert first["method"] == "notifications/events/active"
        frames = await _through_heartbeats(client)

    assert len(polls) >= 3
    assert all(frame["method"] == "notifications/events/heartbeat" for frame in frames)


async def test_mentions_filter_requires_instance_own_id(host, evo):
    program_directory(evo, instance_row={"name": "inst", "profileName": "Me"})
    async with host() as client:
        await client.request("events/stream", name="message.received", arguments={"mentions_me": True})
        reply = await client.receive()
    assert reply["error"]["code"] == -32602
    assert reply["error"]["message"] == (
        "mentions_me needs this number's own id, which Evolution did not report; start_pairing links the instance."
    )


async def test_hosted_stream_delivers_once_and_counts_each_source_read_against_the_tenant(host, evo):
    baseline = _row("already-present")
    new = _row("arrives-later")
    polls = _polling_messages(evo, [baseline], [baseline, new])
    evo.on("POST", "/chat/findContacts/inst", json=[{"remoteJid": CHAT, "pushName": "Saved contact"}])

    async with host(**HOSTED) as client:
        await client.request("events/stream", name="message.received", heartbeat_ms=5)
        assert (await client.receive())["method"] == "notifications/events/active"
        frames = await _through_heartbeats(client)

    (event,) = [frame for frame in frames if frame["method"] == "notifications/events/event"]
    assert event["params"]["eventId"] == "arrives-later"
    assert event["params"]["data"]["sender_name"] == "Saved contact"
    reads = len(ratelimit._windows[("t1", "read")])
    # Each poll is recorded just before its request; the stream may be cancelled between the two.
    assert len(polls) <= reads <= len(polls) + 1


async def test_a_third_hosted_stream_is_forbidden_while_local_streams_are_not_capped(host, evo):
    _polling_messages(evo, [], [])
    async with host(**HOSTED) as client:
        for stream_id in (1, 2):
            await client.request("events/stream", id=stream_id, name="message.received")
            frame = await _next_not_heartbeat(client)
            assert frame["method"] == "notifications/events/active"
            assert frame["params"]["_meta"] == {"io.modelcontextprotocol/subscriptionId": stream_id}
        await client.request("events/stream", id=3, name="message.received")
        reply = await _next_not_heartbeat(client)
    assert reply["id"] == 3
    assert reply["error"]["code"] == -32024
    assert reply["error"]["message"].startswith("At most 2 event streams")

    async with host() as client:
        for stream_id in (1, 2, 3):
            await client.request("events/stream", id=stream_id, name="message.received")
            frame = await _next_not_heartbeat(client)
            assert frame["method"] == "notifications/events/active"


async def test_forgetting_the_tenant_terminates_its_open_stream(host, evo):
    _polling_messages(evo, [], [])
    async with host(**HOSTED) as client:
        await client.request("events/stream", name="message.received")
        assert (await _next_not_heartbeat(client))["method"] == "notifications/events/active"
        tenant.forget("t1")
        terminated = await _next_not_heartbeat(client)
        response = await _next_not_heartbeat(client)

    assert terminated["method"] == "notifications/events/terminated"
    assert terminated["params"]["error"] == {
        "code": -32024,
        "message": "Forbidden",
        "data": {"reason": "Access revoked"},
    }
    assert response["id"] == 1
    assert response["result"]["resultType"] == "complete"
    assert response["result"]["_meta"]["io.modelcontextprotocol/subscriptionId"] == 1
    assert events._open_streams.get("t1", 0) == 0
