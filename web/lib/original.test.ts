import assert from "node:assert/strict";
import { test } from "node:test";
import { originalInArabic } from "./original.ts";

const a = { url: "https://example.org/a?b=1&c=2", basis: "full_text", publish_level: "summary", source_language: "en" } as const;

test("links to the publisher's page through the translator", () => {
  assert.equal(originalInArabic(a), "https://translate.google.com/translate?sl=en&tl=ar&hl=ar&u=https%3A%2F%2Fexample.org%2Fa%3Fb%3D1%26c%3D2");
});

test("no link where it would lead nowhere or repeat what is here", () => {
  assert.equal(originalInArabic({ ...a, publish_level: "full" }), null);
  assert.equal(originalInArabic({ ...a, basis: "abstract" }), null);
  assert.equal(originalInArabic({ ...a, source_language: "ar" }), null);
  assert.equal(originalInArabic({ ...a, url: "https://example.org/a.pdf" }), null);
});
