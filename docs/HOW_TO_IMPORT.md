# Corvus Markdown Import

Corvus imports Markdown notes into fixed front/back cards. Import behavior is intentionally not configurable.

## Supported Markers

Only these markers are valid:

- `#card`: creates one card. The back stops at the first blank line.
- `#card-reverse`: creates two cards. The second card swaps front and back.
- `#long-card`: creates one card. The back may contain single blank lines.
- `#long-card-reverse`: creates two long cards. The second card swaps front and back.

Markers such as `#card/reverse`, `#photo-card`, or custom markers are ignored.

## Basic Cards

```md
What is the capital of France?
#card
Paris
```

The front is the text before the marker. The back is the text after the marker until the first blank line.

The marker can also be inline:

```md
## Capital of France #card
Paris
```

Each side needs content. A heading used as the question, a formula, an image, or a code block can supply a side. The preview shows **Missing question** or **Missing answer** with the note and marker line. You can apply the selected valid cards, then fix and import the skipped cards separately.

Leave a blank line before the next short card's standalone question. A question on the same line as its marker already marks the beginning of a new card.

```md
What does `git status` show? #card
The working tree status.

What does `git diff` show?
#card
Unstaged changes.
```

### Code and images

Inline code and fenced blocks work on both sides. Corvus preserves blank lines within a fence, even in a short card. The marker inside this code example is literal text.

````md
What does `#card` mean in this example? #card
```markdown
A question #card

An answer
```
````

An escaped `\#card` also stays literal. Image examples inside code stay literal. A real image link can include spaces or parentheses in its filename, alt text, and an optional title.

```md
Which circuit is this? #card
![Circuit diagram](<Images/diagram final.png> "Circuit layout")
```

### Lists

Lists keep their indentation and starting number in preview and review.

```md
Which checks are still pending?
3. Check the collector current.
   - Compare it with the expected value.
4. Check the emitter voltage.
#card
Both readings should match the circuit analysis.
```

## Reverse Cards

```md
## Capital of France #card-reverse
Paris
```

This creates:

- Front: `Capital of France`, Back: `Paris`
- Front: `Paris`, Back: `Capital of France`

## Long Cards

Use long cards when the back needs paragraphs or single blank lines. Two consecutive blank lines end the card.

```md
# Physics
## Energy
Conservation of energy
#long-card
Energy cannot be created or destroyed.

It can only be transformed.


This text is outside the card.
```

## IDs And Tags

### YAML Frontmatter

Corvus reads a small set of kebab-case YAML frontmatter keys. Unknown keys are allowed and ignored.

Checked keys:

- `card-tags`: imported by Corvus. Tags listed here are applied to every card parsed from that Markdown file.
- `card-heading-context`: imported by Corvus. Set to `false` to stop Corvus from prepending the Markdown heading hierarchy to each card front.

`card-tags` can be a YAML list:

```md
---
card-tags:
  - calculus
  - exam
---

Derivative of x^2
#card
2x
```

or a comma/semicolon-separated string:

```md
---
card-tags: calculus, exam
---

Derivative of sin(x)
#card
cos(x)
```

Card-level `tags::` lines are still supported and are combined with `card-tags`:

```md
---
card-tags:
  - calculus
---

Derivative of e^x
#card
tags:: exam
e^x
```

On update, imported tags are replaced by the current imported tags. Removing a tag from frontmatter removes it from the updated card.

By default, Corvus prepends the current heading hierarchy to each card front:

```md
# Calculus
## Derivatives
What is a derivative?
#card
Instantaneous rate of change.
```

Front:

```txt
Calculus > Derivatives
What is a derivative?
```

Disable that file-wide with `card-heading-context: false`:

```md
---
card-heading-context: false
---

# Calculus
## Derivatives
What is a derivative?
#card
Instantaneous rate of change.
```

Front:

```txt
What is a derivative?
```

A card on a heading line uses that heading as its question and includes only the heading's parents in the breadcrumb. An H1 has no parent. A standalone marker directly under a heading can use that heading as its question. The final `##` in `## Derivatives ##` is heading syntax. A hashtag such as `#revision` and a YAML `title` stay outside the heading hierarchy.

Inline IDs are supported:

```md
Capital of Spain #card id:1a2b
Madrid
```

Metadata lines after the marker are also supported:

```md
Capital of Germany
#card
id:: geo_germany_capital
tags:: geography, europe
Berlin
```

For reverse cards, inline IDs can provide one ID for each generated card:

```md
Capital of Italy #card-reverse id:10|11
Rome
```

## Note Decks

Each Markdown file gets its own deck, including the `.md` extension. Folders group those decks. With `STEM` selected as the parent, `Electronics/BJT.md` goes to `STEM/Electronics/BJT.md`. Leave the parent blank to import into `Electronics/BJT.md` at the top level. A standalone `.md` file can also be imported without a parent deck.

Folder names ending in `.md` use `%2E` in place of the dot before `md`, and literal `%` in folder names becomes `%25`. The note and attachment paths used for media and study presets keep their original names.

## From upload to review

Use the **Import** page for Markdown (`.md`), ZIP archives of Markdown notes (`.zip`), and Anki packages (`.apkg`). Filter the deck picker by deck name or path. Markdown can import at the top level, and Anki needs a destination deck.

Markdown uploads open a preview by default. Filter by **New**, **Updated**, **Invalid**, or **Unchanged**. **Apply selected** saves the checked new and updated cards across all filters. Invalid and unchanged cards are skipped automatically. To import a valid upload immediately, clear the preview checkbox before uploading.

For Markdown cards without an ID, the web preview may show **Similar cards** based on question wording. Compare the existing card before choosing an update. **Create new card** is the default, and clearing **Include** skips the incoming card. A confirmed match keeps its card ID and review history and uses the incoming note's deck and source path.

1. The upload view in `web/import_md/views.py` accepts a Markdown file or ZIP. Obsidian sends the note and its attachments through the API in `web/api/views.py`.
2. `web/import_md/services.py` opens the archive, reads the Markdown, builds the front and back around each marker, and resolves attachment paths. The preview records cards and validation errors. Vault Sync Check uses the same parser in read-only mode.
3. Apply creates or updates `Card` rows. `front_md` and `back_md` store Markdown. Updating by an existing card ID preserves its scheduling state. Obsidian writes new IDs to the original marker, even when a TikZ block earlier in the note was converted to an image for upload.
4. `web/core/services/markdown_renderer.py` turns the stored Markdown into sanitized HTML for import preview, card details, and review. The browser typesets math. Raw TikZ fences display as code. The Obsidian plugin renders supported TikZ blocks in Obsidian and uploads them as PNG attachments that the web app displays as images.

## Media

Media references are copied into Corvus media storage. Markdown image syntax and Obsidian wiki media syntax are supported:

```md
Identify the diagram
#card
![Diagram](attachments/diagram.png)
```

```md
Identify the image
#card
![[image.png]]
```
