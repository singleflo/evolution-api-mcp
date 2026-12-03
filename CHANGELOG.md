# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.1.1] - 2026-12-03

### Added
- `list_chats` returns `phone` for a person's chat whose number is known, also behind an `@lid` chat_id, so a chat
  without a name can be shown by its number without a `get_chat` call.

## [1.1.0] - 2026-12-03

### Added
- **Push notifications for new messages (MCP Events, local and hosted server).** Both servers implement the MCP Events
  extension (`io.modelcontextprotocol/events`, SEP-3415, protocol revision `2026-07-28`) for one event,
  `message.received`, delivered over `events/stream`. The payload is `{chat_id, message_id, type, timestamp, is_group,
  sender_name}`: no message text, and `sender_name` comes from this number's contacts, never from the name a sender
  sets for itself. Optional arguments filter inside the server (`chats`, `kind`, `mentions_me`, `senders_allow`,
  `senders_deny`, `types_ignore`); a malformed argument is refused with `-32602`. It needs the `chats` toolset, reads
  Evolution every 3 seconds (5 on the hosted server) only while a stream is open, and has no replay. The hosted server
  allows 2 open streams per connection, counts each read against the 120 reads per minute and ends a stream when the
  connection is revoked; the README section "Push notifications (MCP Events)" explains the limits.

### Security
- **Hardened the public client registration endpoint** (`POST /register`), which stays open as the MCP authorization
  specification requires. Redirect URIs are validated in the form the server stores them (a `\` can no longer smuggle
  a non-loopback host into an `http:` URI) against a scheme allowlist: `https`, `http` to loopback, reverse-DNS
  application schemes and `cursor`, `vscode`, `vscode-insiders`, `windsurf`, `zed`, `claude`, `codex`; anything else
  (`itms-services:`, `ms-msdt:`, `search-ms:`, `mailto:`, `javascript:`, ...) is refused, as are fragments. It accepts
  1 to 5 redirect URIs of at most 2048 characters, a client name of at most 200 characters and a request of at most
  16 KiB; allows 10 registrations per minute and 30 per hour per client address (429 with `Retry-After`); counts
  only stored registrations against a server-wide valve of 1,000 per hour, so refused requests cannot lock other
  clients out; and holds at most 5,000 registrations, evicting the oldest never-used one before answering 503.
  Registrations nobody completed a connection through are deleted after 2 days and used ones after 90 days without
  use (new `last_used_at` column, added to existing databases on startup). Refusals carry the CORS header the SDK's
  handler adds.
- **`GET /authorize` is rate limited** (60 per minute per address, 30 per minute per `client_id`) and the pending
  authorisation table is capped at 20,000 rows, with expired rows cleared every minute.
- **The consent page** warns for every custom-scheme redirect (a scheme does not identify an application), strips
  bidirectional and invisible characters from client names and isolates them with `<bdi>`; the connection check allows
  1 concurrent and 6 per minute per client address.

## [1.0.0] - 2026-10-07

First release. An MCP server that operates one Evolution API v2 instance (one WhatsApp number) with that instance's own
token, as a local stdio server and as a hosted Streamable HTTP server.

### Added
- **100 tools in 13 toolsets** covering the per-instance surface of Evolution API: `instance`, `messaging`, `chats`,
  `contacts`, `groups`, `labels`, `profile`, `status`, `catalog`, `templates`, `settings`, `events` and `integrations`.
  One tool per operation, reads and writes in separate tools, no generic "call any endpoint" tool. The generated
  catalog is `docs/TOOLS.md`.
- **Toolsets** are chosen with `EVOLUTION_MCP_TOOLSETS` or `--toolsets` (presets `core`, the default, and `all`), or on
  the consent page of the hosted server. `--list-tools` and `--list-toolsets` print the catalog as JSON without
  credentials.
- **Discovery.** The server learns the instance name and its integration (`WHATSAPP-BAILEYS`, `WHATSAPP-BUSINESS`,
  `EVOLUTION`) from the token and refuses Evolution's global `AUTHENTICATION_API_KEY`, tokens shared by several
  instances, non-Evolution URLs and Evolution versions other than 2.x. `tools/list` shows only the tools the instance's
  integration supports.
- **Safety gate.** Every tool has a kind (`read`, `write`, `destructive`, `irreversible`) from which the MCP hints are
  derived. `EVOLUTION_MCP_ALLOW` (`*`, `none`, or a list), `EVOLUTION_MCP_DENY` (a default list of six tools that a value
  replaces), and `EVOLUTION_MCP_ALLOW_IRREVERSIBLE=yes` as the only grant for the six tools that cannot be undone. Unknown
  names fail startup. The same function decides both the per-call gate and the `tools/list` filter.
- **Sending.** Text, media from a URL, voice notes, video notes, stickers, locations, contact cards, polls, list and
  button messages, reactions, edits and deletion for everyone, with quoted replies, mentions, typing-indicator pacing
  (`EVOLUTION_MCP_DEFAULT_DELAY_MS`, default 1200 ms) and a per-minute write limit
  (`EVOLUTION_MCP_MAX_WRITES_PER_MINUTE`, default 30). `send_local_files` sends up to 10 files from configured folders on
  the local server and `forward_message` re-sends a message to up to 5 chats; each message counts against the write
  limit. WhatsApp Business Platform rejections, including the 24-hour window, are reported as refusals.
- **Reading.** Chats, message history with a documented client-side text search, delivery status, images inline and media
  downloads (a file locally, a 15-minute link on the hosted server).
- **Chat export.** `export_chat` saves a chat or a period of it as Markdown, JSON or WhatsApp-style text, with its
  attachments: a folder under `exports/` of the download folder locally, a ZIP behind a 15-minute link when hosted.
  Attachments are fetched four at a time and none starts after 90 seconds; what is left out is listed in
  `media_skipped` with a reason, never with Evolution's signed download address.
- **Errors in three outcomes.** Success; refused or failed with "Nothing was changed" or "Nothing was sent"; and
  UNCERTAIN after a write that may have applied, which carries a re-read of the state and says not to repeat the call.
- **Secrets stay out.** Configuration reads are redacted and show only whether a secret is set. The eight tools whose
  inputs carry secrets or local files are local-only.
- **Hosted server** at `https://evolution-mcp.singleflo.com/mcp` with an in-process OAuth 2.1 authorization server
  (dynamic client registration, PKCE S256, refresh rotation, revocation), a consent page that collects the Evolution URL,
  the instance token, a `read` or `standard` policy and the toolsets, encrypted token storage, a connect-time SSRF guard,
  per-tenant rate limits (30 changes and 120 reads per minute) and privacy, terms and support pages. It accepts
  `WHATSAPP-BUSINESS` instances only unless a private deployment sets `EVOLUTION_REMOTE_ALLOWED_INTEGRATIONS`, and never
  offers the irreversible, local-only or default-denied tools.
- **Distribution.** PyPI package `evolution-api-mcp` (console scripts `evolution-api-mcp` and
  `evolution-api-mcp-remote`), MCP Registry entry `io.github.singleflo/evolution-api-mcp`, Claude Code and Codex plugin
  manifests, Docker image for the hosted server, and the store listing dossier under `docs/listing/`.
- **Documentation.** README with configuration for fifteen hosts, `docs/INSTALL-WITH-YOUR-AGENT.md`, `docs/REMOTE.md`,
  `docs/RELEASE-CHECKLIST.md`, `SECURITY.md`, `CONTRIBUTING.md`, `AGENTS.md`, and the `evolution://guide` resource.
