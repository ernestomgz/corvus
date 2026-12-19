# Corvus database

Corvus uses PostgreSQL. The application models live in [core/models.py](../web/core/models.py) and [accounts/models.py](../web/accounts/models.py). The [core migrations](../web/core/migrations) show how the schema evolves, including the backfills for note sources and daily study limits.

## Entity–relationship diagram

[![Corvus entity–relationship diagram showing accounts, decks, cards, review records, import records, and knowledge maps](database-relationships.png)](database-relationships.png)

Start with `Card` at the center. Each card belongs to one deck and can have many reviews, one scheduling record, and one review note. The image links to the full-size diagram for reading the field names.

## Accounts, decks, and content

| Model | Main fields and relationships |
| --- | --- |
| `User` | Account with a unique email and Django password authentication. Owns decks, cards, study presets, knowledge maps, review events, and imports. |
| `UserSettings` | One row per user. Stores defaults for the deck and preset, the account-wide daily new-card limit, and display preferences. Deleting the default deck or preset clears its reference. |
| `Deck` | Belongs to a user and has an optional parent deck. Sibling names are unique within a user's hierarchy, including at the top level. An optional `daily_study_limit` applies across the deck and its descendants. |
| `Card` | Belongs to a user and deck. Its UUID `id` is the primary key. Stores Markdown in `front_md` and `back_md`, tags as a PostgreSQL array, and attachment metadata as JSON. Uploaded files live in media storage. The optional `source_path` and `source_anchor` describe the imported note or legacy anchor. |
| `NoteSource` | One row per user, sync root deck, and vault-relative `source_path`. Stores the note type, such as `questions` or `exercises`, and its assignment priority. Study scopes match source paths and deck ancestry in application code. `Card` has no foreign key to `NoteSource`. |
| `StudySet` | A saved deck or tag scope, or a custom preset with a many-to-many deck selection and arrays of tags and source paths. An optional `source_root_deck` disambiguates vault-relative paths. Cards enter the preset by matching its criteria at study time. |

## Study state and history

| Model | Main fields and relationships |
| --- | --- |
| `SchedulingState` | At most one row per card, with the card UUID as its primary key. Holds the queue, next due time, interval, ease, repetitions, lapses, and learning step. |
| `Review` | One row per submitted rating. Links to the card and user and records the review time, rating, and timing and ease before and after the review. `deck_at_review` records the deck for daily limits even if the card moves later. `introduced_new_card` records whether the review used one place in the daily new-card limit. Older reviews can have null values for these fields. |
| `CardReviewNote` | At most one row per card, with the card UUID as its primary key. Holds a review flag, its optional note, and the time it was resolved. |

Deleting a deck cascades to its child decks and cards. Deleting a card cascades to its scheduling state, reviews, review note, and external keys. Updating or moving a card in place retains its UUID and the records that reference it.

## Imports and knowledge maps

| Model | Main fields and relationships |
| --- | --- |
| `Import` | User-owned import history with a kind, status, timestamp, and JSON summary. Both Markdown uploads and Anki imports create these records when applied. |
| `ImportSession` | UUID-based preview with a user, kind, status, source name, and a JSON payload holding parsed cards, proposed changes, and validation results. A session can link to one applied `Import` record. |
| `ExternalId` | Multiple rows can point to the same card. Each row has a `system`, a globally unique `external_key`, and optional JSON metadata. This provides a mapping from a source-system key to the card UUID. |
| `KnowledgeMap` | User-owned taxonomy with a slug unique per user. |
| `KnowledgeNode` | Belongs to a knowledge map and can have a parent node in the same map. Its identifier is unique within the map. A node's canonical `km:<map>:<node>` tag can appear in `Card.tags`, linking the two in study queries without a join table. |

### Example card identity

A card imported from `Electronics/BJT.md` might be stored in deck `Vault/Electronics/BJT.md` with `Card.import_id` set to `2a`. Obsidian writes `id:2a` beside the card marker. A later sync uses that marker ID to find the same card, even when the note moves. The card's UUID is what connects it to scheduling and review history. A separately imported Anki card uses an `ExternalId` key such as `example-guid:0`, where `0` is the card ordinal.

For the full import lifecycle see [How to import](HOW_TO_IMPORT.md).

## External ID audit for #40

| Key or field | Current use | Cleanup assessment |
| --- | --- | --- |
| `Card.id` | Primary key for card relationships and the card API. | Required. |
| `Card.import_id` | Hexadecimal `id:` marker for Markdown and Obsidian updates and vault sync checks. | Required. |
| `ExternalId` with `system='anki'` | The [Anki importer](../web/import_anki/services.py) resolves `guid:ordinal` to the existing card before updating it. | Keep these rows to preserve repeat imports. |
| `ExternalId` for a legacy Markdown `id::` anchor | The [Markdown importer](../web/import_md/services.py) uses the raw anchor as a fallback when a marker ID is absent. A reversed card uses the `__reverse` variant. The current source anchor can change while its old external alias still resolves. | Keep anchors and reverse aliases while supporting legacy notes. A null `Card.source_anchor` or a populated `Card.import_id` is insufficient evidence to delete an alias. |
| Generated Markdown source-location keys | The importer writes `md_` keys with an eight-character hexadecimal suffix and may add reverse or collision suffixes. Without a marker ID or anchor, repeat uploads create distinct cards unless the user confirms a similar-card suggestion in the web preview. The generated key participates in global key allocation and the importer's existence checks. | Best cleanup candidate once generated provenance is established and writes of unnecessary keys are retired. A legacy anchor can have the same shape, so the prefix, `system='logseq'`, and empty `extra` are insufficient to select rows for deletion. |
| `ExternalId` with `system='manual'` | No dedicated runtime lookup or automatic writer was found. Admin can manage these rows. The Markdown apply fallback checks a raw alias across systems, and global key allocation also sees these rows. | Review provenance and possible anchor use before classifying individual rows as removable. |

To inventory a database without changing it, count the rows by origin and inspect candidate aliases against the notes or import records that produced them.

```sql
SELECT system, COUNT(*) AS alias_count
FROM core_externalid
GROUP BY system
ORDER BY system;
```

This is a source-code audit. The card detail page and Django admin also display these aliases. For a later cleanup, establish which rows were generated without an anchor, preserve any ambiguous aliases, and verify Anki re-import, legacy forward and reverse anchor updates, marker-ID updates, and repeated imports without IDs. The cleanup should also cover collisions across users and the case where a card's source anchor changes after an import.
