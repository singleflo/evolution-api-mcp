"""MCP Events extension (SEP-3415) on the local server: push delivery of `message.received`.

`events/list` describes the one event type and `events/stream` holds a push subscription open. While a stream is open
it reads Evolution's stored messages every few seconds and sends each new incoming message as an event frame; nothing
polls Evolution when no stream is open. There is no replay: frames carry no cursor, so a client that reconnects starts
from the moment it reconnects.
"""

from __future__ import annotations

import logging
import re
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, cast

import anyio
import mcp_types
from mcp.server.context import ServerRequestContext
from mcp.server.extension import Extension, MethodBinding
from mcp.shared.exceptions import MCPError
from mcp.shared.inbound import MCP_NAME_HEADER, decode_header_value
from mcp_types import HEADER_MISMATCH, INTERNAL_ERROR, INVALID_PARAMS, INVALID_REQUEST
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from evolution_api_mcp import context, directory, messages, ratelimit, tenant
from evolution_api_mcp.client import EvolutionClient
from evolution_api_mcp.context import Connection, instance_path
from evolution_api_mcp.directory import Directory
from evolution_api_mcp.errors import ToolExecutionError

logger = logging.getLogger("evolution_api_mcp.events")

# Open streams per hosted tenant subject, for the MAX_HOSTED_STREAMS cap.
_open_streams: dict[str, int] = {}

EXTENSION_ID = "io.modelcontextprotocol/events"
SUBSCRIPTION_ID_KEY = "io.modelcontextprotocol/subscriptionId"
EVENT_NAME = "message.received"
NOT_FOUND = -32023
FORBIDDEN = -32024
SOURCE_POLL_SECONDS = 3.0
HOSTED_POLL_SECONDS = 5.0
MAX_HOSTED_STREAMS = 2
SOURCE_LOOKBACK_SECONDS = 120
SOURCE_LOOKAHEAD_SECONDS = 60
SOURCE_PAGE_SIZE = 50
SEEN_LIMIT = 1000
DEFAULT_HEARTBEAT_MS = 30_000
MIN_HEARTBEAT_MS = 1_000
MAX_HEARTBEAT_MS = 60_000

CONTACTS_REFRESH_SECONDS = 60

_SKIPPED_TYPES = frozenset({"reactionMessage", "protocolMessage"})


def _jid_key(value: str) -> str:
    """A chat_id or international phone number as the chat_id messages carry."""
    value = value.strip()
    if re.fullmatch(r"\+?\d{6,15}", value):
        return f"{value.lstrip('+')}@s.whatsapp.net"
    if "@" in value:
        return value
    raise ValueError(f"{value!r} is neither a chat_id nor a phone number")


class MessageFilter(BaseModel):
    """Arguments of message.received; every condition must hold, empty lists mean no restriction."""

    model_config = ConfigDict(extra="forbid")

    chats: list[str] = Field(
        default_factory=list, max_length=200, description="Only these chats: chat_ids or international phone numbers."
    )
    kind: Literal["all", "direct", "groups"] = Field("all", description="Only one-to-one chats, only groups, or both.")
    mentions_me: bool = Field(
        False, description="In groups, only messages that @-mention this number; direct chats are unaffected."
    )
    senders_allow: list[str] = Field(
        default_factory=list, max_length=200, description="Only messages from these senders: chat_ids or phone numbers."
    )
    senders_deny: list[str] = Field(
        default_factory=list,
        max_length=200,
        description="Never messages from these senders: chat_ids or phone numbers.",
    )
    types_ignore: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="Message types to skip, as read_messages reports them (image, sticker, ...).",
    )

    @field_validator("chats", "senders_allow", "senders_deny")
    @classmethod
    def _ids(cls, values: list[str]) -> list[str]:
        return [_jid_key(value) for value in values]


