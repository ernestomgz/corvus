import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { build } from "esbuild";

const { outputFiles } = await build({
  stdin: {
    contents: 'export { SyncPreviewModal } from "./src/preview-modal"; export { Element } from "obsidian";',
    resolveDir: fileURLToPath(new URL("../", import.meta.url)),
  },
  bundle: true,
  format: "esm",
  write: false,
  plugins: [{
    name: "mock-obsidian",
    setup(builder) {
      builder.onResolve({ filter: /^obsidian$/ }, () => ({ path: "obsidian", namespace: "mock" }));
      builder.onLoad({ filter: /.*/, namespace: "mock" }, () => ({ contents: `
        export class Element {
          constructor(tag, { text, cls, attr } = {}) {
            this.tag = tag;
            this.textContent = text;
            this.cls = cls;
            this.attrs = { ...attr };
            this.children = [];
          }
          createEl(tag, options) { return this.appendChild(new Element(tag, options)); }
          createDiv(options) { return this.createEl("div", options); }
          createSpan(options) { return this.createEl("span", options); }
          appendChild(child) { this.children.push(child); return child; }
          prepend(child) { this.children.unshift(child); }
          setAttribute(key, value) { this.attrs[key] = value; }
          addEventListener(event, callback) { this[event] = callback; }
          addClass() {}
          empty() { this.children = []; }
        }
        export class Modal {
          constructor(app) { this.app = app; this.contentEl = new Element("div"); this.modalEl = new Element("div"); }
          open() { this.onOpen(); }
          close() { this.onClose(); }
        }
        export class ButtonComponent {
          constructor(parent) { this.buttonEl = parent.createEl("button"); }
          setCta() { return this; }
          setDisabled(value) { this.buttonEl.disabled = value; return this; }
          setButtonText(value) { this.buttonEl.textContent = value; return this; }
          onClick(callback) { this.buttonEl.click = callback; return this; }
        }
        export class MarkdownRenderChild { unload() {} }
        export class MarkdownRenderer { static async render() {} }
      ` }));
    },
  }],
});

const { SyncPreviewModal, Element } = await import(
  `data:text/javascript;base64,${Buffer.from(outputFiles[0].contents).toString("base64")}`
);
globalThis.document = { createElement: (tag) => new Element(tag) };

function card(index, properties = {}) {
  return {
    index, marker_line: index + 1, marker_kind: "card", errors: [], warnings: [],
    front_md: `Front ${index}`, back_md: `Back ${index}`, ...properties,
  };
}

test("switching filters keeps selections and allows applying the valid subset", async () => {
  const modal = new SyncPreviewModal({}, {
    summary: {}, planned_decks: [], cards: [card(0), card(1, { existing: true }),
      card(2, { errors: ["Missing answer."] }), card(3, { existing: true, unchanged: true })],
  }, "https://corvus.example");
  const result = modal.openAndWait();
  const [,, toolbar, list, actions] = modal.contentEl.children;
  const [all, created, updated, invalid, unchanged] = toolbar.children;
  const apply = actions.children[1];
  const checkbox = list.children[0].children[0].children[0];
  const visible = () => list.children.slice(0, 4).map((row, index) => !row.hidden ? index : null).filter((index) => index !== null);
  assert.deepEqual(toolbar.children.map((button) => button.textContent), ["All (4)", "New (1)", "Updated (1)", "Invalid (1)", "Unchanged (1)"]);
  assert.equal(apply.textContent, "Apply Selected (2)");
  created.click();
  assert.deepEqual(visible(), [0]);
  checkbox.checked = false;
  checkbox.change();
  invalid.click();
  assert.deepEqual(visible(), [2]);
  assert.equal(list.children[2].children[0].children.some((element) => element.tag === "input"), false);
  unchanged.click();
  assert.deepEqual(visible(), [3]);
  updated.click();
  assert.deepEqual(visible(), [1]);
  all.click();
  assert.equal(checkbox.checked, false);
  assert.equal(apply.textContent, "Apply Selected (1)");
  assert.equal(apply.disabled, false);
  apply.click();
  assert.deepEqual(await result, [
    { index: 0, action: "skip" }, { index: 1, action: "apply" },
    { index: 2, action: "skip" }, { index: 3, action: "skip" },
  ]);
});
