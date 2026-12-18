import assert from "node:assert/strict";
import test from "node:test";
import { safeNext } from "./safeNext.ts";

test("keeps internal paths", () => {
  assert.equal(safeNext("/paper?tab=open"), "/paper?tab=open");
  assert.equal(safeNext("/positions#open"), "/positions#open");
});

test("rejects external, protocol-relative and control destinations", () => {
  for (const value of [
    null,
    "",
    "//evil.example",
    "https://evil.example",
    "/\\evil.example",
    "/%5cevil.example",
    "/%2f%2fevil.example",
    "/%0d%0aSet-Cookie:x",
    "/%00",
  ]) {
    assert.equal(safeNext(value), "/", String(value));
  }
});

test("preserves percent-encoded internal paths", () => {
  assert.equal(safeNext("/paper?tab=open%20positions"), "/paper?tab=open%20positions");
});