EVENT_TYPE: dict[str, Any] = {
    "name": EVENT_NAME,
    "description": (
        "A WhatsApp message arrived on this instance from another person or group. "
        "The payload identifies it; read_messages or get_message reads it. "
        "The arguments narrow the stream to chosen chats, senders, chat kinds, mentions and message types."
    ),
    "delivery": ["push"],
    "inputSchema": MessageFilter.model_json_schema(),
    "payloadSchema": {
        "type": "object",
        "properties": {
            "chat_id": {"type": "string"},
            "message_id": {"type": "string"},
            "type": {"type": "string"},
            "timestamp": {"type": "string"},
            "is_group": {"type": "boolean"},
            "sender_name": {
                "type": ["string", "null"],
                "description": "The sender's name in this number's WhatsApp contacts, null when not saved there.",
            },
        },
        "required": ["chat_id", "message_id", "type", "timestamp", "is_group", "sender_name"],
    },
}


class ListEventsParams(mcp_types.PaginatedRequestParams):
    """Params of `events/list`."""


class StreamEventsParams(mcp_types.RequestParams):
    """Params of `events/stream`."""

    name: str
    arguments: dict[str, Any] | None = None
    cursor: str | None = None
    max_age_ms: int | None = Field(default=None, ge=0)
    heartbeat_ms: int | None = Field(default=None, ge=1)


class _Notification(BaseModel):
    method: str
    params: dict[str, Any]


async def _read_incoming(client: EvolutionClient, identity: Any) -> list[dict]:
    """Incoming messages stored in the recent window, oldest first."""
    now = datetime.now(timezone.utc)
    where = {
        "messageTimestamp": messages.time_window(
            now - timedelta(seconds=SOURCE_LOOKBACK_SECONDS), now + timedelta(seconds=SOURCE_LOOKAHEAD_SECONDS)
        )
    }
    page = await messages.fetch_page(client, identity, where=where, page_size=SOURCE_PAGE_SIZE, page=1)
    rows = []
    for row in page["records"]:
        if not isinstance(row, dict):
            continue
        key = row.get("key")
        if not isinstance(key, dict) or key.get("fromMe") is True or not isinstance(key.get("id"), str):
            continue
        chat_id = key.get("remoteJid")
        if not isinstance(chat_id, str) or messages.is_noise_chat(chat_id):
            continue
        if row.get("messageType") in _SKIPPED_TYPES:
            continue
        rows.append(row)
    rows.sort(key=lambda row: messages.ts_seconds(row.get("messageTimestamp")) or 0)
    return rows


def _payload(row: dict) -> dict[str, Any]:
    key = row["key"]
    chat_id = key["remoteJid"]
    return {
        "chat_id": chat_id,
        "message_id": key["id"],
        "type": messages.normalize_type(row.get("messageType"), row.get("message")),
        "timestamp": messages.iso(row.get("messageTimestamp")) or "",
        "is_group": chat_id.endswith("@g.us"),
    }


def _sender_ids(row: dict) -> list[str]:
    """The sender's ids in a message key: the participant in a group, the chat otherwise, each with its alternate."""
    key = row["key"]
    pair = ("participant", "participantAlt") if key["remoteJid"].endswith("@g.us") else ("remoteJid", "remoteJidAlt")
    return [value for value in (key.get(pair[0]), key.get(pair[1])) if isinstance(value, str) and value]


def _matches(row: dict, flt: MessageFilter, names: Directory | None) -> bool:
    """Whether a stored incoming message passes the stream's filter."""
    key = row["key"]
    chat_ids = {value for value in (key.get("remoteJid"), key.get("remoteJidAlt")) if isinstance(value, str)}
    if flt.chats and chat_ids.isdisjoint(flt.chats):
        return False
    is_group = key["remoteJid"].endswith("@g.us")
    if (flt.kind == "direct" and is_group) or (flt.kind == "groups" and not is_group):
        return False
    senders = set(_sender_ids(row))
    if flt.senders_allow and senders.isdisjoint(flt.senders_allow):
        return False
    if not senders.isdisjoint(flt.senders_deny):
        return False
    if messages.normalize_type(row.get("messageType"), row.get("message")) in flt.types_ignore:
        return False
    return not (flt.mentions_me and is_group and not messages.project_message(row, names=names).get("mentions_me"))


