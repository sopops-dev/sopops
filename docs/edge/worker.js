import { markdownResponse, varyHtml } from "./markdown.js";
import { notFoundResponse } from "./not-found.js";

export default {
  async fetch(request, env) {
    const markdown = await markdownResponse(request, env.ASSETS);
    if (markdown) return markdown;
    return varyHtml(notFoundResponse(request, await env.ASSETS.fetch(request), "https://sopops.dev/docs/llms.txt"));
  },
};
