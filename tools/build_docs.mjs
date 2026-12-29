#!/usr/bin/env node
//! Convert documentation markdown sources into the official HTML archives.
//!
//! Source layout: markdown lives in `docs/bak/` (a mirror of the `docs/`
//! tree — editable sources/backup). Output is 1:1 with the bak/ segment
//! stripped: `docs/bak/X/Y.md` → `docs/X/Y.html`. The HTML pages are the
//! committed, readable documentation; links between pages are relative, so
//! navigation works from a plain double-click (file://, no fetch, classic
//! scripts only) and on GitHub Pages. Root documents (README.md,
//! CHANGELOG.md, …) are NOT duplicated as HTML — GitHub renders the
//! markdown directly; the sidebar links to them on GitHub.
//!
//! Determinism: output contains no timestamps, no absolute paths, so
//! `git status -- '*.html'` after a rebuild is a valid freshness check (CI).
//!
//! Usage: npm run docs:build

import { readFileSync, writeFileSync, mkdirSync, rmSync, existsSync, readdirSync, statSync, copyFileSync } from "node:fs";
import { join, dirname, relative, resolve, sep, isAbsolute } from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";
import { Marked } from "marked";
import GithubSlugger from "github-slugger";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const DOCS = join(ROOT, "docs");

// ── Source collection ────────────────────────────────────────────────────────

/** Walk a directory for .md sources. */
function collectDocs(dir) {
  const out = [];
  for (const entry of readdirSync(dir).sort()) {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) {
      out.push(...collectDocs(full));
    } else if (entry.endsWith(".md")) {
      out.push(full);
    }
  }
  return out;
}

const BAK_POSIX = "docs/bak/";

const SOURCES = [
  ...collectDocs(join(ROOT, "docs", "bak")).filter(
    // The internal dev journal stays in git (docs/bak/) but is not
    // published on the documentation site.
    (s) => !/loop-journal\.md$/.test(s),
  ),
];

// Output path (posix, relative to ROOT) for a source md: the bak/ segment is
// stripped so sources render to the official docs/ locations.
const outRel = (src) => {
  let rel = relative(ROOT, src).split(sep).join("/");
  if (rel.startsWith(BAK_POSIX)) rel = "docs/" + rel.slice(BAK_POSIX.length);
  return rel.replace(/\.md$/, ".html");
};

// Canonical output for an arbitrary repo path referenced by a link: references
// into docs/ (with or without the bak/ segment) both land on the official
// archive location, so sources may cross-link either way.
const outForAbs = (abs) => {
  let rel = relative(ROOT, abs).split(sep).join("/");
  if (rel.startsWith(BAK_POSIX)) rel = "docs/" + rel.slice(BAK_POSIX.length);
  return rel.replace(/\.md$/, ".html");
};

// Map: absolute source path -> output posix path (relative to ROOT).
// Directory entries map to their README page so sidebar/inline directory
// links stay inside the archived HTML tree.
const OUT_MAP = new Map(SOURCES.map((src) => [src, outRel(src)]));
for (const src of SOURCES) {
  const dir = dirname(src);
  if (dir !== ROOT && !OUT_MAP.has(dir)) OUT_MAP.set(dir, outRel(join(dir, "README.md")));
}

// ── Markdown rendering ───────────────────────────────────────────────────────

const SLUG_STRIP = /[`*_~[\]]/g;

/** Render one markdown file to article HTML. Headings get github-slugger ids
 *  (CJK-safe); TOC is extracted from the rendered ids afterwards so the two
 *  can never diverge. */
function renderArticle(src) {
  const raw = readFileSync(src, "utf8");
  const slugger = new GithubSlugger();

  const marked = new Marked({ gfm: true });
  marked.use({
    renderer: {
      heading(token) {
        const text = this.parser.parseInline(token.tokens);
        const id = slugger.slug(String(token.text).replace(SLUG_STRIP, ""));
        return `<h${token.depth} id="${id}">${text}</h${token.depth}>\n`;
      },
    },
  });

  let html = marked.parse(raw);

  // Fenced ```mermaid blocks → <pre class="mermaid"> (keep marked's HTML
  // escaping; mermaid reads textContent, which unescapes it back).
  html = html.replace(
    /<pre><code class="language-mermaid">([\s\S]*?)<\/code><\/pre>/g,
    '<pre class="mermaid">$1</pre>',
  );
  return html;
}

/** Extract TOC entries ([id, text, depth]) from rendered h2/h3. Inner text is
 *  entity-decoded here; templates re-escape on output (avoids &amp;amp;). */
function extractToc(html) {
  const toc = [];
  const re = /<h([23]) id="([^"]*)">(.*?)<\/h\1>/g;
  const decode = (s) => s
    .replace(/&amp;/g, "&").replace(/&lt;/g, "<").replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"').replace(/&#39;/g, "'");
  let m;
  while ((m = re.exec(html)) !== null) {
    toc.push([m[1], m[2], decode(m[3].replace(/<[^>]+>/g, ""))]);
  }
  return toc;
}

