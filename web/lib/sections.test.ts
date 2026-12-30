import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { COUNTRIES, FILES, searchHref, sectionHref } from "./sections.ts";

test("names and order match the engine's taxonomy", () => {
  const yaml = readFileSync(new URL("../../engine/marsad/data/taxonomy.yaml", import.meta.url), "utf8");
  const block = (kind: string) => [...yaml.split(new RegExp(`^${kind}:\\n`, "m"))[1].split(/^\S/m)[0].matchAll(/^ {2}([\w-]+): \[([^,]+),/gm)]
    .map((m) => `${m[1]}=${m[2]}`);
  assert.deepEqual(COUNTRIES.map((c) => `${c.slug}=${c.name}`), block("country"));
  assert.deepEqual(FILES.map((f) => `${f.slug}=${f.name}`), block("file"));
});

test("search addresses drop defaults and return to page one on any change", () => {
  assert.equal(searchHref({ q: "" }), "/search");
  assert.equal(searchHref({ q: "drone", page: 3 }, { country: "iran" }), "/search?q=drone&country=iran");
  assert.equal(searchHref({ q: "drone", country: "iran", sort: "newest" }, { country: undefined }), "/search?q=drone&sort=newest");
  assert.equal(searchHref({ q: "drone" }, { page: 2 }), "/search?q=drone&page=2");
});

test("a section opens inside the other kind", () => {
  assert.equal(sectionHref("country", "iran"), "/countries/iran");
  assert.equal(sectionHref("country", "iran", "weapons"), "/countries/iran?file=weapons");
  assert.equal(sectionHref("file", "weapons", "iran"), "/files/weapons?country=iran");
});
