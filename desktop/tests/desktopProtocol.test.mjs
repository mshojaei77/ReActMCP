import assert from "node:assert/strict";
import test from "node:test";
import { decodeDesktopEvent, providerReadiness } from "../src/desktopProtocol.ts";

test("decodes a valid desktop event without changing its payload", () => {
  const payload = {
    execution_id: "exec-1",
    label: "Preparing your answer",
  };
  const frame = {
    protocol_version: 1,
    type: "event",
    event: "chat.activity",
    id: "exec-1",
    payload,
    timestamp: "2026-12-26T08:00:00Z",
  };

  assert.deepEqual(decodeDesktopEvent(frame), frame);
  assert.equal(frame.payload, payload);
});

test("rejects malformed or incompatible desktop events", () => {
  const valid = {
    protocol_version: 1,
    type: "event",
    event: "system.ready",
    id: null,
    payload: {},
    timestamp: "2026-12-26T08:00:00Z",
  };

  assert.equal(decodeDesktopEvent({ ...valid, protocol_version: 2 }), null);
  assert.equal(decodeDesktopEvent({ ...valid, payload: [] }), null);
  assert.equal(decodeDesktopEvent({ ...valid, event: "" }), null);
  assert.equal(decodeDesktopEvent({ ...valid, timestamp: undefined }), null);
  assert.equal(decodeDesktopEvent(null), null);
});

test("accepts the native host's narrowly scoped startup error event", () => {
  assert.deepEqual(
    decodeDesktopEvent({
      type: "event",
      event: "system.error",
      payload: { message: "backend resources unavailable" },
    }),
    {
      protocol_version: 1,
      type: "event",
      event: "system.error",
      id: null,
      payload: { message: "backend resources unavailable" },
    },
  );
  assert.equal(
    decodeDesktopEvent({
      type: "event",
      event: "system.ready",
      payload: {},
    }),
    null,
  );
});

test("requires configured credentials but permits local models without an API key", () => {
  assert.equal(providerReadiness({ configured: false }), "configuration-missing");
  assert.equal(
    providerReadiness({
      configured: true,
      api_key_env: "AI_API_KEY",
      has_api_key: false,
    }),
    "credential-missing",
  );
  assert.equal(
    providerReadiness({
      configured: true,
      api_key_env: "AI_API_KEY",
      has_api_key: true,
    }),
    "ready",
  );
  assert.equal(
    providerReadiness({
      configured: true,
      api_key_env: null,
      has_api_key: false,
    }),
    "ready",
  );
});
