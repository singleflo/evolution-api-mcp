# MCP Events for this server: analysis

Analysis of whether and how this server could tell an agent that a message arrived, using the MCP Events extension
(`io.modelcontextprotocol/events`, SEP-3415). Written 2026-12-02 as the input to a decision; kept as the record of
what was checked. A claim marked **[inference]** was reasoned from code or docs and not run.

**Status (1.1.0): implemented, narrower than option A below.** Both servers serve `events/list` and
`events/stream` (push only, no poll, no cursor) for `message.received`, with filter arguments (`chats`, `kind`,
`mentions_me`, `senders_allow`, `senders_deny`, `types_ignore`) applied inside the server, and a `sender_name` taken
from Evolution's contact list, never from `pushName`. The source polls `findMessages` every 3 seconds while a stream is
open. The hosted server offers it too (2 streams per tenant, 5 s polling, reads counted, terminated on revocation).
The user-facing description and the limits are in the README section "Push notifications (MCP Events)"; the omp
adapter is the separate `omp-whatsapp` plugin.

**Summary.** The idea is sound and the protocol is final, but the payoff depends on a client adopting it, and none of
the hosts this project documents does yet except ChatGPT's webhook path, which follows the draft. The smallest useful
slice is poll over `findMessages` with one event type. The webhook path for ChatGPT is a large piece of work.

### Why it matters

Today the agent only sees a message when it asks. With the Events extension (`io.modelcontextprotocol/events`,
SEP-3415) a client subscribes once and is told when something happens, so an agent can wake on "a customer wrote"
without a polling loop that burns model calls. For this server the natural events are `message.received` and
`connection.changed`; the same machinery would serve any MCP server that has an upstream to watch.

### What the specification asks of a server (`ext-events` `events.mdx`, re-read 2026-12-02: 852 lines; the first reading was 858, so the file changed)

- Declare the extension under `capabilities.extensions["io.modelcontextprotocol/events"]` in the `server/discover`
  result. Protocol revision `2026-07-28` or later.
- `events/list` returns event types: `name`, `description`, `delivery` (any non-empty subset of `poll`, `push`,
  `webhook`), `inputSchema` (subscription arguments), `payloadSchema`.
- Poll: `events/poll {name, arguments, cursor, maxAgeMs?, maxEvents?}` answers
  `{events, cursor, truncated, hasMore, nextPollMs}`; no server state. Push: `events/stream`, a long-lived request with
  heartbeats. Webhook: `events/subscribe`/`events/unsubscribe` with a client-supplied `whsec_` secret, a TTL the client
  must refresh, a signed `verification` handshake before delivery, Standard Webhooks signatures, SSRF checks at
  delivery time, at most 256 KiB per body, bounded retries.
- Over Streamable HTTP the client sets `Mcp-Name` to the event name; a mismatch is `400` with `HeaderMismatch`.
- Authorization at subscribe time, re-checked at delivery, `terminated` when access is revoked. Receiving an event
  grants no right to act. Payloads are untrusted data and should be minimal.

- **Push (`events/stream`), re-read:** the client opens one long-lived request per subscription with
  `{name, arguments, cursor, maxAgeMs, heartbeatMs}`; the server answers `notifications/events/active` (granted
  heartbeat, `truncated`), then `notifications/events/event` per occurrence with a `cursor`, and MUST send
  `notifications/events/heartbeat` (carrying the cursor; 30 s recommended, below the 60-100 s idle timeout of proxies).
  Every frame carries the request id in `_meta["io.modelcontextprotocol/subscriptionId"]`. HTTP: a POST answered by SSE,
  cancelled by closing the request; stdio: notifications on stdout, cancelled with `notifications/cancelled`. After a
  drop the client reopens with its last cursor; replay is optional per event type (`cursor: null` = start from now,
  gap unrecoverable), `truncated: true` marks a gap, and delivery is at-least-once only when the upstream is durable.
  Needs protocol revision 2026-07-28; `Mcp-Name` must equal `params.name` on HTTP; SDKs must exempt `events/stream` from
  any concurrent-request cap.

### What Evolution gives us (v2.3.7 source, `/Users/crotti/VSC/evolution-api`)