class _Contacts:
    """Names from Evolution's contact list (`chat/findContacts`), never the name a sender sets for itself.

    Loaded on the first lookup and again, at most once per `CONTACTS_REFRESH_SECONDS`, when a sender is not in it.
    """

    def __init__(self, client: EvolutionClient, identity: Any) -> None:
        self._client = client
        self._identity = identity
        self._names: dict[str, str] = {}
        self._loaded_at: float | None = None

    async def _load(self) -> None:
        self._loaded_at = time.monotonic()
        body = await self._client.request(
            "POST", instance_path(self._identity, "chat/findContacts"), json={"where": {}}
        )
        names: dict[str, str] = {}
        for row in body if isinstance(body, list) else []:
            chat_id = row.get("remoteJid") if isinstance(row, dict) else None
            name = row.get("pushName") if isinstance(row, dict) else None
            if not isinstance(chat_id, str) or not isinstance(name, str):
                continue
            name = name.strip()
            # Evolution stores the jid's own digits when the contact has no name.
            if name and name != chat_id.split("@", 1)[0]:
                names[chat_id] = name
        self._names = names

    async def name_for(self, ids: list[str]) -> str | None:
        found = next((self._names[i] for i in ids if i in self._names), None)
        if found is not None or not ids:
            return found
        if self._loaded_at is None or time.monotonic() - self._loaded_at >= CONTACTS_REFRESH_SECONDS:
            try:
                await self._load()
            except Exception as exc:
                logger.warning("events: contact list could not be read: %s", exc)
                return None
        return next((self._names[i] for i in ids if i in self._names), None)


