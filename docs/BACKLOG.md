# Backlog and open points

Parked work and open decisions, with what was checked and what was not. Status date: 2026-12-02. Nothing here is
scheduled. A claim marked **[inference]** was reasoned from code or docs and not run.

## B-1 MCP Events: tell the agent that a message arrived

**Status: parked, not for 1.0.x.** Revisit when one of the triggers at the end of this section fires.

### Why it matters

Today the agent only sees a message when it asks. With the Events extension (`io.modelcontextprotocol/events`,
SEP-3415) a client subscribes once and is told when something happens, so an agent can wake on "a customer wrote"
without a polling loop that burns model calls. For this server the natural events are `message.received` and
`connection.changed`; the same machinery would serve any MCP server that has an upstream to watch.

### What the specification asks of a server (read in full, `ext-events` `events.mdx`, 858 lines)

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

- No Events code in either release (searched the method names in both wheels).
- `MCPServer(extensions=[...])` with an `Extension` and a `MethodBinding("events/list", ...)` registers, and the
  capability appears under `extensions` (run: a probe server; I did not complete a client round trip because the
  `Client` has no raw request call). `events/*` is not a reserved spec method.
- `ServerCapabilities` drops unknown top-level keys (run: `events={}` disappears, `extensions` stays). Matters only for
  the draft form ChatGPT expects (`capabilities.events`); open upstream as python-sdk issue 3640.
- Official work: python-sdk PR 3822 (poll and webhook, no push, experimental) is open with changes requested as of
  2026-11-06; issue 3881 asks for the full extension. The working group charter lists "Reference implementation in
  Tier-1 SDKs" with target "End April". Next core release: 2027-03-30 (roadmap, last updated 2026-11-16).

### Who can consume it today (official client matrix, `modelcontextprotocol.io/extensions/client-matrix`)

ChatGPT: webhook only, in Work chats, following the **draft** (top-level `capabilities.events`, `webhook-id` equal to
`eventId`; the final spec forbids that). OpenCode: push (open PR). fast-agent: poll and push. Hermes and OpenClaw:
webhook. Vercel Connect: webhook, draft. agentd: poll, push, webhook. Claude (web, Desktop, Code), Cursor and VS Code
Copilot: no support listed. Searching the omp documentation found nothing about MCP Events. So the payoff depends on
a client adopting it, and none of the hosts we document does yet, apart from the ChatGPT webhook path.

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

A full `events/list` round trip through a client; whether the SDK's Streamable HTTP layer enforces `Mcp-Name` for
custom methods; whether the modern HTTP path keeps a long-lived `events/stream` open in `stateless_http=True`; how
often the late-arrival gap occurs; whether ChatGPT's verifier rejects a `webhook-id` that differs from `eventId`
(only the Vercel AI SDK receiver is known to have: vercel/ai issue 25097, closed 2026-11-25; I did not check the fix);
the audit of the third-party `mcp-webhook-events` 0.2.0 (MIT, PyPI, 2026-10-04) as a base.

### Revisit when

1. python-sdk PR 3822 (or the SDK's own Events) is merged and released, so we do not maintain the protocol layer.
2. A host we document announces Events support (Claude Code, Cursor, omp).
3. We want a ChatGPT webhook and have a per-tenant worker to host it.

First slice if started: A with `events/list`, `events/poll` and one event type, `message.received`, behind the
`chats` toolset, measuring the late-arrival gap on the dev instance before fixing the window.

## B-2 OpenAI directory outcome

Roberto reported on 2026-12-02 that OpenAI did not accept the connector. The rejection text is not recorded in this
repository. To do: store it here, then check it against the decisions that were made for OpenAI: the public
deployment accepts `WHATSAPP-BAILEYS` since 2026-10-07 (`EVOLUTION_REMOTE_ALLOWED_INTEGRATIONS` on Coolify) while
`docs/REMOTE.md` says to unset it before an OpenAI submission; tool annotations (`docs/listing/README.md`); the
hosted tool count.

## Other open points

- **1.0.1 is not released.** The registration hardening is on `main` and live on the hosted server; `CHANGELOG.md`
  has `1.0.1 - Unreleased`; PyPI has 1.0.0.
- **Unknown redirects only warn.** The security review's strongest suggestion was to hide the URL and token fields
  until the user confirms the redirect host. Not done: it adds a step for Open WebUI and Le Chat.
- **Push-to-deploy.** The `Deploy to Coolify` workflow skips because `COOLIFY_API_TOKEN` and `COOLIFY_DEPLOY_WEBHOOK`
  are not set; deploys are triggered by hand through the Coolify API.
- **Store submissions.** Anthropic not submitted as far as this repository shows; needs a live
  `WHATSAPP-BUSINESS` instance, a consenting chat, the demo video and the OpenAI challenge token.
- **`docs/INSTALL-WITH-YOUR-AGENT.md`** has no detection row for JetBrains AI Assistant, which the README documents.
- **Rate limits are in memory** (registration and tool calls) and reset when the hosted container restarts.
- **`get_group` rarely returns `ephemeral_seconds`**: Evolution does not return the field.
