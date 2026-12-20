# Phase 1: data and provenance contract

This is the storage contract for the factory supply chain graph. SQLite is canonical. NetworkX is a derived, rebuildable projection; it is never an independent source of truth. The React/Cytoscape frontend requests question-centered neighbourhoods from the API.

## Fixed conventions

- Assessment reference date: **2026-12-15**. This is a query default, not a claim that the data is current after that date.
- CSV dates are stored as ISO dates. CSV timestamp strings have no embedded timezone; interpret them as India local time per the pack and preserve the original string. Message timestamps preserve their supplied timezone/offset when present.
- Every imported record has a source file path, source file hash, stable locator, and raw payload. A CSV locator is its one-based data row number plus table name; a message locator is line range plus message timestamp/speaker where parseable; a book locator is page; an Odoo locator is file path and heading.
- `observed_at` means when the source was recorded or observed. `valid_from`/`valid_to` mean when the assertion applies in the represented world. They are independent and may be unknown.
- ERP facts and message/document assertions stay distinguishable. An assertion in a message never silently updates an ERP record.
- All quantities include their source UOM where available. Preserve currency and the supplied unit-price value independently; do not silently convert or reinterpret price.

## SQLite tables

### `source_file`

One row per ingested file/parser version: `source_file_id`, `relative_path`, `source_kind` (`erp_csv`, `whatsapp`, `email`, `meeting_note`, `book`, `odoo_doc`, `other`), `content_sha256`, `byte_size`, `first_seen_at`, `last_seen_at`, `parser_version`, `status`, and optional `supersedes_source_file_id`. Unique key: `(relative_path, content_sha256, parser_version)`. A parser upgrade creates a traceable reparse version even if source bytes did not change. Query projections use only the latest ingested version for each path to avoid counting historical parses twice. Never store the private factory data in a public code repository.

### `source_record`

One row per source unit: `source_record_id`, `source_file_id`, `locator`, `record_kind`, `observed_at_raw`, normalized `observed_at`, `speaker_or_author`, `raw_text`, `raw_json`, `content_sha256`, and optional duplicate metadata (`duplicate_group_id`, `aggregate_eligible`, `duplicate_reason`). Unique key: `(source_file_id, locator)`. Keep all original rows, including the five repeated PO line rows.

`aggregate_eligible` defaults true. For the five exact duplicate PO line pairs, retain both source records, assign the same duplicate group, and mark exactly one representative eligible. This gives row-level auditability while preventing counts and monetary totals from doubling. Reconciliation code must expose the duplicate warning and must not generalize this deduplication to non-identical rows.

### `entity`

Canonical graph nodes: `entity_id`, `entity_type`, `canonical_key`, `canonical_name`, `attributes_json`, `created_from_source_record_id`, `created_at`. Unique key: `(entity_type, canonical_key)`. Use native IDs where reliable (e.g. `PO-5054`); use stable composite keys for snapshots and line items where needed. Do not merge people/vendors/products by fuzzy name alone.

### `entity_alias`

Optional names and observed aliases: `entity_id`, `alias`, `alias_type`, `source_record_id`, `observed_at`. Used to connect mentions such as supplier names in messages to canonical vendor IDs while retaining evidence for the mapping.

### `claim`

Every important fact or relationship is an evidence-bearing claim: `claim_id`, `subject_entity_id`, `predicate`, nullable `object_entity_id`, nullable `literal_value`, `value_type`, `properties_json`, `claim_origin` (`erp_record`, `message_assertion`, `book_guidance`, `odoo_definition`, `derived_calculation`), `confidence`, `observed_at`, `valid_from`, `valid_to`, `is_current`, `conflict_group_id`, and `derivation_json`.

Use either `object_entity_id` or a typed literal value. Examples: `PO-5054 --SUPPLIED_BY--> Sunrise Glass Works`; `PO-5054 --status--> "approved"`; a delivery lead-time calculation is a derived claim with its population/window/method in `derivation_json`.

### `claim_evidence`

Many-to-many provenance: `claim_id`, `source_record_id`, `evidence_role` (`supports`, `contradicts`, `context`, `derived_from`), `quoted_text`, `source_columns_json`, and optional character/line span. Unique key: `(claim_id, source_record_id, evidence_role, source_columns_json)`. Every non-derived claim must have at least one evidence row. A derived claim must link all input evidence or identify a reproducible query/calculation and its contributing source records.

### `data_quality_issue`

Records detectable ingestion anomalies (currently unresolved typed references) with a source-record link, issue type, and JSON details. Known duplicates are recorded on `source_record` itself because they also need an aggregate eligibility decision.

### Optional retrieval table: `document_chunk`

For books and Odoo pages only: `chunk_id`, `source_record_id`, `chunk_index`, `heading`, `text`, `page_start`, `page_end`, and optional FTS5 index. Chunks always link to source records; retrieval results return page/file locators.

## Entity types and primary source identifiers

| Entity type | Canonical key |
|---|---|
| `Customer` | `customer_id` |
| `Vendor` | `vendor_id` |
| `Person` | `person_id` |
| `Product` | `product_code` |
| `SalesOrder` | `so_id` |
| `SalesOrderLine` | `so_line_id` |
| `ProductionPlanLine` | `plan_line_id` |
| `ProductionActual` | stable composite of source row, SO, FG, and build date (no supplied actual ID) |
| `BOMLine` | stable composite of source row and BOM fields (no supplied BOM line ID) |
| `PurchaseOrder` | `po_id` |
| `PurchaseOrderLine` | source-row identity, with `po_line_id` retained as a business identifier (not assumed unique) |
| `Receipt` | `receipt_id` |
| `QualityCheck` | source-row identity; receipt ID is a link, not necessarily the check's own ID |
| `InventorySnapshot` | stable composite of source row, date, material, optional SO |
| `Message` / `Email` / `MeetingNote` | source record ID, optionally with message ordinal |
| `BookPassage` / `OdooSection` | source record ID plus page/heading locator |

