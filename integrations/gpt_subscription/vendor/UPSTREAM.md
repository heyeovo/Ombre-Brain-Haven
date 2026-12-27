# Vendored Sign in with ChatGPT DevKit

Source: https://github.com/openai/sign-in-with-chatgpt-devkit

Pinned commit: `0a36fefeb913055c8c7a1a29b63d82b96b2e841a`, package `@siwc/local` 0.1.0.
The package is an unpublished private workspace. Runtime dependencies are pinned in
the enclosing package-lock.json; the independent verification directory is not a dependency.

License: the included DevKit Noncommercial License v1.0. Keep LICENSE,
THIRD_PARTY_NOTICES.md and docs/dependency-inventory.json with redistributions.
This integration is for the owner's personal, noncommercial use.

Haven modifications (2026-11-15, also marked in changed source files):
- Export state validation and ID-token verification for the trusted import command.
- Add an optional terminal metadata callback with allowlisted per-response usage.
  Existing streamResponse return value and text behavior remain unchanged.
- 2026-11-16: optional final SDK request hash verification and awaited pre-request
  audit callback, plus a safe response-receipt callback. Haven's helper waits for
  the Python durable-write acknowledgement before issuing HTTP. No credentials,
  prompt bodies or arbitrary headers are included in the audit events. Regression
  coverage lives in ../test/audit.test.mjs; upstream regression tests stay unchanged.

The vendor tests are upstream regression tests, unchanged. Haven tests live in ../test.

Haven modifications (2026-12-04):
- Keep upstream `visibility: hide` entries for `gpt-5.6-sol` and
  `gpt-5.6-terra` selectable. Other non-list entries remain filtered; missing
  models are never synthesized. Coverage lives in ../test/model-capabilities.test.mjs.

Haven modifications (2026-11-16):
- Passively collect allowlisted quota headers and `codex.rate_limits` stream events
  into optional terminal metadata (`quotaEvidence`). No additional network call,
  credential handling, persistence, or UI change. Absence remains unavailable;
  observed values have unverified quota scope until checked against the same
  account's official usage page. SIWC returning these fields is not yet verified.
- New synthetic quota/parser and helper propagation tests live in ../test; upstream
  vendor tests remain unchanged.
- The helper audit regression also exercises header/event quota evidence after
  durable acknowledgement, and verifies cancellation before HTTP emits no quota
  evidence. Request hashing and receipt callbacks retain their audit semantics.

Haven modifications (2026-11-17):
- Extract allowlisted cache evidence from an existing completed response into
  `cacheEvidence`; its authoritative field/storage contract is in Haven
  docs/reference.md, GPT subscription transport section. Missing data stays null.
  This adds no request parameters or network calls and does not enable diagnostics.
- Synthetic coverage in ../test/audit.test.mjs checks unchanged request bodies,
  metadata filtering, unknown values, real zero, and failure semantics. The helper
  durable-ack regression also checks completion propagation and pre-HTTP cancellation.
  Upstream vendor tests remain unchanged.

Haven modifications (2026-12-20):
- After verifying the expected profile, pass the authenticated profile ID to the
  internal WebSocket adapter for a stable pseudonymous session header. No change
  to HTTP payloads or the credential store. Covered by ../test/contracts.test.mjs
  and ../test/websocket.test.mjs.

Haven modifications (multi-image input):
- `src/types.ts` and `src/responses.ts` accept up to four inline images per user message across turns;
  `../test/contracts.test.mjs` verifies the wire shape and rejects a fifth image in a message.
  Upstream tests remain unchanged.

Haven audio input: `src/types.ts` and `src/responses.ts` allow a single inline WAV
on gpt-6.3-astra. Gateway validates the PCM header and duration. Streaming is unchanged.
