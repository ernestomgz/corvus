import { ButtonComponent, MarkdownRenderChild, MarkdownRenderer, Modal } from "obsidian";

import { markdownCodeMask, markdownImageDestinations } from "./markdown-syntax";
import type { ApplyDecision, PreviewCard, PreviewSession } from "./types";

const FILTERS = {
  all: "All",
  new: "New",
  updated: "Updated",
  invalid: "Invalid",
  unchanged: "Unchanged",
} as const;

type CardStatus = Exclude<keyof typeof FILTERS, "all">;

function cardStatus(card: PreviewCard): CardStatus {
  if (card.errors.length > 0) return "invalid";
  if (card.unchanged) return "unchanged";
  return card.existing ? "updated" : "new";
}

export class SyncPreviewModal extends Modal {
  private readonly selections = new Map<number, boolean>();
  private readonly canApplyNoteType: boolean;
  private applyButton?: ButtonComponent;

  private resolved = false;

  private resolver: ((value: ApplyDecision[] | null) => void) | null = null;

  private readonly markdownChildren: MarkdownRenderChild[] = [];

  constructor(app: Modal["app"], private readonly preview: PreviewSession, private readonly serverUrl: string) {
    super(app);
    this.modalEl.addClass("corvus-preview-modal");
    for (const card of preview.cards) {
      const status = cardStatus(card);
      if (status === "new" || status === "updated") this.selections.set(card.index, true);
    }
    this.canApplyNoteType = Boolean(preview.note_type_change && preview.cards.some((card) => card.existing && !card.errors.length));
  }

  async openAndWait(): Promise<ApplyDecision[] | null> {
    return await new Promise<ApplyDecision[] | null>((resolve) => {
      this.resolver = resolve;
      this.open();
    });
  }

  onOpen(): void {
    const { contentEl } = this;
    contentEl.empty();

    contentEl.createEl("h2", { text: "Corvus Sync Preview" });

    const summaryEl = contentEl.createDiv({ cls: "corvus-preview-summary" });
    summaryEl.createEl("div", { text: `Source: ${this.preview.source_path}` });
    summaryEl.createEl("div", { text: `Root deck: ${this.preview.root_deck_path}` });
    if (this.preview.note_type_change) {
      summaryEl.createEl("div", { text: `Note type will change to ${this.preview.note_type_change.replace(/-/g, " ")}.` });
    }

    if (this.preview.planned_decks.length > 0) {
      const decksEl = contentEl.createDiv({ cls: "corvus-preview-decks" });
      decksEl.createEl("strong", { text: "Decks needed by this preview" });
      const list = decksEl.createEl("ul");
      for (const deck of this.preview.planned_decks) {
        list.createEl("li", { text: deck });
      }
    }

    const toolbar = contentEl.createDiv({ cls: "corvus-preview-filters", attr: { role: "group", "aria-label": "Filter cards" } });
    const cardsContainer = contentEl.createDiv();
    const rows = this.preview.cards.map((card) => ({ status: cardStatus(card), element: this.renderCard(card) }));
    for (const row of rows) cardsContainer.appendChild(row.element);
    const empty = cardsContainer.createEl("p", { text: "No cards match this filter." });
    empty.hidden = rows.length > 0;
    const buttons = Object.entries(FILTERS).map(([status, label]) => {
      const count = status === "all" ? rows.length : rows.filter((row) => row.status === status).length;
      const button = toolbar.createEl("button", {
        text: `${label} (${count})`, attr: { type: "button", "aria-pressed": String(status === "all") },
      });
      button.addEventListener("click", () => {
        for (const other of buttons) other.setAttribute("aria-pressed", String(other === button));
        for (const row of rows) row.element.hidden = status !== "all" && status !== row.status;
        empty.hidden = count > 0;
      });
      return button;
    });

    const invalidCount = rows.filter((row) => row.status === "invalid").length;
    if (invalidCount > 0) {
      summaryEl.createEl("p", { text: `${invalidCount} invalid ${invalidCount === 1 ? "card" : "cards"} will be skipped. Fix the source and sync again to add those cards.` });
    }

    const actionsEl = contentEl.createDiv({ cls: "corvus-preview-actions" });
    new ButtonComponent(actionsEl)
      .setButtonText("Cancel")
      .onClick(() => this.finish(null));
    this.applyButton = new ButtonComponent(actionsEl)
      .setCta()
      .onClick(() => {
        const decisions: ApplyDecision[] = this.preview.cards.map((card) => ({
          index: card.index,
          action: this.selections.get(card.index) ? "apply" : "skip",
        }));
        this.finish(decisions);
      });
    this.updateApplyButton();
  }

  private updateApplyButton(): void {
    const count = [...this.selections.values()].filter(Boolean).length;
    const label = count === 0 && this.canApplyNoteType ? "Apply Note Type" : `Apply Selected (${count})`;
    this.applyButton?.setButtonText(label).setDisabled(count === 0 && !this.canApplyNoteType);
  }

  onClose(): void {
    for (const child of this.markdownChildren) {
      child.unload();
    }
    this.markdownChildren.length = 0;
    this.contentEl.empty();
    if (!this.resolved && this.resolver) {
      this.resolved = true;
      this.resolver(null);
    }
  }