- **No insertion time.** `model Message` (`prisma/postgresql-schema.prisma`) has `messageTimestamp Int` (WhatsApp's own
  time, in seconds) and no `createdAt`. `findMessages` can filter only on that timestamp, and only when both ends are
  given.
- **Late arrivals keep their old timestamp.** `messages.upsert` stores both `notify` and `append`
  (`whatsapp.baileys.service.ts:1177`) with the message's own `messageTimestamp`. **[inference]** A message synced after
  a reconnect can therefore appear in the table with a timestamp older than one a poll already returned. A cursor made
  of "newest timestamp seen" would miss it. Not measured.
- **Webhook channel.** `POST` of `{event, instance, data, destination, date_time, sender, server_url, apikey}`
  (`webhook.controller.ts:93-102`). Headers are whatever the operator configured; in the code read there is no HMAC.
  `apikey` is the instance token whenever `AUTHENTICATION_EXPOSE_IN_FETCH_INSTANCES` is true (`channel.service.ts:459`;
  `.env.example:395` sets it to `true`), so every delivery would carry the token and a receiver must keep it out of logs.
- **WebSocket channel.** Off by default (`WEBSOCKET_ENABLED=false`, `.env.example:153`). `allowRequest` accepts a
  connection that presents an instance token even from a non-allowed host (`websocket.controller.ts:27-72`), so an
  outbound connection from this server with the instance token is possible. Events go to the namespace `/<instance>`
  (`:160`) unless `WEBSOCKET_GLOBAL_EVENTS` is on (`:144`), in which case the default namespace sees every instance.
  Neither channel replays: a gap is lost.
- `connectionState` is a cheap read, so `connection.changed` can be polled without any of the above.

### What the Python SDK gives us (installed `mcp` 2.2.0; latest on PyPI is 2.3.0)

- No Events code in either `mcp` release (searched the method names in both wheels). A Python implementation exists
  outside the SDK: `fastmcp-events` 4.2.6 (PyPI, 2026-11-25, part of FastMCP, `pip install "fastmcp[events]"`), poll and
  push, no webhook, experimental. It is built on `mcp>=2.3` primitives (`MethodBinding`, `mcp.shared.subscriptions`,
  `mcp.shared.inbound`) and on FastMCP's `ServerExtension`, so it is not a drop-in for our `MCPServer`; its
  `extension.py` (532 lines) is the closest reference for the push handler. Run: a probe server and client built on it
  delivered three events over `events/stream` on stdio and on Streamable HTTP, each at emit time (not at a poll
  interval).
- `MCPServer(extensions=[...])` with an `Extension` and a `MethodBinding("events/list", ...)` registers, and the
  capability appears under `extensions` (run: a probe server; I did not complete a client round trip because the
  `Client` has no raw request call). `events/*` is not a reserved spec method.
- `ServerCapabilities` drops unknown top-level keys (run: `events={}` disappears, `extensions` stays). Matters only for
  the draft form ChatGPT expects (`capabilities.events`); open upstream as python-sdk issue 3640.
- Official work: python-sdk PR 3822 (poll and webhook, no push, experimental) is open with changes requested as of
  2026-11-06; issue 3881 asks for the full extension. The working group charter lists "Reference implementation in
  Tier-1 SDKs" with target "End April". Next core release: 2027-03-30 (roadmap, last updated 2026-11-16).

### Who can consume it today

Official client matrix (`modelcontextprotocol.io/extensions/client-matrix`), re-read 2026-12-02: ChatGPT webhook only,
following the draft; OpenCode push; fast-agent poll and push; Hermes and OpenClaw webhook; Vercel Eve webhook. Claude
(web, Desktop, Code), Cursor and VS Code Copilot: none listed. Open requests: Claude Code issue 112602 and VS Code
issue 351590 ask for it.

What each consumer does with an event (read in its own docs or PR):

- **fast-agent** (`docs/mcp/events.md`): events go to an inbox that is drained into one user message before the next
  model call; with `wake` set, an event ends the idle prompt and starts a turn. Push when the server keeps a connection,
  poll otherwise. It drops repeated `eventId`s and reopens a dead stream (three missed heartbeats) from the last cursor.
- **OpenCode** (PR 65271, merged 2026-11-22): push client with cursor resume, `maxAgeMs`, heartbeats, `Mcp-Param-*`
  headers; used by automation watches. The earlier tool that woke a session (PR 63178) was closed unmerged.