// ── Link rewriting ───────────────────────────────────────────────────────────

const REPO_URL = repoUrl();

function repoUrl() {
  const url = execFileSync("git", ["remote", "get-url", "origin"], { cwd: ROOT })
    .toString()
    .trim()
    .replace(/\.git$/, "");
  const ssh = url.match(/^git@github\.com:(.+)$/);
  return ssh ? `https://github.com/${ssh[1]}` : url;
}

const blob = (repoPath) => `${REPO_URL}/blob/main/${repoPath.replace(/\\/g, "/")}`;

// Absolute raw-content URL (og:image etc.) — the github.com/<owner>/<repo>
// host is swapped for raw.githubusercontent.com.
const raw = (repoPath) =>
  `https://raw.githubusercontent.com/${REPO_URL.replace(/^https:\/\/github\.com\//, "")}/main/${repoPath.replace(/\\/g, "/")}`;

const safeDecode = (s) => {
  try { return decodeURIComponent(s); } catch { return s; }
};

/** Rewrite relative hrefs in rendered HTML so navigation works inside the
 *  archives. Links resolve against the page's OFFICIAL location (bak/
 *  stripped), so authors write paths relative to the docs tree — the bak/
 *  source prefix is transparent. .md targets map through outForAbs (bak/
 *  stripped, .html suffix), directory targets map to their README page,
 *  stray repo files (LICENSE) go to a GitHub blob URL. `#anchor` suffixes
 *  are preserved. marked pre-encodes hrefs, so decode before resolving and
 *  encode exactly once on output. Absolute/anchor/mailto/data untouched. */
function rewriteLinks(html, src) {
  const pageOut = OUT_MAP.get(src); // e.g. "docs/technical/fill-routing.html"
  const baseDir = dirname(pageOut);
  const srcDir = dirname(src); // the bak/ md — the base GitHub anchors relative links to
  return html.replace(/(href|src)="([^"]*)"/g, (full, attr, href) => {
    if (/^(https?:|mailto:|#|data:)/.test(href)) return full;

    const hashIdx = href.indexOf("#");
    const pathPart = hashIdx >= 0 ? href.slice(0, hashIdx) : href;
    const anchor = hashIdx >= 0 ? href.slice(hashIdx) : "";
    if (pathPart === "") return full;

    // Anchor to ROOT, not process.cwd(): baseDir is repo-relative, so a bare
    // resolve(baseDir, …) would follow whatever directory the script was
    // invoked from and silently corrupt every relative link.
    //
    // Authors write links relative to the bak/ md (that is the file GitHub
    // renders), while the generated page lives one level shallower in docs/.
    // When the link resolves to an EXISTING file from the source dir, that is
    // the author's intent (repo-root assets like samples/) — prefer it.
    // Otherwise fall back to the legacy output-dir resolution (older pages
    // word samples/ paths relative to the docs/ tree). Both interpretations
    // agree for docs/-internal links because bak/ mirrors docs/ 1:1.
    const fromSrc = resolve(ROOT, srcDir, safeDecode(pathPart));
    const relFromSrc = relative(ROOT, fromSrc).split(sep).join("/");
    let abs = resolve(ROOT, baseDir, safeDecode(pathPart));
    if (!relFromSrc.startsWith("..") && existsSync(fromSrc)) {
      abs = fromSrc;
    }
    const relAbs = relative(ROOT, abs).split(sep).join("/");
    if (relAbs.startsWith("..")) return full; // outside the repo — leave as-is

    let outPath;
    if (pathPart.endsWith(".md")) {
      // Root documents (README/CHANGELOG/…) have no generated archive —
      // GitHub renders the markdown itself, so link there.
      if (!relAbs.startsWith("docs/")) return `${attr}="${blob(relAbs)}${anchor}"`;
      outPath = outForAbs(abs);
    } else if (/\.[a-zA-Z0-9]+$/.test(pathPart)) {
      if (attr === "src") {
        // Committed assets (samples/ images) must stay repo-relative files —
        // the Pages artifact ships samples/ verbatim, and a blob URL would
        // break the offline double-click archive.
        if (relAbs.startsWith("..")) return full;
        const rel = relative(baseDir, relAbs).split(sep).join("/");
        return `src="${encodeURI(rel)}${anchor}"`;
      }
      return `${attr}="${blob(relAbs)}${anchor}"`;
    } else if (existsSync(abs) && statSync(abs).isDirectory()) {
      outPath = outForAbs(join(abs, "README.md"));
    } else {
      // repo file without extension (LICENSE, …) → GitHub blob
      return `${attr}="${blob(relAbs)}${anchor}"`;
    }
    const rel = relative(baseDir, outPath).split(sep).join("/");
    return `${attr}="${encodeURI(rel)}${anchor}"`;
  });
}