  private finish(value: ApplyDecision[] | null): void {
    if (!this.resolver || this.resolved) {
      this.close();
      return;
    }
    this.resolved = true;
    this.resolver(value);
    this.close();
  }

  private renderCard(card: PreviewCard): HTMLElement {
    const status = cardStatus(card);
    const cardEl = document.createElement("div");
    cardEl.addClass("corvus-preview-card");
    if (card.errors.length > 0) {
      cardEl.addClass("is-error");
    } else if (card.existing) {
      cardEl.addClass("is-warning");
    }

    const headerEl = cardEl.createDiv({ cls: "corvus-preview-card-header" });
    const leftEl = headerEl.createDiv();
    leftEl.createEl("div", {
      cls: "corvus-preview-card-title",
      text: card.import_id ? `ID ${card.import_id}` : "New card",
    });
    leftEl.createEl("div", {
      cls: "corvus-preview-card-meta",
      text: `Line ${card.marker_line} | ${card.target_deck_path}`,
    });

    const rightEl = headerEl.createDiv({ cls: "corvus-preview-badges" });
    rightEl.createSpan({
      cls: "corvus-preview-badge",
      text: FILTERS[status],
    });
    if (card.will_write_back_id && this.selections.has(card.index)) {
      rightEl.createSpan({
        cls: "corvus-preview-badge",
        text: "Writes ID to note",
      });
    }
    if (card.metadata_changes?.deck) {
      rightEl.createSpan({
        cls: "corvus-preview-badge",
        text: "Deck changes",
      });
    }

    if (this.selections.has(card.index)) {
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = this.selections.get(card.index) ?? false;
      checkbox.setAttribute("aria-label", `Include ${card.marker_kind === "reverse" ? "reverse card" : "card"} at line ${card.marker_line}`);
      checkbox.addEventListener("change", () => {
        this.selections.set(card.index, checkbox.checked);
        this.updateApplyButton();
      });
      headerEl.prepend(checkbox);
    }

    this.renderMetadataChanges(cardEl, card);
    this.renderCardFace(cardEl, "Front", card.front_md || "(empty front)", "corvus-preview-card-front");
    this.renderCardFace(cardEl, "Back", card.back_md || "(empty back)", "corvus-preview-card-back");

    if (status !== "unchanged" && card.warnings.length > 0) {
      const warningsEl = cardEl.createDiv({ cls: "corvus-preview-errors" });
      warningsEl.createEl("strong", { text: "Warnings" });
      const list = warningsEl.createEl("ul");
      for (const warning of card.warnings) {
        list.createEl("li", { text: warning });
      }
    }

    if (card.errors.length > 0) {
      const errorsEl = cardEl.createDiv({ cls: "corvus-preview-errors" });
      errorsEl.createEl("strong", { text: "Errors" });
      const list = errorsEl.createEl("ul");
      for (const error of card.errors) {
        list.createEl("li", { text: error });
      }
    }

    return cardEl;
  }

  private renderMetadataChanges(parent: HTMLElement, card: PreviewCard): void {
    const changes = card.metadata_changes ?? {};
    const rows: string[] = [];

    if (changes.deck) {
      rows.push(`Deck: ${this.formatChangeValue(changes.deck.from)} -> ${this.formatChangeValue(changes.deck.to)}`);
    }
    if (changes.source_path) {
      rows.push(
        `Source note: ${this.formatChangeValue(changes.source_path.from)} -> ${this.formatChangeValue(
          changes.source_path.to,
        )}`,
      );
    }
    if (changes.source_anchor) {
      rows.push(
        `Source anchor: ${this.formatChangeValue(changes.source_anchor.from)} -> ${this.formatChangeValue(
          changes.source_anchor.to,
        )}`,
      );
    }
    if (rows.length === 0) {
      return;
    }

    const metaEl = parent.createDiv({ cls: "corvus-preview-metadata" });
    metaEl.createEl("strong", { text: "Metadata changes" });
    const list = metaEl.createEl("ul");
    for (const row of rows) {
      list.createEl("li", { text: row });
    }
  }

  private formatChangeValue(value: string | null | undefined): string {
    const cleaned = (value ?? "").trim();
    return cleaned || "(empty)";
  }

  private renderCardFace(
    parent: HTMLElement,
    label: string,
    markdown: string,
    cls: string,
  ): void {
    const sectionEl = parent.createDiv({ cls: "corvus-preview-card-face" });
    sectionEl.createEl("div", {
      cls: "corvus-preview-card-face-label",
      text: label,
    });
    const bodyEl = sectionEl.createDiv({ cls });
    const renderChild = new MarkdownRenderChild(bodyEl);
    this.markdownChildren.push(renderChild);
    const mediaBase = this.serverUrl.replace(/\/+$/, "");
    const images = markdownImageDestinations(markdown, markdownCodeMask(markdown));
    let withServerMedia = markdown;
    for (const { start, end, target } of images.reverse()) {
      if (/^\/media\/\d+\/[a-f\d]{40}(?:\.[\w-]+)?$/i.test(target)) {
        withServerMedia = `${withServerMedia.slice(0, start)}${mediaBase}${target}${withServerMedia.slice(end)}`;
      }
    }
    void MarkdownRenderer.render(this.app, withServerMedia, bodyEl, "", renderChild);
  }
}
