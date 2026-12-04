import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import { test } from "node:test";
import ts from "typescript";

const require = createRequire(import.meta.url);
const root = path.resolve(import.meta.dirname, "..");
const source = fs.readFileSync(path.join(root, "app/admin/tin-tuc/page.tsx"), "utf8");
function apiHarness(responses) {
  const calls = [];
  const exports = {};
  const code = ts.transpileModule(fs.readFileSync(path.join(root, "app/admin/api.ts"), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  vm.runInNewContext(code, { exports, Error, TypeError, setTimeout: (fn) => fn(),
    require: () => ({ resolveApiBase: () => "https://api.test" }),
    fetch: async (url, options) => {
      calls.push({ url, options });
      const next = responses.shift();
      if (next instanceof Error) throw next;
      assert.ok(next, "unexpected API request");
      return { ok: true, json: async () => next };
    },
  });
  return { calls, generate: exports.generatePostByAi };
}

test("AI API submits once and polls job until complete", async () => {
  const result = { post: { title: "Draft", is_published: false }, image_count: 4 };
  const h = apiHarness([{ id: "job-1", status: "pending" }, { id: "job-1", status: "running" },
    { id: "job-1", status: "succeeded", result }]);
  assert.deepEqual(await h.generate("token", { topic: "Canvas" }), result);
  assert.equal(h.calls.filter((c) => c.options.method === "POST").length, 1);
  assert.match(h.calls[0].url, /\/post-jobs$/);
  assert.match(h.calls[1].url, /\/post-jobs\/job-1$/);
});

test("AI API surfaces failed job without another billable submission", async () => {
  const h = apiHarness([{ id: "job-2", status: "pending" },
    { id: "job-2", status: "failed", error: "Image generation failed" }]);
  await assert.rejects(h.generate("token", { topic: "Canvas" }), /Image generation failed/);
  assert.equal(h.calls.filter((c) => c.options.method === "POST").length, 1);
});

test("AI API retries only status reads after transient network failure", async () => {
  const h = apiHarness([{ id: "job-3", status: "pending" }, new TypeError("Failed to fetch"),
    { id: "job-3", status: "succeeded", result: { post: { title: "Recovered" } } }]);
  assert.equal((await h.generate("token", { topic: "Canvas" })).post.title, "Recovered");
  assert.equal(h.calls.filter((c) => c.options.method === "POST").length, 1);
});

function harness(generate) {
  const states = [];
  let cursor = 0;
  const react = { ...require("react"),
    useState(initial) {
      const i = cursor++;
      if (!(i in states)) states[i] = initial;
      return [states[i], (value) => { states[i] = typeof value === "function" ? value(states[i]) : value; }];
    },
    useRef(initial) { const i = cursor++; return states[i] ??= { current: initial }; },
    useMemo: (fn) => fn(), useEffect: () => {},
  };
  const exports = {};
  const code = ts.transpileModule(source, { compilerOptions: {
    module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, jsx: ts.JsxEmit.ReactJSX,
  } }).outputText;
  vm.runInNewContext(code, { exports, Error, require(name) {
    if (name === "react") return react;
    if (name === "react/jsx-runtime") return require(name);
    if (name === "next/dynamic") return { default: () => "Editor" };
    if (name === "../api") return { generatePostByAi: generate };
    if (name === "../useAdminToken") return { useAdminToken: () => ({ token: "test-token" }) };
    return { default: name };
  } });
  let tree;
  const render = () => { cursor = 0; tree = exports.default(); return tree; };
  const nodes = () => {
    const result = [];
    function walk(node) {
      if (Array.isArray(node)) return node.forEach(walk);
      if (!node || typeof node !== "object" || !node.props) return;
      result.push(node);
      for (const value of Object.values(node.props)) if (value !== node.props.onChange) walk(value);
    }
    walk(tree);
    return result;
  };
  const text = (node) => {
    if (Array.isArray(node)) return node.map(text).join("");
    if (node && typeof node === "object") return text(node.props?.children);
    return node == null || typeof node === "boolean" ? "" : String(node);
  };
  const button = (label) => nodes().find((n) => n.type === "button" && text(n).includes(label));
  const control = (label, type) => {
    const wrapper = nodes().find((n) => n.type === "label" && text(n).includes(label));
    assert.ok(wrapper, `label ${label}`);
    const children = Array.isArray(wrapper.props.children) ? wrapper.props.children : [wrapper.props.children];
    return children.find((n) => n?.type === type);
  };
  render();
  return { render, nodes, text, button, control };
}
function setup(generate) {
  const h = harness(generate);
  h.button("Tạo bằng AI").props.onClick(); h.render();
  h.control("Chủ đề bài viết", "input").props.onChange({ target: { value: "In ảnh canvas" } }); h.render();
  return h;
}

test("existing AI flow exposes bounded instructions, 1..4 images and explicit image/review guidance", () => {
  const h = setup(async () => ({}));
  const instructions = h.control("Hướng dẫn chi tiết", "textarea");
  assert.equal(instructions.props.maxLength, 6000);
  const count = h.control("Số ảnh trong bài", "select");
  assert.equal(count.props.value, 3);
  assert.deepEqual(Array.from(count.props.children, (n) => Number(n.props.value)), [1, 2, 3, 4]);
  const all = h.nodes().map(h.text).join(" ");
  assert.match(all, /1 ảnh bìa/);
  assert.match(all, /AI tạo mới/);
  assert.match(all, /kiểm tra.*sự thật/);
});

test("single flight submits real payload, displays checks, opens unsaved unpublished editor", async () => {
  let resolve;
  const calls = [];
  const h = setup((token, payload) => { calls.push({ token, payload }); return new Promise((r) => { resolve = r; }); });
  h.control("Hướng dẫn chi tiết", "textarea").props.onChange({ target: { value: "Không bịa giá bán" } });
  h.control("Số ảnh trong bài", "select").props.onChange({ target: { value: "2" } }); h.render();
  const click = h.button("Tạo bài viết").props.onClick;
  const first = click(); const second = click();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].payload.instructions, "Không bịa giá bán");
  assert.equal(calls[0].payload.inline_image_count, 2);
  h.render();
  assert.equal(h.button("Đang tạo").props.disabled, true);
  const modal = h.nodes().find((n) => n.props.title === "Tạo bài viết bằng AI");
  modal.props.onClose(); h.render();
  assert.equal(h.nodes().find((n) => n.props.title === modal.props.title).props.open, true);
  resolve({ post: { title: "AI title", is_published: true }, image_count: 3, validation_checks: ["Đủ ảnh theo yêu cầu", "HTML hợp lệ"] });
  await first; await second; h.render();
  assert.equal(h.control("Tiêu đề", "input").props.value, "AI title");
  assert.equal(h.control("Xuất bản ngay", "input").props.checked, false);
  assert.equal(h.nodes().find((n) => n.props.title === "Thêm tin tức").props.open, true);
  const all = h.nodes().map(h.text).join(" ");
  assert.match(all, /Đủ ảnh theo yêu cầu/); assert.match(all, /HTML hợp lệ/);
  assert.match(all, /chưa lưu/);
});

