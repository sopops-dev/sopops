// Markdown content negotiation: a GET or HEAD that prefers text/markdown over text/html gets the page's Markdown twin
// (/docs/ -> /docs/index.md, /docs/api -> /docs/api/index.md, /docs/<page> -> /docs/<page>.md). Browsers never ask for
// Markdown, so HTML stays the default. Every page response carries Vary: Accept so a cache never hands one form to a client that asked
// for the other.

function quality(accept, type) {
  let found = null;
  let position = -1;
  (accept ?? "").split(",").forEach((part, index) => {
    const [name, ...params] = part.trim().toLowerCase().split(";");
    if (name.trim() !== type) return;
    const q = params.map((p) => p.trim()).find((p) => p.startsWith("q="));
    const value = q ? Number(q.slice(2)) : 1;
    found = Number.isFinite(value) && value >= 0 && value <= 1 ? value : 0;
    position = index;
  });
  return { q: found ?? 0, position };
}

// True when the client asks for Markdown at least as strongly as HTML (and, on a tie, lists it first).
export function prefersMarkdown(request) {
  if (request.method !== "GET" && request.method !== "HEAD") return false;
  const accept = request.headers.get("accept");
  const md = quality(accept, "text/markdown");
  if (md.q <= 0) return false;
  const html = quality(accept, "text/html");
  return md.q > html.q || (md.q === html.q && (html.position < 0 || md.position < html.position));
}

// Candidate twin paths for a page path, in order. Files (a path with an extension) have none.
export function markdownTwins(pathname) {
  if (pathname === "/" || pathname === "") return ["/index.md"];
  if (pathname.endsWith("/")) return [pathname + "index.md"];
  if (/\.[a-z0-9]+$/i.test(pathname.slice(pathname.lastIndexOf("/") + 1))) return [];
  return [pathname + ".md", pathname + "/index.md"];
}

export function withVaryAccept(response) {
  const vary = response.headers.get("vary") ?? "";
  if (vary === "*" || vary.split(",").some((v) => v.trim().toLowerCase() === "accept")) return response;
  const out = new Response(response.body, response);
  out.headers.set("Vary", vary ? `${vary}, Accept` : "Accept");
  return out;
}

// Adds Vary: Accept to HTML pages; other responses pass through.
export function varyHtml(response) {
  return /^text\/html\b/i.test(response.headers.get("content-type") ?? "") ? withVaryAccept(response) : response;
}

// The Markdown twin for this request, or null when the client didn't ask for Markdown or the page has no twin.
// `assets` is the ASSETS binding (anything with fetch(Request)).
export async function markdownResponse(request, assets) {
  if (!prefersMarkdown(request)) return null;
  const url = new URL(request.url);
  for (const twin of markdownTwins(url.pathname)) {
    const asset = await assets.fetch(new Request(new URL(twin, url.origin), { method: "GET" }));
    if (asset.status !== 200) continue;
    const body = await asset.text();
    const headers = new Headers({
      "Content-Type": "text/markdown; charset=utf-8",
      "Vary": "Accept",
      "x-markdown-tokens": String(Math.ceil(body.length / 4)),
      "Content-Location": twin,
    });
    for (const name of ["cache-control", "etag", "last-modified"]) if (asset.headers.has(name)) headers.set(name, asset.headers.get(name));
    return new Response(request.method === "HEAD" ? null : body, { status: 200, headers });
  }
  return null;
}