class EventsExtension(Extension):
    """Serves `events/list` and `events/stream` (push only) for `message.received`."""

    identifier = EXTENSION_ID

    def methods(self) -> list[MethodBinding]:
        versions = frozenset(MODERN_PROTOCOL_VERSIONS)
        return [
            MethodBinding("events/list", ListEventsParams, self._handle_list, protocol_versions=versions),
            MethodBinding("events/stream", StreamEventsParams, self._handle_stream, protocol_versions=versions),
        ]

    async def _handle_list(self, ctx: ServerRequestContext[Any, Any], params: ListEventsParams) -> dict[str, Any]:
        return {"events": [EVENT_TYPE], "resultType": "complete"}

    async def _handle_stream(self, ctx: ServerRequestContext[Any, Any], params: StreamEventsParams) -> dict[str, Any]:
        # The SDK checks Mcp-Name only for tools, prompts and resources; the Events spec requires it here too.
        if ctx.request is not None and decode_header_value(ctx.request.headers.get(MCP_NAME_HEADER)) != params.name:
            raise MCPError(code=HEADER_MISMATCH, message="Mcp-Name header does not match the request's event name")
        if params.name != EVENT_NAME:
            raise MCPError(code=NOT_FOUND, message=f"Unknown event: {params.name}", data={"kind": "event"})
        try:
            flt = MessageFilter.model_validate(params.arguments or {})
        except ValidationError as exc:
            raise MCPError(
                code=INVALID_PARAMS, message=f"Invalid arguments for {EVENT_NAME}: {exc.errors()[0]['msg']}"
            ) from None
        subscription_id = ctx.request_id
        if subscription_id is None:
            raise MCPError(code=INVALID_REQUEST, message="events/stream requires a request id")
        try:
            conn, client = await context.resolve()
        except ToolExecutionError as exc:
            raise MCPError(code=INTERNAL_ERROR, message=str(exc)) from None
        if "chats" not in conn.toolsets:
            raise MCPError(
                code=FORBIDDEN, message="Events need the chats toolset; enable it with EVOLUTION_MCP_TOOLSETS."
            )
        names: Directory | None = None
        if flt.mentions_me:
            names = await directory.get(client, conn)
            if not names.me:
                raise MCPError(
                    code=INVALID_PARAMS,
                    message=(
                        "mentions_me needs this number's own id, which Evolution did not report; "
                        "start_pairing links the instance."
                    ),
                )
        subject = conn.subject
        if subject is not None:
            if _open_streams.get(subject, 0) >= MAX_HOSTED_STREAMS:
                raise MCPError(
                    code=FORBIDDEN,
                    message=(
                        f"At most {MAX_HOSTED_STREAMS} event streams can be open at once on this connection. "
                        "Close one before opening another."
                    ),
                )
            _open_streams[subject] = _open_streams.get(subject, 0) + 1
        try:
            return await self._stream(ctx, params, flt, conn, client, names, subscription_id)
        finally:
            if subject is not None:
                _open_streams[subject] -= 1
                if not _open_streams[subject]:
                    del _open_streams[subject]

    async def _stream(
        self,
        ctx: ServerRequestContext[Any, Any],
        params: StreamEventsParams,
        flt: MessageFilter,
        conn: Connection,
        client: EvolutionClient,
        names: Directory | None,
        subscription_id: Any,
    ) -> dict[str, Any]:
        """Run one open stream; returns only when a hosted subject was forgotten (revoked or swept)."""
        identity = conn.identity
        subject = conn.subject
        generation = tenant.generation(subject) if subject is not None else 0
        interval = HOSTED_POLL_SECONDS if subject is not None else SOURCE_POLL_SECONDS
        heartbeat_ms = min(max(params.heartbeat_ms or DEFAULT_HEARTBEAT_MS, MIN_HEARTBEAT_MS), MAX_HEARTBEAT_MS)
        meta = {SUBSCRIPTION_ID_KEY: subscription_id}

        seen: OrderedDict[str, None] = OrderedDict()

        def remember(message_id: str) -> None:
            seen[message_id] = None
            while len(seen) > SEEN_LIMIT:
                seen.popitem(last=False)

        ratelimit.record_read(conn)
        try:
            baseline = await _read_incoming(client, identity)
        except Exception as exc:
            raise MCPError(code=INTERNAL_ERROR, message=f"Evolution could not be read: {exc}") from None
        for row in baseline:
            remember(row["key"]["id"])

        contacts = _Contacts(client, identity)

        last_sent = time.monotonic()

        async def send(kind: str, **fields: Any) -> None:
            nonlocal last_sent
            note = _Notification(method=f"notifications/events/{kind}", params={**fields, "_meta": meta})
            await ctx.session.send_notification(
                cast("mcp_types.ServerNotification", note), related_request_id=subscription_id
            )
            last_sent = time.monotonic()

        logger.info("events/stream %s opened", subscription_id)
        try:
            await send("active", truncated=False, heartbeatMs=heartbeat_ms)
            while True:
                await anyio.sleep(interval)
                if subject is not None and tenant.generation(subject) != generation:
                    await send(
                        "terminated",
                        error={"code": FORBIDDEN, "message": "Forbidden", "data": {"reason": "Access revoked"}},
                    )
                    return {"resultType": "complete", "_meta": meta}
                ratelimit.record_read(conn)
                try:
                    rows = await _read_incoming(client, identity)
                except Exception as exc:
                    logger.warning("events/stream %s: Evolution read failed: %s", subscription_id, exc)
                    await send(
                        "error",
                        error={"code": INTERNAL_ERROR, "message": "UpstreamError", "data": {"reason": str(exc)[:200]}},
                    )
                    rows = []
                if flt.mentions_me and rows:
                    names = await directory.get(client, conn)
                for row in rows:
                    message_id = row["key"]["id"]
                    if message_id in seen:
                        continue
                    if not _matches(row, flt, names):
                        remember(message_id)
                        continue
                    payload = _payload(row)
                    payload["sender_name"] = await contacts.name_for(_sender_ids(row))
                    await send(
                        "event", eventId=message_id, name=EVENT_NAME, timestamp=payload["timestamp"], data=payload
                    )
                    remember(message_id)
                if time.monotonic() - last_sent >= heartbeat_ms / 1000:
                    await send("heartbeat")
        finally:
            logger.info("events/stream %s ended", subscription_id)
