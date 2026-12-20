PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS source_file (
  source_file_id INTEGER PRIMARY KEY,
  relative_path TEXT NOT NULL,
  source_kind TEXT NOT NULL,
  content_sha256 TEXT NOT NULL,
  byte_size INTEGER NOT NULL,
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  parser_version TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'ingested',
  supersedes_source_file_id INTEGER REFERENCES source_file(source_file_id),
  UNIQUE(relative_path, content_sha256, parser_version)
);
CREATE TABLE IF NOT EXISTS source_record (
  source_record_id INTEGER PRIMARY KEY,
  source_file_id INTEGER NOT NULL REFERENCES source_file(source_file_id),
  locator TEXT NOT NULL,
  record_kind TEXT NOT NULL,
  observed_at_raw TEXT,
  observed_at TEXT,
  speaker_or_author TEXT,
  raw_text TEXT,
  raw_json TEXT,
  content_sha256 TEXT NOT NULL,
  duplicate_group_id TEXT,
  aggregate_eligible INTEGER NOT NULL DEFAULT 1 CHECK(aggregate_eligible IN (0,1)),
  duplicate_reason TEXT,
  UNIQUE(source_file_id, locator)
);
CREATE TABLE IF NOT EXISTS entity (
  entity_id TEXT PRIMARY KEY,
  entity_type TEXT NOT NULL,
  canonical_key TEXT NOT NULL,
  canonical_name TEXT NOT NULL,
  attributes_json TEXT NOT NULL DEFAULT '{}',
  created_from_source_record_id INTEGER REFERENCES source_record(source_record_id),
  created_at TEXT NOT NULL,
  UNIQUE(entity_type, canonical_key)
);
CREATE TABLE IF NOT EXISTS entity_alias (
  entity_id TEXT NOT NULL REFERENCES entity(entity_id),
  alias TEXT NOT NULL,
  alias_type TEXT NOT NULL,
  source_record_id INTEGER REFERENCES source_record(source_record_id),
  observed_at TEXT,
  PRIMARY KEY(entity_id, alias, alias_type, source_record_id)
);
CREATE TABLE IF NOT EXISTS claim (
  claim_id TEXT PRIMARY KEY,
  subject_entity_id TEXT NOT NULL REFERENCES entity(entity_id),
  predicate TEXT NOT NULL,
  object_entity_id TEXT REFERENCES entity(entity_id),
  literal_value TEXT,
  value_type TEXT,
  properties_json TEXT NOT NULL DEFAULT '{}',
  claim_origin TEXT NOT NULL CHECK(claim_origin IN ('erp_record','message_assertion','book_guidance','odoo_definition','derived_calculation')),
  confidence REAL,
  observed_at TEXT,
  valid_from TEXT,
  valid_to TEXT,
  is_current INTEGER NOT NULL DEFAULT 1 CHECK(is_current IN (0,1)),
  conflict_group_id TEXT,
  derivation_json TEXT,
  CHECK((object_entity_id IS NOT NULL AND literal_value IS NULL) OR (object_entity_id IS NULL AND literal_value IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS claim_subject_idx ON claim(subject_entity_id, predicate);
CREATE INDEX IF NOT EXISTS claim_conflict_idx ON claim(conflict_group_id);
CREATE TABLE IF NOT EXISTS claim_evidence (
  claim_id TEXT NOT NULL REFERENCES claim(claim_id),
  source_record_id INTEGER NOT NULL REFERENCES source_record(source_record_id),
  evidence_role TEXT NOT NULL CHECK(evidence_role IN ('supports','contradicts','context','derived_from')),
  quoted_text TEXT,
  source_columns_json TEXT NOT NULL DEFAULT '[]',
  span_start INTEGER,
  span_end INTEGER,
  PRIMARY KEY(claim_id, source_record_id, evidence_role, source_columns_json)
);
CREATE TABLE IF NOT EXISTS document_chunk (
  chunk_id TEXT PRIMARY KEY,
  source_record_id INTEGER NOT NULL REFERENCES source_record(source_record_id),
  chunk_index INTEGER NOT NULL,
  heading TEXT,
  text TEXT NOT NULL,
  page_start INTEGER,
  page_end INTEGER,
  UNIQUE(source_record_id, chunk_index)
);
CREATE TABLE IF NOT EXISTS data_quality_issue (
  issue_id INTEGER PRIMARY KEY,
  source_record_id INTEGER NOT NULL REFERENCES source_record(source_record_id),
  issue_type TEXT NOT NULL,
  details_json TEXT NOT NULL,
  UNIQUE(source_record_id, issue_type, details_json)
);