- **Claude Code**: no Events client. It has a separate, documented mechanism, **channels** (research preview): a local
  stdio MCP server declares `capabilities.experimental["claude/channel"]` and sends `notifications/claude/channel`
  with `content` and `meta`; the event enters the open session as a `<channel>` block and starts a turn when idle.
  Custom channels need `--dangerously-load-development-channels`; claude.ai or Console auth is required; Team and
  Enterprise must enable them. Sender gating is the server's job. Not supported on revision 2026-07-28 servers
  (issue 105234).
- **omp**: no Events client. `omp://extensions.md` documents an `mcp_notification` extension hook that receives every
  JSON-RPC notification from a connected server, custom methods included, and `pi.sendUserMessage` / `pi.sendMessage`
  with `triggerTurn` to start a turn. The docs' own example bridges a server's custom notification into a steer. Not
  tested here.
- **ChatGPT**: webhook only, so the stream is not an option there.

The specification leaves the reaction to the client: "The client SDK chooses the mode and runs the loop. The model sees
only the events that arrive", and FastMCP's docs say the same. A server that implements push does not by itself wake any
agent.

### Options

| | A. Poll over `findMessages` | B. Local push from Evolution's WebSocket | C. Hosted webhook |
|---|---|---|---|
| Delivers | `message.received`, `connection.changed` | every Evolution event, instantly | same, to a callback URL |
| Needs on our side | an `Extension`, a cursor codec, no storage | an outbound socket.io client per process | a per-tenant background worker, an encrypted subscription table, TTL refresh, handshake, signing, retries, SSRF-guarded sender |
| Needs on Evolution | `DATABASE_SAVE_DATA_NEW_MESSAGE=true` (already needed by the read tools) | `WEBSOCKET_ENABLED=true` | the same, plus a reachable route back to us |
| Replay | cursor, with the late-arrival gap above | none (`cursor: null`) | none unless fed by A |
| Who consumes | fast-agent, agentd | OpenCode | ChatGPT (draft quirks) |
| Size (my estimate) | small | medium | large |

**[inference]** The cursor for A needs a re-scan window (minutes) and `eventId = key.id`, so that an overlap
re-delivers nothing a client already deduplicated; the window length has to be measured on a live instance. A
stateless poll fits the privacy page as written: message contents are never stored.

### Safety rules to carry over

- Payload without message text and without `pushName`: `{chat_id, message_id, type, timestamp, is_group}`. Both are
  written by other people; the agent reads the message with `get_message`, which already says the text is data.
- Only `from_me: false`; groups off unless asked; an optional chat filter in `inputSchema`. An agent that replies to
  every message from a personal Baileys number is a ban and a loop risk. The send gate (policy, deny list, delay,
  rate limit) is unchanged by an event.
- Subscribe needs the `chats` toolset, a supporting integration and a non-revoked tenant; delivery re-checks; revoking
  the tenant terminates the subscription. A poll costs a read on the **tenant's** Evolution server, so enforce a floor
  on `nextPollMs` and count polls against the hosted read limit.

### Not verified

Push over our own server: the round trip above used FastMCP's server, not ours, so whether our hosted app
(`stateless_http=True`) keeps an `events/stream` open is untested; the SDK checks `Mcp-Name` only for core methods
(FastMCP's docs, and its code checks it in the handler); how
often the late-arrival gap occurs; whether ChatGPT's verifier rejects a `webhook-id` that differs from `eventId`
(only the Vercel AI SDK receiver is known to have: vercel/ai issue 25097, closed 2026-11-25; I did not check the fix);
the audit of the third-party `mcp-webhook-events` 0.2.0 (MIT, PyPI, 2026-10-04) as a base.

### Decision to take

1. Whether to wait for python-sdk PR 3822 (or the SDK's own Events) so that we do not maintain the protocol layer.
2. Whether a host we document (Claude Code, Cursor, omp) announces support.
3. Whether we want the ChatGPT webhook and are ready to host a per-tenant worker.

First slice if started: option A with `events/list`, `events/poll` and one event type, `message.received`, behind the
`chats` toolset, measuring the late-arrival gap on the dev instance before fixing the window.
