// SPDX-License-Identifier: AGPL-3.0-or-later
// Readable-text extractor. Runs in a CDP isolated world (fresh JS globals, same DOM), so a page cannot tamper
// with the built-ins it uses. Returns Markdown-ish main content, the title and the page's http(s) links.
// Hidden elements (display:none, visibility:hidden, aria-hidden, zero opacity or font size) are skipped, which
// also drops a common way of smuggling invisible instructions into a page. The result is still untrusted.
(maxChars, maxLinks, maxNodes) => {
  const SKIP = new Set([
    "SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "SVG", "CANVAS", "IFRAME", "FRAME", "OBJECT", "EMBED",
    "NAV", "FOOTER", "ASIDE", "FORM", "BUTTON", "SELECT", "OPTION", "INPUT", "TEXTAREA", "DIALOG",
    "HEAD", "LINK", "META", "AUDIO", "VIDEO", "MAP",
  ]);
  const BLOCK = new Set([
    "P", "DIV", "SECTION", "ARTICLE", "MAIN", "HEADER", "BLOCKQUOTE", "FIGURE", "FIGCAPTION", "DL", "DT",
    "DD", "TABLE", "THEAD", "TBODY", "TFOOT", "ADDRESS", "DETAILS", "SUMMARY", "CENTER",
  ]);
  const out = [];
  let size = 0;
  let visited = 0;
  let done = false;
  const inline = (s) => String(s || "").replace(/\s+/g, " ");
  const push = (s) => {
    if (done || !s) return;
    out.push(s);
    size += s.length;
    if (size > maxChars + 2000) done = true;
  };
  const hidden = (el) => {
    if (el.hidden || el.getAttribute("aria-hidden") === "true") return true;
    const cs = getComputedStyle(el);
    return (
      cs.display === "none" || cs.visibility === "hidden" || cs.visibility === "collapse" ||
      cs.opacity === "0" || parseFloat(cs.fontSize) === 0
    );
  };
  const pickRoot = () => {
    const body = document.body || document.documentElement;
    if (!body) return null;
    const total = (body.innerText || "").length;
    let best = null;
    let bestLen = 0;
    for (const c of document.querySelectorAll("main, [role=main], article")) {
      const n = (c.innerText || "").length;
      if (n > bestLen) {
        best = c;
        bestLen = n;
      }
    }
    return best && bestLen >= 200 && bestLen >= total * 0.25 ? best : body;
  };
  const children = (node, ctx) => {
    for (let c = node.firstChild; c && !done; c = c.nextSibling) walk(c, ctx);
  };
  const walk = (node, ctx) => {
    if (done) return;
    if (++visited > maxNodes) {
      done = true;
      return;
    }
    if (node.nodeType === 3) {
      push(inline(node.nodeValue));
      return;
    }
    if (node.nodeType !== 1) return;
    const tag = node.tagName.toUpperCase();
    if (SKIP.has(tag)) return;
    if (tag === "HEADER" && !node.querySelector("h1")) return;
    if (hidden(node)) return;
    if (/^H[1-6]$/.test(tag)) {
      const t = inline(node.innerText).trim();
      if (t) push("\n\n" + "#".repeat(Number(tag[1])) + " " + t + "\n\n");
      return;
    }
    if (tag === "PRE") {
      const t = String(node.innerText || "").replace(/\s+$/, "");
      if (t.trim()) push("\n\n```\n" + t + "\n```\n\n");
      return;
    }
    if (tag === "BR") return push("\n");
    if (tag === "HR") return push("\n\n---\n\n");
    if (tag === "IMG") {
      const alt = inline(node.getAttribute("alt")).trim();
      if (alt) push(" [image: " + alt.slice(0, 200) + "] ");
      return;
    }
    if (tag === "UL" || tag === "OL") {
      push("\n");
      children(node, { depth: ctx.depth + 1, ordered: tag === "OL", index: 0 });
      push("\n");
      return;
    }
    if (tag === "LI") {
      const indent = "  ".repeat(Math.max(0, ctx.depth - 1));
      push("\n" + indent + (ctx.ordered ? ++ctx.index + ". " : "- "));
      children(node, ctx);
      return;
    }
    if (tag === "TR") {
      const cells = [...node.children]
        .filter((c) => c.tagName === "TD" || c.tagName === "TH")
        .map((c) => inline(c.innerText).trim().replace(/\|/g, "\\|"));
      if (cells.some(Boolean)) push("\n| " + cells.join(" | ") + " |");
      return;
    }
    if (tag === "CODE") {
      const t = inline(node.innerText).trim();
      if (t) push(" `" + t + "` ");
      return;
    }
    if (BLOCK.has(tag)) {
      push("\n\n");
      children(node, ctx);
      push("\n\n");
      return;
    }
    children(node, ctx);
  };

  const root = pickRoot();
  if (root) walk(root, { depth: 0, ordered: false, index: 0 });

  // Normalise whitespace outside code fences; keep code blocks verbatim.
  const lines = out.join("").split("\n");
  const norm = [];
  let inCode = false;
  for (const raw of lines) {
    if (raw.startsWith("```")) {
      inCode = !inCode;
      norm.push("```");
      continue;
    }
    norm.push(inCode ? raw : raw.replace(/[ \t ]+/g, " ").trim());
  }
  let text = norm.join("\n").replace(/\n{3,}/g, "\n\n").trim();
  const truncated = text.length > maxChars;
  if (truncated) text = text.slice(0, maxChars);

  const links = [];
  const seen = new Set();
  for (const a of document.querySelectorAll("a[href]")) {
    if (links.length >= maxLinks) break;
    let href;
    try {
      const u = new URL(a.getAttribute("href"), document.baseURI);
      if (u.protocol !== "http:" && u.protocol !== "https:") continue;
      u.hash = "";
      href = u.href;
    } catch (e) {
      continue;
    }
    if (href.length > 2048 || seen.has(href)) continue;
    seen.add(href);
    const label = inline(a.innerText || a.getAttribute("aria-label") || a.getAttribute("title")).trim();
    links.push({ text: label.slice(0, 200), href });
  }
  return { title: inline(document.title).trim().slice(0, 500), text, truncated, links };
}