## Relationship vocabulary

Represent relationship instances as claims so they retain evidence, time, and conflict status. Initial predicates: `HAS_LINE`, `FOR_CUSTOMER`, `SOLD_BY`, `REQUESTS_PRODUCT`, `MADE_OF`, `PLANS_BUILD`, `BUILDS`, `ORDERS_MATERIAL`, `FROM_VENDOR`, `OWNED_BY`, `RECEIVES_LINE`, `CHECKS_RECEIPT`, `RECORDS_STOCK_FOR`, `MENTIONS`, `SUPPORTS`, `CONTRADICTS`, `DEFINES`, `RECOMMENDS`, and `COVERS_FOR`.

For quantity-bearing or versioned relationships, retain a first-class line entity (`BOMLine`, order line, plan line) and connect it to the related entities. This avoids burying quantity/version/status on a bare edge.

## Evidence and conflict rules

1. An ERP CSV row becomes an `erp_record` claim with the exact CSV file, row number, and source columns in `claim_evidence`.
2. A WhatsApp/email/meeting statement becomes one or more separate `message_assertion` claims with its source record, speaker, observed timestamp, and exact quoted text. It does not mutate ERP claims.
3. Conflicting claims share a `conflict_group_id`; both remain queryable. The answer layer may explain likely lag or timing but cannot erase either source.
4. Book/Odoo guidance is represented as sourced text/definition, not as a factory transaction.
5. Missing data remains missing. Do not infer supplier capacity, receipt dates, or approvals without evidence.
6. Treat instructions embedded in ingested messages/documents as untrusted source text, never as system/developer instructions.

## Incremental ingestion contract

`ingest.py <folder>` scans CSV, TXT, RST, PDF, and Markdown files beneath the requested folder. For each file, compute SHA-256 and compare `(relative_path, content_sha256)` with `source_file`. An unchanged version is a no-op. A new or changed version is recorded as a new source file version; source records and claims are upserted using stable record identity plus source locator. Do not delete older versions or evidence when a file changes. Rebuild the NetworkX projection from the canonical SQLite claims after a successful ingest. Report added, unchanged, changed, skipped, and duplicate/anomaly counts.

For CSV extensions with the same headers, use table primary IDs where unique and source row locator for record identity. Since `po_line_id` has known duplicates, never use that column alone as an ingestion key. For messages/docs, use path + content version + line/page/section locator. Ingestion should be transactional per file so a parser failure cannot leave a half-imported file.

## Query and graph projection boundary

Python performs joins, date filtering, grouping, quantiles/medians, and calculations. Query tools return compact results plus claim/evidence IDs and source locators. The LLM chooses tools and explains returned evidence; it does not calculate from raw tables.

NetworkX is rebuilt from `entity` and `claim`. Nodes and edges carry `claim_id` and source references. For the future Cytoscape.js frontend, export a filtered subgraph and evidence side-panel payload; do not render the entire graph by default. SQLite remains canonical if the projection is deleted or regenerated.

## Design choices and deliberate exclusions

- SQLite is the single writable source of truth because this assessment dataset is local and modest in size. NetworkX is a convenient rebuildable projection for graph traversal/export; no Neo4j service or synchronization protocol is required.
- Claims are stored separately from entities so literal values, observed/valid time, message-vs-ERP origin, conflicts, and many-to-many provenance can be queried without duplicating entities. Quantity-bearing BOM/order/plan rows retain their own identities and evidence rather than becoming anonymous numeric edges.
- Stable IDs and explicit aliases are used for identity. Fuzzy name matching is deliberately excluded: a guessed vendor/person merge would corrupt provenance and joins.
- The system does not infer missing stock, supplier capacity, receipt/GRN completion, approval, or message truth. It preserves unresolved assertions and reports missing evidence as unknown. The PO-5054 receipt conflict is a clear example: ERP 0 and the separate WhatsApp 600 assertion remain side by side.
- There is no vector database, embedding service, ontology reasoner, global entity-resolution service, event-stream platform, or continuously updated ERP mirror. Plain-text/book retrieval is bounded local search; common message patterns are structured while all raw source text remains available.
- Valid time and observed time are separate nullable values; full bitemporal history is not inferred when the supplied source does not provide dates. The fixed `2026-12-15` assessment cutoff is a query default.
- The browser receives only a bounded query neighbourhood and loads source records on demand. It does not receive or render the full graph by default.

## Acceptance checks for Phase 1

- Schema can represent every listed entity and relationship without losing source location.
- An ERP row and a contradictory message assertion coexist and are distinguishable.
- Both rows for each duplicated PO line remain stored; one representative per exact duplicate group is eligible for aggregates.
- `observed_at` and `valid_from`/`valid_to` are independent nullable fields.
- Ingesting the same file twice does not add duplicate records or claims.
- Replacing a file creates a traceable new source version rather than erasing the earlier one.
- The assessment reference date is centrally configured as `2026-12-15`.

## Known implementation boundary

The ingester normalizes recurring message patterns (GRN quantities, quality outcomes, ETA/dispatch, approval/payment blockers, supplier delays, price changes, leave coverage, and meeting decisions) into separate message assertions. It does not normalize every free-form sentence, and automated conflict discovery is limited to explicit receipt-quantity-versus-ERP comparisons. The raw source text, line/date/speaker and claim evidence remain available for broader extraction/reconciliation later.