// ── Page template ────────────────────────────────────────────────────────────

const NAV_GROUPS = [
  // Root documents are not part of the generated archive — entries as
  // {label, repo} link out to GitHub, which renders the markdown directly.
  ["Overview", [
    { label: "Home (EN)", repo: "README.md" },
    { label: "首页（中文）", repo: "README.zh-CN.md" },
    { label: "Changelog", repo: "CHANGELOG.md" },
    { label: "Contributing", repo: "CONTRIBUTING.md" },
  ]],
  ["User Guide", ["docs/bak/user-guide/manual.md", "docs/bak/user-guide/manual.en.md", "docs/bak/user-guide/getting-started.md", "docs/bak/user-guide/auto-segmentation.md", "docs/bak/user-guide/seed-tools.md", "docs/bak/user-guide/painting-tools.md", "docs/bak/user-guide/exporting.md"]],
  ["Algorithms", ["docs/bak/algorithms/README.md", "docs/bak/algorithms/segmentation.md", "docs/bak/algorithms/seed-grow-fuse.md", "docs/bak/algorithms/eye-detection.md"]],
  ["Technical", ["docs/bak/technical/README.md", "docs/bak/technical/bvh-face-picking.md", "docs/bak/technical/shader-segment-highlight.md", "docs/bak/technical/fill-routing.md", "docs/bak/technical/undo-redo-history.md", "docs/bak/technical/export-pipeline.md", "docs/bak/technical/crash-diagnostics.md", "docs/bak/technical/bench-fuse-recommend.md"]],
  ["Developer", ["docs/bak/developer/ipc-reference.md", "docs/bak/developer/development.md"]],
  ["Cases", ["docs/bak/cases/README.md", "docs/bak/cases/01-3mf-end-to-end.md", "docs/bak/cases/TEMPLATE.md"]],
  ["Working docs · 中文", SOURCES.filter((s) => /docs[/\\]bak[/\\]0\d-/.test(s)).sort()],
];

