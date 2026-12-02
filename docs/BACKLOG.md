# Backlog and open points

Parked work and open decisions. Status date: 2026-12-02. Nothing here is scheduled.

## B-1 Publication in the OpenAI Plugin Directory

**Status: parked by decision (2026-12-02).** OpenAI did not accept the connector, so publication there is set aside
for now. The hosted server and the local package stay as they are.

What this repository can and cannot show:

- The rejection text and the date are **not recorded here**. Add them to this entry before reopening the item, because
  what to change depends on what OpenAI objected to.
- Nothing in the repository shows a completed submission. The steps still open when the work stopped were: the
  domain-challenge token (`EVOLUTION_REMOTE_OPENAI_CHALLENGE`, the route answers 404 until it is set), a live
  `WHATSAPP-BUSINESS` test instance with a consenting chat, the demo video, and the reviewer test account in
  `docs/listing/README.md`.

Things to check against the rejection text when the item is reopened:

1. **Integration scope.** `docs/REMOTE.md` says to unset `EVOLUTION_REMOTE_ALLOWED_INTEGRATIONS` and redeploy before an
   OpenAI submission, because OpenAI's plugin guidelines rule out connectors that are primarily unofficial. Since
   2026-10-07 the public Coolify app sets it to `WHATSAPP-BAILEYS,WHATSAPP-BUSINESS`, so the deployed server accepts
   Baileys (WhatsApp Web) instances. The code default and the dossier still describe Business only.
2. **Tool annotations and counts.** The dossier (`docs/listing/README.md`) lists the 38 tools a hosted
   `WHATSAPP-BUSINESS` tenant sees; with Baileys accepted the hosted surface is larger (the landing page says up to 84).
3. **Local-only and secret-taking tools.** Eight tools are never offered on the hosted server (list in `README.md`).
4. **Plugin manifest.** `plugins/evolution-api-mcp/mcp.json` declares a stdio server; `docs/listing/SUBMIT-OPENAI.md`
   flags that the portal flow may expect the remote server as `streamable-http`.
5. **Sources used for the guide.** The OpenAI pages cited in `docs/listing/SUBMIT-OPENAI.md` were read on 2026-09-29 and
   2026-10-07; the "developer mode" page went 404 in between and the README now follows the custom-MCP-server flow
   (`developers.openai.com/plugins/deploy/connect-chatgpt`). Re-read the submission and guideline pages first.

Reopen when: the rejection text is in hand and a live Business instance is available.

## Other open points

- **1.0.1 is not released.** The registration hardening is on `main` and live on the hosted server; `CHANGELOG.md`
  has `1.0.1 - Unreleased`; PyPI has 1.0.0.
- **Unknown redirects only warn.** The security review's strongest suggestion was to hide the URL and token fields
  until the user confirms the redirect host. Not done: it adds a step for Open WebUI and Le Chat.
- **Tag-triggered deploy workflow.** Coolify redeploys each app when its branch is pushed (`main` → production,
  `develop` → the development app). `Deploy to Coolify` is a separate workflow that runs only on `v*` tags and skips
  because `COOLIFY_API_TOKEN` and `COOLIFY_DEPLOY_WEBHOOK` are not set. With Auto Deploy on it adds only a test gate
  before a tag deploy; decide whether to set the secrets or delete the workflow.
- **Anthropic directory.** No submission shown in this repository; needs the same live Business instance, consenting
  chat and demo video as above.
- **`docs/INSTALL-WITH-YOUR-AGENT.md`** has no detection row for JetBrains AI Assistant, which the README documents.
- **Rate limits are in memory** (registration and tool calls) and reset when the hosted container restarts.
- **`get_group` rarely returns `ephemeral_seconds`**: Evolution does not return the field.

## Analyses

- [MCP Events for this server](MCP-EVENTS-ANALYSIS.md): checked against the specification, Evolution v2.3.7 and the
  Python SDK; decision pending.
