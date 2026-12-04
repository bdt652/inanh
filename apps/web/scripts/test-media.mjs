import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import vm from "node:vm";
import { test } from "node:test";
import ts from "typescript";

const root = path.resolve(import.meta.dirname, "..");
const require = createRequire(import.meta.url);
// Evaluate the actual TypeScript with isolated environment and no root .env reads.
function load(file, env = {}, browser = false) {
  const code = ts.transpileModule(fs.readFileSync(path.join(root, file), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, esModuleInterop: true, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const exports = {};
  vm.runInNewContext(code, {
    exports, URL, Set,
    process: { env, cwd: () => root },
    ...(browser ? { window: {} } : {}),
    require: (name) => {
      if (name === "node:fs") return { ...fs, existsSync: () => false };
      if (name === "../lib/image") return load("app/lib/image.ts", env, browser);
      return require(name);
    },
  }, { filename: file });
  return exports;
}
const env = {
  NEXT_PUBLIC_MEDIA_BASE_URL: " https://inanh24h.com/media/// ",
  NEXT_PUBLIC_MINIO_PUBLIC_BASE_URL: "https://media.inanh24h.com/inanh24h-media",
  NEXT_PUBLIC_BACKEND_URL: "https://api.inanh24h.com",
  NEXT_PUBLIC_API_URL: "https://api.inanh24h.com/api/v1",
  API_INTERNAL_URL: "http://api:8000/api/v1/",
};

test("resolveFileBase prioritizes media for browser and server, preserving fallbacks", () => {
  for (const browser of [false, true]) {
    assert.equal(load("app/lib/api-base.ts", env, browser).resolveFileBase(), "https://inanh24h.com/media");
  }
  assert.equal(load("app/lib/api-base.ts", { NEXT_PUBLIC_MEDIA_BASE_URL: "/media/" }).resolveFileBase(), "/media");
  assert.equal(load("app/lib/api-base.ts", { NEXT_PUBLIC_MINIO_PUBLIC_BASE_URL: "https://old/bucket/" }).resolveFileBase(), "https://old/bucket");
  assert.equal(load("app/lib/api-base.ts", { NEXT_PUBLIC_BACKEND_URL: "https://api.example" }, true).resolveFileBase(), "https://api.example/uploads");
});

test("normalizes legacy bucket URLs and backend paths without reencoding key/query", () => {
  const { normalizeImageUrl } = load("app/lib/image.ts", env);
  const suffix = "banners/a%20b%2Fc%252F%E1%BA%A3nh.webp?x=one%2Btwo&v=2#preview";
  for (const prefix of ["https://media.inanh24h.com/inanh24h-media/", "https://api.inanh24h.com/uploads/", "http://api.inanh24h.com/uploads/", "/uploads/", ""]) {
    assert.equal(normalizeImageUrl(prefix + suffix), "https://inanh24h.com/media/" + suffix, prefix);
  }
  assert.equal(normalizeImageUrl("/uploads/uploads/a.jpg"), "https://inanh24h.com/media/uploads/a.jpg");
  assert.equal(load("app/lib/image.ts", { NEXT_PUBLIC_MEDIA_BASE_URL: "/media" }).normalizeImageUrl("/uploads/a.jpg"), "/media/a.jpg");
});

test("does not alter unrelated URLs/assets or double-prefix media", () => {
  const { normalizeImageUrl } = load("app/lib/image.ts", env);
  for (const src of ["/Inanh/logo.png", "/_next/static/a.png", "/api/v1/products", "/media/banners/a.jpg", "https://inanh24h.com/media/a.jpg", "https://other.example/uploads/a.jpg", "https://media.inanh24h.com/other-bucket/a.jpg", "https://media.inanh24h.com.evil.test/inanh24h-media/a.jpg", "data:image/png;base64,abc", "//other.example/uploads/a.jpg", ""]) {
    assert.equal(normalizeImageUrl(src), src);
  }
});

test("fallback normalization remains compatible without media config", () => {
  assert.equal(load("app/lib/image.ts", { NEXT_PUBLIC_MINIO_PUBLIC_BASE_URL: "https://old/bucket/" }).normalizeImageUrl("/uploads/a.jpg"), "https://old/bucket/a.jpg");
  assert.equal(load("app/lib/image.ts", {}).normalizeImageUrl("/uploads/a.jpg"), "/uploads/a.jpg");
});

test("beforeFiles media rewrite uses internal origin and keeps existing routes", async () => {
  for (const internal of ["http://api:8000/api/v1/", "http://api:8000/api/v1", "http://api:8000/"]) {
    const config = load("next.config.ts", { ...env, API_INTERNAL_URL: internal }).default;
    const rewrites = await config.rewrites();
    const media = rewrites.beforeFiles.filter((r) => r.source === "/media/:path*");
    assert.equal(media.length, 1);
    assert.equal(media[0].destination, "http://api:8000/uploads/:path*");
    assert.equal(JSON.stringify(rewrites.beforeFiles.filter((r) => r.source !== "/media/:path*")), JSON.stringify([
      { source: "/tin-tuc.html", destination: "/tin-tuc" },
      { source: "/tin-tuc/:slug.html", destination: "/tin-tuc/:slug" },
      { source: "/san-pham/:slug.html", destination: "/san-pham/:slug" },
    ]));
  }
  const fallback = await load("next.config.ts", { NEXT_PUBLIC_BACKEND_URL: "https://api.example" }).default.rewrites();
  assert.equal(fallback.beforeFiles.find((r) => r.source === "/media/:path*").destination, "https://api.example/uploads/:path*");
});

test("rich HTML renderer normalizes old img src during server rendering", () => {
  const { createElement } = require("react");
  const { renderToStaticMarkup } = require("react-dom/server");
  const Renderer = load("app/components/RichContentRenderer.tsx", env).default;
  const html = '<p>Photo</p><img src="https://media.inanh24h.com/inanh24h-media/pages/a%20b.jpg?v=1&amp;x=2">';
  const rendered = renderToStaticMarkup(createElement(Renderer, { html }));
  assert.ok(rendered.includes('src="https://inanh24h.com/media/pages/a%20b.jpg?v=1&amp;x=2"'));
  assert.ok(!rendered.includes("media.inanh24h.com"));
});

test("configured absolute media host is allowed for next/image", () => {
  const config = load("next.config.ts", { NEXT_PUBLIC_MEDIA_BASE_URL: "https://cdn.example/media" }).default;
  assert.ok(config.images.remotePatterns.some((p) => p.hostname === "cdn.example" && p.pathname === "/media/**"));
});

test("banner and product images request high quality allowed by Next.js", () => {
  const config = load("next.config.ts", env).default;
  assert.ok(config.images.qualities?.includes(90), "quality 90 must be allowed by the optimizer");
  for (const file of ["app/components/BannerSlider.tsx", "app/components/ProductGrid.tsx",
    "app/san-pham/[slug]/ProductImageGallery.tsx"]) {
    const source = ts.createSourceFile(file, fs.readFileSync(path.join(root, file), "utf8"),
      ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
    let count = 0;
    function visit(node) {
      if ((ts.isJsxSelfClosingElement(node) || ts.isJsxOpeningElement(node)) && node.tagName.getText(source) === "Image") {
        count++;
        const attributes = node.attributes.properties.filter(ts.isJsxAttribute);
        const quality = attributes.find((attr) => attr.name.getText(source) === "quality");
        assert.equal(quality?.initializer?.expression?.getText(source), "90", file);
        if (file.includes("BannerSlider")) {
          const sizes = attributes.find((attr) => attr.name.getText(source) === "sizes");
          assert.equal(sizes?.initializer?.text, "100vw", "full-width banner must not advertise a 1200px cap");
        }
      }
      ts.forEachChild(node, visit);
    }
    visit(source);
    assert.ok(count > 0, file);
  }
});