const PAGE_TITLES = new Map(
  SOURCES.map((src) => {
    const h1 = readFileSync(src, "utf8").match(/^#\s+(.+)$/m);
    const fallback = relative(ROOT, src).split(sep).join("/");
    let title = h1 ? h1[1].trim() : fallback;
    if (src.endsWith("TEMPLATE.md")) title += " (template)";
    return [src, title];
  }),
);

const navLabel = (src) => {
  let t = PAGE_TITLES.get(src);
  if (src.endsWith("TEMPLATE.md")) t = "Case template";
  return t.length > 42 ? t.slice(0, 41) + "…" : t;
};

/** NAV_GROUPS mixes absolute paths (filtered SOURCES) with repo-relative
 *  strings — normalize both to absolute source paths. */
const toAbs = (p) => (isAbsolute(p) ? p : join(ROOT, p));

function buildSidebar(currentSrc) {
  const groups = NAV_GROUPS.map(([label, srcs]) => {
    const items = srcs
      .map((entry) => {
        if (typeof entry === "object") {
          return `<li><a href="${blob(entry.repo)}">${escapeHtml(entry.label)} ↗</a></li>`;
        }
        const src = toAbs(entry);
        const out = OUT_MAP.get(src);
        const rel = relative(dirname(OUT_MAP.get(currentSrc)), out).split(sep).join("/");
        const cur = src === currentSrc ? ' aria-current="page"' : "";
        return `<li><a href="${encodeURI(rel)}"${cur}>${escapeHtml(navLabel(src))}</a></li>`;
      })
      .join("\n");
    return `<div class="nav-group"><div class="nav-group-title">${label}</div><ul>${items}</ul></div>`;
  }).join("\n");
  return `<nav id="sidebar-nav">${groups}</nav>`;
}

/** Pages with a real translation counterpart — the topbar 中/EN button is
 *  rendered only on these (switching language elsewhere would be a lie).
 *  Key = source, value = the counterpart source it links to. */
const LANG_PAIRS = new Map([
  [join(ROOT, "docs/bak/user-guide/manual.md"), join(ROOT, "docs/bak/user-guide/manual.en.md")],
  [join(ROOT, "docs/bak/user-guide/manual.en.md"), join(ROOT, "docs/bak/user-guide/manual.md")],
]);

const escapeHtml = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

function pageCss() {
  return readFileSync(join(ROOT, "tools", "docs_site.css"), "utf8");
}

/** Depth-aware href from a page to the site icon (copied to docs/icon.png). */
function iconRel(src) {
  return encodeURI(relative(dirname(OUT_MAP.get(src)), join(DOCS, "icon.png")).split(sep).join("/"));
}

function renderPage(src, article, toc) {
  const title = PAGE_TITLES.get(src);
  const lang = src.endsWith("manual.md") ? "zh" : "en";
  const pairSrc = LANG_PAIRS.get(src);
  const langBtn = pairSrc
    ? `<a class="gh-link" id="lang-btn" href="${encodeURI(relative(dirname(OUT_MAP.get(src)), OUT_MAP.get(pairSrc)).split(sep).join("/"))}" title="${lang === "zh" ? "Switch to English" : "切换到中文"}">${lang === "zh" ? "EN" : "中文"}</a>`
    : "";
  const tocHtml = toc.length
    ? `<details class="toc" open><summary>On this page</summary><ul>${toc
        .map(([d, id, text]) => `<li class="toc-h${d}"><a href="#${id}">${escapeHtml(text)}</a></li>`)
        .join("")}</ul></details>`
    : "";
  return `<!DOCTYPE html>
<html lang="${lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${escapeHtml(title)} · ColorYourModel Docs</title>
<meta property="og:title" content="${escapeHtml(title)} · ColorYourModel Docs">
<meta property="og:description" content="Turn white-model STLs into region-based, multi-colour 3MFs ready for multi-material 3D printing.">
<meta property="og:image" content="${raw("assets/icon.png")}">
<link rel="icon" href="${iconRel(src)}">
<script>
// Theme bootstrap — runs before first paint so there is no flash.
try {
  var t = localStorage.getItem("cym-docs-theme");
  if (t !== "dark" && t !== "light") {
    t = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  document.documentElement.dataset.theme = t;
} catch (e) {}
</script>
<style>
${pageCss()}
</style>
</head>
<body>
<header id="topbar">
  <button id="menu-btn" aria-label="Toggle navigation">☰</button>
  <a class="brand" href="${encodeURI(relative(dirname(OUT_MAP.get(src)), "docs/README.html").split(sep).join("/"))}"><img class="brand-icon" src="${iconRel(src)}" alt="ColorYourModel logo"><strong>ColorYourModel</strong> <span>Docs</span></a>
  <div class="topbar-right">
    ${langBtn}
    <button id="theme-btn" aria-label="Toggle dark / light theme" title="Toggle theme">🌙</button>
    <a class="gh-link" href="${REPO_URL}" title="GitHub repository">GitHub ↗</a>
  </div>
</header>
<div id="layout">
  <aside id="sidebar">
    <input id="doc-filter" type="search" placeholder="Filter documents…" autocomplete="off">
    ${buildSidebar(src)}
    <div class="sidebar-foot">Generated from markdown ·<br><code>npm run docs:build</code></div>
  </aside>
  <main id="content">
    <article>
${article}
    </article>
    ${tocHtml}
  </main>
</div>
<script src="https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js"></script>
<script>
window.addEventListener("DOMContentLoaded", function () {
  var dark = document.documentElement.dataset.theme === "dark";
  var themeBtn = document.getElementById("theme-btn");
  if (themeBtn) {
    themeBtn.textContent = dark ? "\\u2600\\uFE0F" : "\\uD83C\\uDF19";
    themeBtn.addEventListener("click", function () {
      var next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      try { localStorage.setItem("cym-docs-theme", next); } catch (e) {}
      // Reload so the mermaid diagrams re-render under the new theme.
      location.reload();
    });
  }
  if (window.mermaid) {
    mermaid.initialize({ startOnLoad: true, theme: dark ? "dark" : "base", securityLevel: "loose",
      themeVariables: dark
        ? { primaryColor: "#1b2440", primaryTextColor: "#e2e8f0", primaryBorderColor: "#33406b",
            lineColor: "#7c8aa0", fontSize: "14px",
            fontFamily: "-apple-system, Segoe UI, PingFang SC, Microsoft YaHei, sans-serif" }
        : { primaryColor: "#eef2ff", primaryTextColor: "#1e293b", primaryBorderColor: "#c7d2fe",
            lineColor: "#64748b", fontSize: "14px",
            fontFamily: "-apple-system, Segoe UI, PingFang SC, Microsoft YaHei, sans-serif" },
      flowchart: { curve: "basis", padding: 12, htmlLabels: true } });
  } else {
    document.querySelectorAll("pre.mermaid").forEach(function (el) { el.classList.add("mermaid-offline"); });
  }
  var filter = document.getElementById("doc-filter");
  if (filter) filter.addEventListener("input", function () {
    var q = this.value.toLowerCase();
    document.querySelectorAll("#sidebar-nav li").forEach(function (li) {
      li.style.display = li.textContent.toLowerCase().indexOf(q) >= 0 ? "" : "none";
    });
  });
  var btn = document.getElementById("menu-btn");
  if (btn) btn.addEventListener("click", function () {
    document.getElementById("sidebar").classList.toggle("open");
  });
});
</script>
</body>
</html>
`;
}

// ── Build, prune & validate ──────────────────────────────────────────────────

const pages = [];
for (const src of SOURCES) {
  const article = rewriteLinks(renderArticle(src), src);
  const outPath = join(ROOT, OUT_MAP.get(src));
  mkdirSync(dirname(outPath), { recursive: true });
  writeFileSync(outPath, renderPage(src, article, extractToc(article)));
  pages.push(OUT_MAP.get(src));
}

// Site icon: copied into the archive root so every page (and a future GitHub
// Pages deploy) can reference it with a plain relative href.
copyFileSync(join(ROOT, "assets", "icon.png"), join(DOCS, "icon.png"));

// Prune generated html whose markdown source is gone (renames/deletions) so
// the archive never drifts into stale pages. Strictly bounded: ROOT_ARCHIVES
// are legacy root twins the generator no longer emits — prune them if found
// (the Vite entry index.html must never be touched). Hand-authored design
// prototypes have their own directory under docs/superpowers.
const generated = new Set(pages);
const ROOT_ARCHIVES = new Set(["README.html", "README.zh-CN.html", "CHANGELOG.html", "CONTRIBUTING.html"]);
for (const entry of readdirSync(ROOT)) {
  if (ROOT_ARCHIVES.has(entry) && !generated.has(entry)) {
    rmSync(join(ROOT, entry));
    console.log(`pruned stale archive: ${entry}`);
  }
}
// This hand-authored bilingual design has no generated Markdown twin.
const standaloneDesign = "docs/superpowers/specs/2026-12-04-reference-guided-segmentation-design.html";
const walkHtml = (dir) => {
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) {
      if (full === join(DOCS, "superpowers", "prototypes")) continue;
      walkHtml(full);
    } else if (entry.endsWith(".html")) {
      const rel = relative(ROOT, full).split(sep).join("/");
      if (rel !== standaloneDesign && !generated.has(rel)) {
        rmSync(full);
        console.log(`pruned stale archive: ${rel}`);
      }
    }
  }
};
walkHtml(DOCS);

// Existence check: every in-tree relative href AND img src must resolve to a
// real file (grep alone can't prove a rewritten link is alive). `#anchor`
// fragments are stripped before the check.
let broken = 0;
for (const page of pages) {
  const html = readFileSync(join(ROOT, page), "utf8");
  const pageDir = dirname(page);
  for (const m of html.matchAll(/(?:href|src)="([^"]*)"/g)) {
    const href = m[1];
    if (/^(https?:|mailto:|#|data:)/.test(href)) continue;
    const pathOnly = decodeURIComponent(href.split("#")[0]);
    if (pathOnly === "") continue;
    const target = resolve(ROOT, pageDir, pathOnly);
    if (!existsSync(target)) {
      console.error(`BROKEN LINK: ${page} -> ${href}`);
      broken++;
    }
  }
}

const mermaidPages = pages.filter((p) =>
  readFileSync(join(ROOT, p), "utf8").includes('class="mermaid"'),
).length;

if (broken) {
  console.error(`\n${broken} broken link(s) — archive NOT valid.`);
  process.exit(1);
}
console.log(`OK: ${pages.length} HTML archives, ${mermaidPages} with mermaid diagrams, 0 broken links.`);
console.log("Double-click docs/README.html (or any doc) to browse.");
