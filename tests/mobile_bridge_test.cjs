"use strict";

const assert = require("node:assert/strict");
const { test } = require("node:test");
const {
  normalizeApiBaseUrl, apiUrl, extractSharedUrl, createShareIntake,
  isNativeCapacitor, getApiBaseUrl, setApiBaseUrl, SessionExpiredError,
} = require("../app/static/mobile-bridge.js");

test("normalizes API bases and preserves same-origin paths without configuration", () => {
  assert.equal(normalizeApiBaseUrl("  https://inbox.example.com/prefix///  "), "https://inbox.example.com/prefix");
  assert.equal(normalizeApiBaseUrl("http://10.0.2.2:8000/"), "http://10.0.2.2:8000");
  assert.equal(normalizeApiBaseUrl("  "), "");
  assert.equal(apiUrl("/api/items", ""), "/api/items");
  assert.equal(apiUrl("api/items", "https://inbox.example.com/prefix/"), "https://inbox.example.com/prefix/api/items");
  for (const invalid of ["file:///home", "javascript:alert(1)", "//example.com", "http:///example.com",
    "https://user:password@example.com", "https://example.com?q=", "https://example.com#section"]) {
    assert.throws(() => normalizeApiBaseUrl(invalid), /HTTP or HTTPS/);
  }
});

test("requires HTTPS for the native server URL while leaving web URLs unchanged", () => {
  const native = { requireHttps: true };
  assert.throws(() => normalizeApiBaseUrl(" HTTP://10.0.2.2:8000/ ", native), /Use an https:\/\/ server URL/);
  assert.equal(normalizeApiBaseUrl(" HTTPS://inbox.example.com/ ", native), "https://inbox.example.com");
  assert.equal(normalizeApiBaseUrl("", native), "");
  assert.equal(normalizeApiBaseUrl("http://localhost:8000/"), "http://localhost:8000");
});

test("persists a normalized URL and identifies Capacitor native contexts", (t) => {
  const storage = new Map();
  const original = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      getItem: (key) => storage.get(key),
      setItem: (key, value) => storage.set(key, value),
      removeItem: (key) => storage.delete(key),
    },
  });
  t.after(() => {
    if (original) Object.defineProperty(globalThis, "localStorage", original);
    else delete globalThis.localStorage;
  });
  assert.equal(getApiBaseUrl(), "");
  setApiBaseUrl("https://inbox.example.com/");
  assert.equal(storage.get("simple-inbox-api-base-url"), "https://inbox.example.com");
  assert.equal(apiUrl("/api/items"), "https://inbox.example.com/api/items");
  setApiBaseUrl("http://localhost:8000");
  assert.equal(getApiBaseUrl(), "http://localhost:8000");
  assert.equal(getApiBaseUrl({ requireHttps: true }), "");
  setApiBaseUrl("");
  assert.equal(getApiBaseUrl(), "");
  assert.equal(isNativeCapacitor({}), false);
  assert.equal(isNativeCapacitor({ Capacitor: { isNativePlatform: () => true } }), true);
});

test("extracts the first HTTP(S) URL from a caption and removes wrapping punctuation", () => {
  assert.equal(extractSharedUrl("Watch this (https://example.org/video?q=1). Or http://example.net/other"), "https://example.org/video?q=1");
  assert.equal(extractSharedUrl('See "https://example.org/video?!"'), "https://example.org/video");
  assert.equal(extractSharedUrl("See (http://[::1])."), "http://[::1]");
  assert.equal(extractSharedUrl("ftp://example.org"), "");
  assert.equal(extractSharedUrl(""), "");
});

test("preserves apostrophes inside the URL while removing trailing quotes", () => {
  const url = "https://example.org/it's-a-video?q=rock'n'roll";
  assert.equal(extractSharedUrl("See '" + url + "'."), url);
  assert.equal(extractSharedUrl("See 'http://[::1]'."), "http://[::1]");
});

test("saves shares immediately when ready and drains an auth queue in order", async () => {
  const saved = [];
  const messages = [];
  let reason = "";
  const intake = createShareIntake({
    waitingReason: () => reason,
    saveLink: async (url) => saved.push(url),
    saveFile: async (file) => saved.push([file.name, file.type, await file.text()]),
    report: (...message) => messages.push(message),
  });
  await intake.flush();
  assert.deepEqual(messages, []);
  await intake.receive({ text: "Shared: https://example.org/video." });
  assert.deepEqual(saved, ["https://example.org/video"]);
  reason = "Sign in to save your shared item.";
  const base64 = Buffer.from("file bytes").toString("base64");
  await intake.receive({ base64, filename: "shared.pdf", mimeType: "application/pdf" });
  await intake.receive({ base64, filename: "screenshot.png", mimeType: "image/png" });
  assert.deepEqual(saved, ["https://example.org/video"]);
  assert.deepEqual(messages.at(-1), [reason]);
  reason = "";
  await Promise.all([intake.flush(), intake.flush()]);
  assert.deepEqual(saved, [
    "https://example.org/video",
    ["shared.pdf", "application/pdf", "file bytes"],
    ["screenshot.png", "image/png", "file bytes"],
  ]);
  assert.deepEqual(messages.at(-1), ["Shared item saved."]);
});

test("retries an in-flight share before later shares after signing back in", async () => {
  const attempted = [];
  const saved = [];
  const messages = [];
  const reason = "Shared item waiting. Sign in to save it.";
  let signedIn = true;
  let rejectSave;
  const intake = createShareIntake({
    waitingReason: () => signedIn ? "" : reason,
    saveLink: async (url) => {
      attempted.push(url);
      if (attempted.length === 1) await new Promise((_, reject) => { rejectSave = reject; });
      saved.push(url);
    },
    report: (...message) => messages.push(message),
  });
  const first = "https://example.org/first";
  const second = "https://example.org/second";
  const saving = intake.receive({ text: first });
  await intake.receive({ text: second });
  signedIn = false;
  rejectSave(new SessionExpiredError("Sign in to continue."));
  await saving;
  assert.deepEqual(attempted, [first]);
  assert.deepEqual(saved, []);
  assert.deepEqual(messages.at(-1), [reason]);
  signedIn = true;
  await intake.flush();
  assert.deepEqual(attempted, [first, first, second]);
  assert.deepEqual(saved, [first, second]);
  assert.deepEqual(messages.at(-1), ["Shared item saved."]);
});

test("reports empty text, native errors, and rejected saves", async () => {
  const messages = [];
  const intake = createShareIntake({
    waitingReason: () => "",
    saveLink: async () => { throw new Error("Upload rejected"); },
    report: (...message) => messages.push(message),
  });
  await intake.receive({ text: "" });
  assert.deepEqual(messages.at(-1), ["The shared text did not contain a link.", true]);
  await intake.receive({ error: "File is too large." });
  assert.deepEqual(messages.at(-1), ["File is too large.", true]);
  await intake.receive({ text: "https://example.org" });
  assert.deepEqual(messages.at(-1), ["Upload rejected", true]);
});
