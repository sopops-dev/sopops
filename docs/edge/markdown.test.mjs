import assert from "node:assert/strict";
import { test } from "node:test";
import { markdownResponse, markdownTwins, prefersMarkdown, varyHtml } from "./markdown.js";

const get = (path, accept, method = "GET") => new Request(`https://sopops.dev${path}`, {
  method, headers: accept === undefined ? {} : { Accept: accept },
});
// An ASSETS stand-in holding the given files; anything else is a 404 page.
const assets = (files) => {
  const fetched = [];
  return {
    fetched,
    fetch: async (request) => {
      const { pathname } = new URL(request.url);
      fetched.push(pathname);
      return pathname in files
        ? new Response(files[pathname], { headers: { "Content-Type": "text/markdown", "Cache-Control": "public, max-age=0, must-revalidate", ETag: '"md"' } })
        : new Response("<h1>Missing</h1>", { status: 404, headers: { "Content-Type": "text/html" } });
    },
  };
};

test("twins: a page is <path>.md then <path>/index.md, a folder is its index.md, files have none", () => {
  assert.deepEqual(markdownTwins("/docs/"), ["/docs/index.md"]);
  assert.deepEqual(markdownTwins("/docs"), ["/docs.md", "/docs/index.md"]);
  assert.deepEqual(markdownTwins("/docs/quickstart"), ["/docs/quickstart.md", "/docs/quickstart/index.md"]);
  assert.deepEqual(markdownTwins("/docs/quickstart.md"), []);
  assert.deepEqual(markdownTwins("/docs/llms-full.txt"), []);
});

test("only clients that prefer Markdown over HTML get it", () => {
  for (const accept of ["text/markdown", "text/markdown, text/html;q=0.9", "text/markdown,text/html", "text/plain, text/markdown"]) {
    assert.equal(prefersMarkdown(get("/", accept)), true, accept);
  }
  for (const accept of [undefined, "*/*", "text/html", "text/html,application/xhtml+xml,*/*;q=0.8", "text/html, text/markdown", "text/markdown;q=0", "text/markdown;q=0.5, text/html"]) {
    assert.equal(prefersMarkdown(get("/", accept)), false, String(accept));
  }
  assert.equal(prefersMarkdown(get("/", "text/markdown", "POST")), false);
});

test("Accept: text/markdown returns the twin with Markdown headers", async () => {
  const store = assets({ "/docs/index.md": "# Find the steps your voice agent skips\n" });
  const response = await markdownResponse(get("/docs/", "text/markdown"), store);
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("Content-Type"), "text/markdown; charset=utf-8");
  assert.equal(response.headers.get("Vary"), "Accept");
  assert.equal(response.headers.get("x-markdown-tokens"), String(Math.ceil(39 / 4)));
  assert.equal(response.headers.get("Cache-Control"), "public, max-age=0, must-revalidate");
  assert.equal(await response.text(), "# Find the steps your voice agent skips\n");
});

test("a page without <path>.md falls back to <path>/index.md, and HEAD has no body", async () => {
  const store = assets({ "/docs/api/index.md": "# API reference\n" });
  const response = await markdownResponse(get("/docs/api", "text/markdown", "HEAD"), store);
  assert.deepEqual(store.fetched, ["/docs/api.md", "/docs/api/index.md"]);
  assert.equal(response.headers.get("Content-Location"), "/docs/api/index.md");
  assert.equal(await response.text(), "");
});

test("no twin, or no Markdown preference, leaves the request to the HTML path", async () => {
  assert.equal(await markdownResponse(get("/docs/nope", "text/markdown"), assets({})), null);
  const store = assets({ "/docs/quickstart.md": "# x" });
  assert.equal(await markdownResponse(get("/docs/quickstart", "text/html"), store), null);
  assert.deepEqual(store.fetched, []);
});

test("HTML pages carry Vary: Accept; other responses are unchanged", () => {
  const html = varyHtml(new Response("<p>", { headers: { "Content-Type": "text/html; charset=utf-8", Vary: "Origin" } }));
  assert.equal(html.headers.get("Vary"), "Origin, Accept");
  const already = new Response("<p>", { headers: { "Content-Type": "text/html", Vary: "accept" } });
  assert.equal(varyHtml(already), already);
  const font = new Response("x", { headers: { "Content-Type": "font/woff2" } });
  assert.equal(varyHtml(font), font);
});
