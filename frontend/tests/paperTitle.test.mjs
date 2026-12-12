import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { transformWithOxc } from "vite";

const source = readFileSync(new URL("../src/services/papersApi.ts", import.meta.url), "utf8");
const start = source.indexOf("export function paperTitle");
const end = source.indexOf("\n}\n", start) + 2;
const { code: js } = await transformWithOxc(source.slice(start, end), "paperTitle.ts");
const { paperTitle } = await import("data:text/javascript," + encodeURIComponent(js));

test("verified record title is used", () => {
  assert.equal(paperTitle({ filename: "x.pdf", publication_identity: { status: "verified_preprint", title: "Generative AI at Work" } }), "Generative AI at Work");
});
test("unresolved editions that agree give their shared title; otherwise the file name", () => {
  const editions = [{ key: "a", status: "verified_published", title: "Experimental evidence on the productivity effects of generative artificial intelligence" },
                    { key: "b", status: "registry_record", title: "Experimental Evidence on the Productivity Effects of Generative Artificial Intelligence" }];
  assert.equal(paperTitle({ filename: "noy.pdf", publication_identity: { status: "conflicting", reason_code: "ambiguous_editions", editions } }),
               "Experimental Evidence on the Productivity Effects of Generative Artificial Intelligence");
  assert.equal(paperTitle({ filename: "noy.pdf", publication_identity: { status: "conflicting", reason_code: "ambiguous_editions",
    editions: [editions[0], { key: "c", status: "registry_record", title: "A different work" }] } }), "noy.pdf");
  assert.equal(paperTitle({ filename: "plain.pdf", publication_identity: null }), "plain.pdf");
});