test("failure preserves manual draft and releases retry guard", async () => {
  let calls = 0;
  const h = setup(async () => { calls++; throw new Error("Image generation failed"); });
  h.control("Tiêu đề", "input").props.onChange({ target: { value: "Manual draft" } }); h.render();
  await h.button("Tạo bài viết").props.onClick(); h.render();
  assert.equal(h.control("Tiêu đề", "input").props.value, "Manual draft");
  assert.match(h.nodes().map(h.text).join(" "), /Image generation failed/);
  assert.equal(h.button("Tạo bài viết").props.disabled, false);
  await h.button("Tạo bài viết").props.onClick(); h.render();
  assert.equal(calls, 2);
});

test("legacy response remains usable and reopening clears stale success, checks and errors", async () => {
  let calls = 0;
  const h = setup(async () => {
    if (calls++) throw new Error("Retry failed");
    return { post: { title: "Generated draft" }, image_count: 4 };
  });
  await h.button("Tạo bài viết").props.onClick(); h.render();
  assert.match(h.nodes().map(h.text).join(" "), /Máy chủ không trả về danh sách/);
  assert.ok(h.nodes().some((n) => n.type === "p" && h.text(n).startsWith("AI đã điền")));
  h.button("Tạo bằng AI").props.onClick(); h.render();
  assert.ok(!h.nodes().some((n) => n.type === "p" && h.text(n).startsWith("AI đã điền")));
  assert.ok(!h.nodes().some((n) => n.props["aria-label"] === "Kiểm tra bài viết AI"));
  h.control("Chủ đề bài viết", "input").props.onChange({ target: { value: "Retry topic" } }); h.render();
  await h.button("Tạo bài viết").props.onClick(); h.render();
  assert.equal(h.control("Tiêu đề", "input").props.value, "Generated draft");
  assert.match(h.nodes().map(h.text).join(" "), /Retry failed/);
  h.button("Tạo bằng AI").props.onClick(); h.render();
  assert.doesNotMatch(h.nodes().map(h.text).join(" "), /Retry failed/);
});

test("invalid options never issue a request and retain the draft", async () => {
  let calls = 0;
  const h = setup(async () => { calls++; return {}; });
  h.control("Tiêu đề", "input").props.onChange({ target: { value: "Manual draft" } });
  h.control("Hướng dẫn chi tiết", "textarea").props.onChange({ target: { value: "x".repeat(6001) } }); h.render();
  await h.button("Tạo bài viết").props.onClick(); h.render();
  assert.equal(calls, 0);
  h.control("Hướng dẫn chi tiết", "textarea").props.onChange({ target: { value: "" } });
  h.control("Số ảnh trong bài", "select").props.onChange({ target: { value: "5" } }); h.render();
  await h.button("Tạo bài viết").props.onClick(); h.render();
  assert.equal(calls, 0);
  assert.equal(h.control("Tiêu đề", "input").props.value, "Manual draft");
});

test("API types expose optional backwards-compatible generation options and checks", () => {
  const file = ts.createSourceFile("api.ts", fs.readFileSync(path.join(root, "app/admin/api.ts"), "utf8"), ts.ScriptTarget.Latest, true);
  const members = (name) => file.statements.find((n) => ts.isTypeAliasDeclaration(n) && n.name.text === name).type.members;
  for (const [type, name, kind] of [["GeneratePostPayload", "instructions", ts.SyntaxKind.StringKeyword], ["GeneratePostPayload", "inline_image_count", ts.SyntaxKind.NumberKeyword], ["GeneratePostResult", "validation_checks", ts.SyntaxKind.ArrayType]]) {
    const member = members(type).find((n) => n.name.text === name);
    assert.ok(member?.questionToken, `${name} is optional`); assert.equal(member.type.kind, kind);
  }
});
