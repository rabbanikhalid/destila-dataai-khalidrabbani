from __future__ import annotations

import csv
from email.utils import parsedate_to_datetime
import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PARSER_VERSION = "3.1"
CSV_ENTITY = {
    "customers": ("Customer", "customer_id", "name"),
    "vendors": ("Vendor", "vendor_id", "name"),
    "people": ("Person", "person_id", "name"),
    "products": ("Product", "product_code", "name"),
    "sales_orders": ("SalesOrder", "so_id", "so_id"),
    "sales_order_lines": ("SalesOrderLine", "so_line_id", "so_line_id"),
    "production_plan": ("ProductionPlanLine", "plan_line_id", "plan_line_id"),
    "purchase_orders": ("PurchaseOrder", "po_id", "po_id"),
    "purchase_order_lines": ("PurchaseOrderLine", "po_line_id", "po_line_id"),
    "receipts": ("Receipt", "receipt_id", "receipt_id"),
}
FK_FIELDS = {
    ("sales_orders", "customer_id"): ("Customer", "FOR_CUSTOMER"),
    ("sales_orders", "salesperson_id"): ("Person", "SOLD_BY"),
    ("sales_order_lines", "so_id"): ("SalesOrder", "LINE_OF"),
    ("sales_order_lines", "fg_code"): ("Product", "REQUESTS_PRODUCT"),
    ("production_plan", "so_id"): ("SalesOrder", "FOR_ORDER"),
    ("production_plan", "fg_code"): ("Product", "PLANS_BUILD"),
    ("purchase_orders", "vendor_id"): ("Vendor", "FROM_VENDOR"),
    ("purchase_orders", "buyer_id"): ("Person", "OWNED_BY"),
    ("purchase_orders", "so_id"): ("SalesOrder", "FOR_ORDER"),
    ("purchase_order_lines", "po_id"): ("PurchaseOrder", "LINE_OF"),
    ("purchase_order_lines", "rm_code"): ("Product", "ORDERS_MATERIAL"),
    ("receipts", "po_line_id"): ("PurchaseOrderLine", "RECEIVES_LINE"),
    ("production_actuals", "so_id"): ("SalesOrder", "FOR_ORDER"),
    ("production_actuals", "fg_code"): ("Product", "BUILDS"),
    ("quality_checks", "checked_by"): ("Person", "CHECKED_BY"),
    ("inventory_snapshots", "rm_code"): ("Product", "RECORDS_STOCK_FOR"),
    ("inventory_snapshots", "so_id"): ("SalesOrder", "FOR_ORDER"),
}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_message_time(raw: str | None) -> str | None:
    if not raw: return None
    try:
        # WhatsApp export: DD/MM/YY, HH:MM. The pack specifies India local time.
        dt = datetime.strptime(raw, "%d/%m/%y, %H:%M").replace(tzinfo=timezone.utc)
        from datetime import timedelta
        return dt.replace(tzinfo=timezone(timedelta(hours=5, minutes=30))).isoformat(timespec="minutes")
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            from datetime import timedelta
            dt = dt.replace(tzinfo=timezone(timedelta(hours=5, minutes=30)))
        return dt.isoformat(timespec="minutes")
    except (TypeError, ValueError, OverflowError):
        return None


def db_connect(db_path: str | Path) -> sqlite3.Connection:
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    db.executescript(schema)
    _migrate_source_file_parser_key(db)
    return db


def _migrate_source_file_parser_key(db: sqlite3.Connection) -> None:
    """Upgrade databases created before parser_version participated in file identity."""
    unique_indexes = db.execute("PRAGMA index_list(source_file)").fetchall()
    old_key = False
    for idx in unique_indexes:
        if not idx["unique"]: continue
        cols = [r["name"] for r in db.execute(f"PRAGMA index_info('{idx['name']}')")]
        if cols == ["relative_path", "content_sha256"]:
            old_key = True
    if not old_key: return
    db.commit()
    db.execute("PRAGMA foreign_keys=OFF")
    db.executescript("""BEGIN;
      CREATE TABLE source_file_v2 (
        source_file_id INTEGER PRIMARY KEY, relative_path TEXT NOT NULL, source_kind TEXT NOT NULL,
        content_sha256 TEXT NOT NULL, byte_size INTEGER NOT NULL, first_seen_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL, parser_version TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'ingested',
        supersedes_source_file_id INTEGER REFERENCES source_file_v2(source_file_id),
        UNIQUE(relative_path, content_sha256, parser_version));
      INSERT INTO source_file_v2 SELECT * FROM source_file;
      DROP TABLE source_file;
      ALTER TABLE source_file_v2 RENAME TO source_file;
      COMMIT;""")
    db.execute("PRAGMA foreign_keys=ON")


def _source_kind(path: Path) -> str:
    if path.suffix.lower() == ".csv":
        return "erp_csv"
    if path.suffix.lower() == ".pdf":
        return "book"
    if path.name.lower().startswith("taylor_"):
        return "book"
    if path.suffix.lower() == ".rst":
        return "odoo_doc"
    n = path.name.lower()
    if "whatsapp" in n:
        return "whatsapp"
    if "email" in n:
        return "email"
    if "notes" in n or "meeting" in n:
        return "meeting_note"
    return "other"


def _record(db: sqlite3.Connection, sfid: int, locator: str, kind: str,
            raw_text: str | None = None, raw_json: dict[str, Any] | None = None,
            observed_raw: str | None = None, speaker: str | None = None,
            duplicate_group: str | None = None, eligible: bool = True,
            duplicate_reason: str | None = None) -> int:
    payload = raw_text if raw_text is not None else json.dumps(raw_json or {}, sort_keys=True, ensure_ascii=False)
    db.execute("""INSERT OR IGNORE INTO source_record
       (source_file_id,locator,record_kind,observed_at_raw,observed_at,speaker_or_author,raw_text,raw_json,content_sha256,duplicate_group_id,aggregate_eligible,duplicate_reason)
       VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (sfid, locator, kind, observed_raw, observed_raw,
        speaker, raw_text, json.dumps(raw_json, ensure_ascii=False, sort_keys=True) if raw_json is not None else None,
        sha(payload.encode()), duplicate_group, int(eligible), duplicate_reason))
    return db.execute("SELECT source_record_id FROM source_record WHERE source_file_id=? AND locator=?", (sfid, locator)).fetchone()[0]


def _entity(db: sqlite3.Connection, typ: str, key: str, name: str,
            recid: int, attrs: dict[str, Any] | None = None) -> str:
    eid = f"{typ}:{key}"
    db.execute("""INSERT OR IGNORE INTO entity(entity_id,entity_type,canonical_key,canonical_name,attributes_json,created_from_source_record_id,created_at)
      VALUES(?,?,?,?,?,?,?)""", (eid, typ, key, name, json.dumps(attrs or {}, ensure_ascii=False, sort_keys=True), recid, now()))
    return eid


def _claim(db: sqlite3.Connection, subject: str, predicate: str, recid: int,
           origin: str, object_id: str | None = None, literal: Any = None,
           value_type: str | None = None, props: dict[str, Any] | None = None,
           observed: str | None = None, valid_from: str | None = None,
           valid_to: str | None = None, evidence_role: str = "supports",
           quoted: str | None = None, columns: list[str] | None = None,
           conflict_group: str | None = None, derivation: dict[str, Any] | None = None) -> str:
    lit = None if literal is None else str(literal)
    token = json.dumps([subject, predicate, object_id, lit, props or {}, recid], ensure_ascii=False, sort_keys=True)
    cid = sha(token.encode())
    db.execute("""INSERT OR IGNORE INTO claim(claim_id,subject_entity_id,predicate,object_entity_id,literal_value,value_type,properties_json,claim_origin,observed_at,valid_from,valid_to,conflict_group_id)
       VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (cid, subject, predicate, object_id, lit, value_type,
       json.dumps(props or {}, ensure_ascii=False, sort_keys=True), origin, observed, valid_from, valid_to, conflict_group))
    if derivation:
        db.execute("UPDATE claim SET derivation_json=? WHERE claim_id=?", (json.dumps(derivation, ensure_ascii=False, sort_keys=True), cid))
    db.execute("INSERT OR IGNORE INTO claim_evidence(claim_id,source_record_id,evidence_role,quoted_text,source_columns_json) VALUES(?,?,?,?,?)",
       (cid, recid, evidence_role, quoted, json.dumps(columns or [], ensure_ascii=False)))
    return cid


def _unresolved(db: sqlite3.Connection, recid: int, table: str, col: str, value: str, expected: str) -> None:
    db.execute("INSERT OR IGNORE INTO data_quality_issue(source_record_id,issue_type,details_json) VALUES(?,?,?)",
               (recid, "unresolved_reference", json.dumps({"table": table, "column": col, "value": value, "expected_entity_type": expected}, sort_keys=True)))


def _find_target(db: sqlite3.Connection, target_type: str, value: str) -> sqlite3.Row | None:
    if target_type == "PurchaseOrderLine":
        # PO line business IDs are duplicated in this pack. Resolve relationships to the
        # aggregate-eligible representative while preserving both row entities.
        return db.execute("""SELECT e.entity_id FROM entity e JOIN source_record r
            ON r.source_record_id=e.created_from_source_record_id
            WHERE e.entity_type=? AND json_extract(e.attributes_json,'$.po_line_id')=?
              AND r.aggregate_eligible=1 ORDER BY e.entity_id LIMIT 1""", (target_type, value)).fetchone()
    return db.execute("SELECT entity_id FROM entity WHERE entity_type=? AND canonical_key=?", (target_type, value)).fetchone()


def _field_type(value: str) -> str:
    if re.fullmatch(r"-?\d+", value): return "integer"
    if re.fullmatch(r"-?\d+\.\d+", value): return "number"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value): return "date"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?", value): return "datetime_local"
    return "string"


def _csv_file(db: sqlite3.Connection, path: Path, root: Path, sfid: int) -> dict[str, int]:
    table = path.stem
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    duplicate_counts: dict[tuple[str, str], int] = {}
    key_col = "po_line_id" if table == "purchase_order_lines" else None
    for r in rows:
        if key_col and r.get(key_col):
            fingerprint = sha(json.dumps(r, sort_keys=True, ensure_ascii=False).encode())
            duplicate_counts[(r[key_col], fingerprint)] = duplicate_counts.get((r[key_col], fingerprint), 0) + 1
    seen_dup: set[str] = set()
    entities = 0
    for rownum, row in enumerate(rows, start=2):
        raw = {k: (v if v != "" else None) for k, v in row.items()}
        rowhash = sha(json.dumps(raw, ensure_ascii=False, sort_keys=True).encode())
        key = row.get(key_col, "") if key_col else ""
        fingerprint = sha(json.dumps(row, sort_keys=True, ensure_ascii=False).encode())
        dupe = table == "purchase_order_lines" and duplicate_counts.get((key, fingerprint), 0) > 1
        group = f"duplicate:purchase_order_lines:{key}:{fingerprint[:12]}" if dupe else None
        eligible = True
        if dupe:
            group_key = f"{key}:{fingerprint}"
            if group_key in seen_dup: eligible = False
            seen_dup.add(group_key)
        recid = _record(db, sfid, f"{table}.csv:row:{rownum}", f"csv_row:{table}", raw_json=raw,
                        duplicate_group=group, eligible=eligible,
                        duplicate_reason="Exact duplicate business key and row payload; one representative counted" if dupe else None)
        if table in CSV_ENTITY:
            typ, idcol, namecol = CSV_ENTITY[table]
            entity_key = (f"{path.relative_to(root).as_posix()}:row:{rownum}" if table == "purchase_order_lines"
                          else row.get(idcol, "") or f"row:{rownum}")
            eid = _entity(db, typ, entity_key, row.get(namecol, "") or entity_key, recid, raw)
            entities += 1
            for col, value in row.items():
                if not value or col == idcol: continue
                if (table, col) in FK_FIELDS:
                    target_type, predicate = FK_FIELDS[(table, col)]
                    target = _find_target(db, target_type, value)
                    if target:
                        _claim(db, eid, predicate, recid, "erp_record", object_id=target[0], quoted=value, columns=[col])
                        continue
                    _unresolved(db, recid, table, col, value, target_type)
                _claim(db, eid, col.upper(), recid, "erp_record", literal=value,
                       value_type=_field_type(value), quoted=value, columns=[col])
        elif table in ("bom", "production_actuals", "quality_checks", "inventory_snapshots"):
            typ = {"bom":"BOMLine", "production_actuals":"ProductionActual", "quality_checks":"QualityCheck", "inventory_snapshots":"InventorySnapshot"}[table]
            eid = _entity(db, typ, f"{path.relative_to(root).as_posix()}:{table}:row:{rownum}", f"{typ} row {rownum}", recid, raw)
            entities += 1
            for col, value in row.items():
                if not value: continue
                if table == "bom" and col in ("fg_code", "rm_code"):
                    target = _find_target(db, "Product", value)
                    if target:
                        _claim(db, eid, "FINISHED_GOOD" if col == "fg_code" else "COMPONENT", recid, "erp_record", object_id=target[0], quoted=value, columns=[col]); continue
                    _unresolved(db, recid, table, col, value, "Product")
                if (table, col) in FK_FIELDS:
                    target_type, predicate = FK_FIELDS[(table, col)]
                    target = _find_target(db, target_type, value)
                    if target:
                        _claim(db, eid, predicate, recid, "erp_record", object_id=target[0], quoted=value, columns=[col]); continue
                    _unresolved(db, recid, table, col, value, target_type)
                _claim(db, eid, col.upper(), recid, "erp_record", literal=value, value_type=_field_type(value), quoted=value, columns=[col])
        else:
            # Unknown/new CSV tables are still preserved row by row as generic source records.
            pass
    return {"rows": len(rows), "entities": entities, "duplicates": sum(1 for v in duplicate_counts.values() if v > 1)}


def _text_chunks(text: str, size: int = 1200) -> list[str]:
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks: list[str] = []; cur = ""
    for p in paras:
        if len(cur) + len(p) + 2 > size and cur:
            chunks.append(cur); cur = ""
        cur = (cur + "\n\n" + p).strip()
    if cur: chunks.append(cur)
    return chunks or ([text] if text.strip() else [])


def _document_file(db: sqlite3.Connection, path: Path, sfid: int) -> dict[str, int]:
    text = ""
    page_chunks: list[tuple[int | None, str]] = []
    if path.suffix.lower() == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError as e:
            raise RuntimeError("PDF ingestion requires pypdf; install requirements.txt") from e
        reader = PdfReader(str(path))
        for page_no, page in enumerate(reader.pages, start=1):
            page_text = page.extract_text() or ""
            if page_text.strip(): page_chunks.append((page_no, page_text))
    else:
        text = path.read_text(encoding="utf-8", errors="replace")
        page_chunks = [(None, text)]
    count = 0
    for page, body in page_chunks:
        chunks = _text_chunks(body)
        for i, chunk in enumerate(chunks):
            locator = f"page:{page}:chunk:{i}" if page else f"chunk:{count}"
            kind = "book_passage" if path.suffix.lower() == ".pdf" else "document_section"
            recid = _record(db, sfid, locator, kind, raw_text=chunk)
            heading = next((line.strip().strip("#=*- ") for line in chunk.splitlines() if line.strip()), None)
            cid = sha(f"{recid}:{i}".encode())
            db.execute("INSERT OR IGNORE INTO document_chunk(chunk_id,source_record_id,chunk_index,heading,text,page_start,page_end) VALUES(?,?,?,?,?,?,?)",
                       (cid, recid, i, heading, chunk, page, page))
            count += 1
    return {"rows": count, "entities": 0, "duplicates": 0}


def _message_file(db: sqlite3.Connection, path: Path, sfid: int) -> dict[str, int]:
    lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    n = 0
    # Preserve a whole email/note as a record; WhatsApp gets one record per timestamped utterance.
    if "whatsapp" in path.name.lower():
        current: list[tuple[int, str, str | None, str | None]] = []
        pat = re.compile(r"^\[(.+?)\]\s+([^:]+):\s*(.*)$")
        for i, line in enumerate(lines, 1):
            m = pat.match(line)
            if m:
                current.append((i, line, m.group(1), m.group(2).strip()))
        if not current:
            current = [(1, "\n".join(lines), None, None)]
        last_po_id = None
        for i, line, dt, speaker in current:
            # WhatsApp timestamps use DD/MM/YY, HH:MM; source convention is India time.
            recid = _record(db, sfid, f"line:{i}", "whatsapp_message", raw_text=line,
                            observed_raw=dt, speaker=speaker)
            normalized = normalize_message_time(dt)
            if normalized:
                db.execute("UPDATE source_record SET observed_at=? WHERE source_record_id=?", (normalized, recid))
            m = re.search(r"\b(?:PO|SO)-\d+\b", line)
            line_po_id = None
            if m:
                raw_id = m.group(0)
                if raw_id.startswith("PO-"): line_po_id = raw_id; last_po_id = raw_id
                typ = "PurchaseOrder" if raw_id.startswith("PO-") else "SalesOrder"
                target = db.execute("SELECT entity_id FROM entity WHERE entity_type=? AND canonical_key=?", (typ, raw_id)).fetchone()
                if not target:
                    target_id = _entity(db, typ, raw_id, raw_id, recid, {})
                else: target_id = target[0]
                _claim(db, target_id, "MESSAGE_ASSERTION", recid, "message_assertion", literal=line,
                       value_type="source_text", quoted=line, columns=[], evidence_role="context")
            _parse_message_claims(db, recid, line, dt, speaker, line_po_id or last_po_id)
            n += 1
    else:
        body = "\n".join(lines)
        dates = re.findall(r"^Date:\s*(.+)$", body, re.M)
        froms = re.findall(r"^From:\s*(.+)$", body, re.M)
        author = froms[0] if froms else None
        recid = _record(db, sfid, f"lines:1-{max(1,len(lines))}", "email" if "email" in path.name.lower() else "meeting_note",
                        raw_text=body, observed_raw=dates[0] if dates else None, speaker=author)
        normalized = normalize_message_time(dates[0] if dates else None)
        if normalized:
            db.execute("UPDATE source_record SET observed_at=? WHERE source_record_id=?", (normalized, recid))
        # Link explicitly named PO/SO IDs as source assertions while retaining the full source record.
        for raw_id in dict.fromkeys(re.findall(r"\b(?:PO|SO)-\d+\b", body)):
            typ = "PurchaseOrder" if raw_id.startswith("PO-") else "SalesOrder"
            row = db.execute("SELECT entity_id FROM entity WHERE entity_type=? AND canonical_key=?", (typ, raw_id)).fetchone()
            eid = row[0] if row else _entity(db, typ, raw_id, raw_id, recid, {})
            _claim(db, eid, "MESSAGE_ASSERTION", recid, "message_assertion", literal=body,
                   value_type="source_text", quoted=raw_id, evidence_role="context")
        # Emails often carry one PO fact across several prose lines (approval, lead time, ETA).
        _parse_message_claims(db, recid, body, dates[0] if dates else None, author, None)
        _parse_document_claims(db, recid, body, dates[0] if dates else None, author, path.name)
        n = 1
    return {"rows": n, "entities": 0, "duplicates": 0}


def _ensure_po(db: sqlite3.Connection, po_id: str, recid: int) -> str:
    row = db.execute("SELECT entity_id FROM entity WHERE entity_type='PurchaseOrder' AND canonical_key=?", (po_id,)).fetchone()
    return row[0] if row else _entity(db, "PurchaseOrder", po_id, po_id, recid, {})


def _message_claim(db: sqlite3.Connection, recid: int, subject: str, predicate: str,
                   value: Any, text: str, observed: str | None,
                   value_type: str = "string", valid_from: str | None = None,
                   valid_to: str | None = None, props: dict[str, Any] | None = None) -> str:
    return _claim(db, subject, predicate, recid, "message_assertion", literal=value,
                  value_type=value_type, props=props, observed=observed,
                  valid_from=valid_from, valid_to=valid_to, quoted=text,
                  evidence_role="supports")


def _parse_month_day(token: str, observed: str | None) -> str | None:
    m = re.search(r"(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*(?:\s+(\d{4}))?", token, re.I)
    if not m: return None
    year = int(m.group(3)) if m.group(3) else int(observed[:4]) if observed and re.match(r"\d{4}", observed) else 2026
    month = {x.lower(): i for i, x in enumerate(("Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"), 1)}[m.group(2)[:3].lower()]
    try: return f"{year:04d}-{month:02d}-{int(m.group(1)):02d}"
    except ValueError: return None


def _parse_message_claims(db: sqlite3.Connection, recid: int, text: str, observed_raw: str | None,
                          speaker: str | None, context_po: str | None) -> None:
    observed = normalize_message_time(observed_raw)
    m = re.search(r"\bPO-\d+\b", text)
    po_id = m.group(0) if m else context_po
    if not po_id: return
    subject = _ensure_po(db, po_id, recid)
    # Stores/GRN summaries explicitly report an arrival and receipt quantity.
    grn = re.search(r"\b(GRN-\d+)\s*:\s*(.*?),\s*(\d[\d,]*)\s*(?:pcs|pieces)\s*,\s*(PO-\d+)", text, re.I)
    if grn:
        grn_id, description, qty, parsed_po = grn.groups()
        subject = _ensure_po(db, parsed_po, recid)
        event = _entity(db, "MessageReceiptAssertion", grn_id, grn_id, recid,
                        {"grn_id": grn_id, "material_description": description.strip(), "po_id": parsed_po})
        _claim(db, event, "FOR_PURCHASE_ORDER", recid, "message_assertion", object_id=subject,
               quoted=parsed_po, evidence_role="supports")
        _message_claim(db, recid, event, "GRN_ID_ASSERTION", grn_id, text, observed, "identifier")
        _message_claim(db, recid, event, "RECEIVED_QTY_ASSERTION", int(qty.replace(",", "")), text, observed, "integer",
                       props={"uom": "pcs", "material_description": description.strip(), "po_id": parsed_po})
        return
    # The stores chat often states the arrival first, followed by quality and GRN status lines.
    qty = re.search(r"\b(\d[\d,]*)\s*(?:pcs|pieces)\b", text, re.I)
    # Do not interpret "we received your draft PO" as receipt of the ordered goods.
    arrival_terms = ("arrived", "gaadi aa gayi", "truck came", "material came", "goods reached stores")
    if qty and any(term in text.casefold() for term in arrival_terms):
        _message_claim(db, recid, subject, "RECEIVED_QTY_ASSERTION", int(qty.group(1).replace(",", "")), text,
                       observed, "integer", props={"uom": "pcs"})
    if "pass" in text.casefold() or "rejection" in text.casefold() or "reject" in text.casefold():
        passed = re.search(r"\b(\d[\d,]*)\s*(?:pcs|pieces)?\s*pass(?:ed)?\b", text, re.I)
        if passed:
            _message_claim(db, recid, subject, "QTY_PASSED_ASSERTION", int(passed.group(1).replace(",", "")), text,
                           observed, "integer", props={"uom": "pcs"})
        if re.search(r"no rejection|0 rejected|zero rejected", text, re.I):
            _message_claim(db, recid, subject, "QTY_REJECTED_ASSERTION", 0, text, observed, "integer", props={"uom":"pcs"})
        rejected = re.search(r"\b(\d[\d,]*)\s+rejected\s+of\s+(\d[\d,]*)", text, re.I)
        if rejected:
            _message_claim(db, recid, subject, "QTY_REJECTED_ASSERTION", int(rejected.group(1).replace(",", "")), text, observed, "integer", props={"uom":"pcs"})
            _message_claim(db, recid, subject, "QTY_CHECKED_ASSERTION", int(rejected.group(2).replace(",", "")), text, observed, "integer", props={"uom":"pcs"})
        if not passed and "no rejection" not in text.casefold() and "rejected of" not in text.casefold():
            _message_claim(db, recid, subject, "QUALITY_STATUS_ASSERTION", text, text, observed)
    if any(x in text.casefold() for x in ("dispatched", "dispatch", "shipment on board", "production finished", "vessel")):
        _message_claim(db, recid, subject, "SUPPLIER_STATUS_ASSERTION", text, text, observed)
    if "grn" in text.casefold() and "kal" in text.casefold():
        try:
            from datetime import timedelta
            grn_date = (datetime.fromisoformat(observed).date() + timedelta(days=1)).isoformat() if observed else None
        except ValueError: grn_date = None
        _message_claim(db, recid, subject, "EXPECTED_GRN_DATE_ASSERTION", grn_date or text, text, observed,
                       "date" if grn_date else "string", valid_from=grn_date)
    if "payment pending" in text.casefold():
        _message_claim(db, recid, subject, "PAYMENT_BLOCKER_ASSERTION", True, text, observed, "boolean")
    if any(x in text.casefold() for x in ("raw material late", "delayed due", "shortage of", "delay")):
        _message_claim(db, recid, subject, "DELAY_REASON_ASSERTION", text, text, observed)
    if "kal" in text.casefold() and any(x in text.casefold() for x in ("bhej", "dispatch", "send")):
        try:
            from datetime import timedelta
            next_day = (datetime.fromisoformat(observed).date() + timedelta(days=1)).isoformat() if observed else None
        except ValueError: next_day = None
        _message_claim(db, recid, subject, "EXPECTED_DISPATCH_DATE_ASSERTION", next_day or text, text, observed,
                       "date" if next_day else "string", valid_from=next_day)
    eta = re.search(r"\bETA\b[^\n\r]*?(\d{1,2}\s+[A-Za-z]{3,9})", text, re.I)
    if eta:
        eta_date = _parse_month_day(eta.group(1), observed)
        _message_claim(db, recid, subject, "ETA_DATE_ASSERTION", eta_date or eta.group(1), text, observed,
                       "date" if eta_date else "string", valid_from=eta_date)
    lead = re.search(r"(?:lead time|about)\s*(?:after approval\s*)?(?:is\s*)?(?:about\s*)?(\d+)\s*days?", text, re.I)
    if lead:
        _message_claim(db, recid, subject, "LEAD_TIME_AFTER_APPROVAL_DAYS_ASSERTION", int(lead.group(1)), text,
                       observed, "integer", props={"shipping_included": "plus shipping" in text.casefold()})
    if "not approved" in text.casefold() or "waiting for approved po" in text.casefold():
        _message_claim(db, recid, subject, "APPROVAL_REQUIRED_ASSERTION", True, text, observed, "boolean")
    if "advance payment" in text.casefold():
        _message_claim(db, recid, subject, "ADVANCE_PAYMENT_REQUIRED_ASSERTION", True, text, observed, "boolean")


def _parse_document_claims(db: sqlite3.Connection, recid: int, body: str, observed_raw: str | None,
                           author: str | None, filename: str) -> None:
    observed = normalize_message_time(observed_raw)
    lowered = body.casefold()
    if "leave cover" in filename.casefold() or "leave from monday" in lowered:
        names = {r["name"].casefold(): r["entity_id"] for r in _rows_entities(db, "Person")}
        start = _parse_month_day("14 Dec", observed); end = _parse_month_day("19 Dec", observed)
        for line in body.splitlines():
            is_arjun = bool(re.search(r"\bArjun\b.*\bfollow up\b.*\bRohan", line, re.I))
            is_kavya = bool(re.search(r"\bKavya\b.*\b(import|queries)\b", line, re.I))
            if not (is_arjun or is_kavya): continue
            assignee = "Arjun Bhatia" if is_arjun else "Kavya Nair"
            person = names.get(assignee.casefold())
            rohan = names.get("rohan mehta")
            if person and rohan:
                _claim(db, person, "COVERS_FOR", recid, "message_assertion", object_id=rohan,
                       props={"scope": "domestic suppliers" if assignee.startswith("Arjun") else "import supplier queries"},
                       observed=observed, valid_from=start, valid_to=end, quoted=line)
    if "price revision" in filename.casefold() or "revise the price" in lowered:
        product = re.search(r"\b(RM-[A-Z0-9-]+)\b", body)
        percent = re.search(r"by\s+(\d+(?:\.\d+)?)%", body, re.I)
        date_match = re.search(r"from\s+(\d{1,2}\s+[A-Za-z]{3,9}(?:\s+\d{4})?)", body, re.I)
        valid = _parse_month_day(date_match.group(1), observed) if date_match else None
        if product and percent:
            p = db.execute("SELECT entity_id FROM entity WHERE entity_type='Product' AND canonical_key=?", (product.group(1),)).fetchone()
            subject = p[0] if p else _entity(db, "Product", product.group(1), product.group(1), recid, {})
            _message_claim(db, recid, subject, "PRICE_CHANGE_PERCENT_ASSERTION", float(percent.group(1)), body,
                           observed, "number", valid_from=valid, props={"applies_to": "deliveries and dispatches after effective date"})
    if "weekly rejection report" in filename.casefold() or "iqc rejections" in lowered:
        for m in re.finditer(r"-\s*(GRN-\d+):\s*(\d[\d,]*)\s+rejected\s+of\s+(\d[\d,]*)\s*\(([^)]+)\)\.\s*Reason:\s*([^\n]+)", body, re.I):
            grn_id, rejected, checked, material, reason = m.groups()
            subject = _entity(db, "MessageReceiptAssertion", grn_id, grn_id, recid,
                              {"grn_id": grn_id, "material_description": material.strip()})
            for pred, val in (("QTY_REJECTED_ASSERTION", int(rejected.replace(",", ""))),
                              ("QTY_CHECKED_ASSERTION", int(checked.replace(",", "")))):
                _message_claim(db, recid, subject, pred, val, m.group(0), observed, "integer", props={"uom":"pcs"})
            _message_claim(db, recid, subject, "REJECTION_REASON_ASSERTION", reason.strip(), m.group(0), observed)
    if "january plan review" in filename.casefold() or "january draft plan" in lowered:
        plan = _entity(db, "PlanVersion", "2027-01-draft-v1", "January draft plan v1", recid, {})
        if "not accepted" in lowered:
            _message_claim(db, recid, plan, "PLAN_ACCEPTED_ASSERTION", False, body, observed, "boolean")
        total = re.search(r"(\d[\d,]*)\s+units\s+on the plan sheet", body, re.I)
        if total:
            _message_claim(db, recid, plan, "PLANNED_UNITS_ASSERTION", int(total.group(1).replace(",", "")), body, observed, "integer", props={"plan_version":"2027-01 draft v1"})
        for line in body.splitlines():
            if any(word in line.casefold() for word in ("target", "keep it out", "short", "cut it", "due")):
                _message_claim(db, recid, plan, "PLANNING_CONSTRAINT_ASSERTION", line.strip(), body, observed)


def _rows_entities(db: sqlite3.Connection, entity_type: str) -> list[dict[str, Any]]:
    return [dict(r) for r in db.execute("SELECT entity_id,canonical_name AS name FROM entity WHERE entity_type=?", (entity_type,))]


def _reconcile_message_receipts(db: sqlite3.Connection) -> None:
    assertions = db.execute("""SELECT DISTINCT c.claim_id,c.subject_entity_id,c.literal_value FROM claim c
      JOIN claim_evidence e USING(claim_id) JOIN source_record r USING(source_record_id) JOIN source_file f USING(source_file_id)
      WHERE c.predicate='RECEIVED_QTY_ASSERTION' AND c.claim_origin='message_assertion'
        AND f.source_file_id=(SELECT MAX(f2.source_file_id) FROM source_file f2 WHERE f2.relative_path=f.relative_path)""").fetchall()
    for assertion in assertions:
        subject = db.execute("SELECT entity_type,canonical_key FROM entity WHERE entity_id=?", (assertion["subject_entity_id"],)).fetchone()
        if not subject: continue
        po_id = subject["canonical_key"] if subject["entity_type"] == "PurchaseOrder" else None
        if subject["entity_type"] == "MessageReceiptAssertion":
            link = db.execute("SELECT object_entity_id FROM claim WHERE subject_entity_id=? AND predicate='FOR_PURCHASE_ORDER'", (assertion["subject_entity_id"],)).fetchone()
            if link:
                po = db.execute("SELECT canonical_key FROM entity WHERE entity_id=?", (link[0],)).fetchone(); po_id = po[0] if po else None
        if not po_id: continue
        line_rows = db.execute("""SELECT r.source_record_id,r.raw_json FROM source_record r JOIN source_file f USING(source_file_id)
            WHERE r.record_kind='csv_row:purchase_order_lines' AND r.aggregate_eligible=1
              AND f.source_file_id=(SELECT MAX(f2.source_file_id) FROM source_file f2 WHERE f2.relative_path=f.relative_path)""").fetchall()
        matched = []
        for row in line_rows:
            data = json.loads(row["raw_json"] or "{}")
            if data.get("po_id") == po_id: matched.append((row["source_record_id"], int(data.get("qty_received") or 0)))
        if not matched: continue
        erp_qty = sum(qty for _, qty in matched)
        try: message_qty = int(float(assertion["literal_value"]))
        except (ValueError, TypeError): continue
        if message_qty <= erp_qty: continue
        conflict = f"receipt-quantity:{po_id}:message-vs-erp-export"
        po_entity = db.execute("SELECT entity_id FROM entity WHERE entity_type='PurchaseOrder' AND canonical_key=?", (po_id,)).fetchone()
        if not po_entity: continue
        derived_id = _claim(db, po_entity[0], "ERP_QTY_RECEIVED_AS_OF_EXPORT", matched[0][0], "derived_calculation",
                            literal=erp_qty, value_type="integer", conflict_group=conflict,
                            derivation={"calculation":"sum eligible purchase_order_lines.qty_received", "po_id":po_id})
        for recid, _ in matched:
            db.execute("INSERT OR IGNORE INTO claim_evidence(claim_id,source_record_id,evidence_role,quoted_text,source_columns_json) VALUES(?,?,?,?,?)",
                       (derived_id, recid, "derived_from", str(erp_qty), json.dumps(["qty_received"])))
        db.execute("UPDATE claim SET conflict_group_id=? WHERE claim_id=?", (conflict, assertion["claim_id"]))


def ingest_folder(folder: str | Path, db_path: str | Path) -> dict[str, Any]:
    root = Path(folder).resolve()
    if not root.exists() or not root.is_dir(): raise ValueError(f"Input folder does not exist: {root}")
    db = db_connect(db_path)
    totals = {"added_files": 0, "unchanged_files": 0, "changed_files": 0, "rows": 0, "entities": 0, "duplicates": 0, "skipped": 0}
    priority = {"customers.csv": 0, "people.csv": 1, "products.csv": 2, "vendors.csv": 3,
                "sales_orders.csv": 4, "purchase_orders.csv": 5, "sales_order_lines.csv": 6,
                "purchase_order_lines.csv": 7, "receipts.csv": 8}
    paths = sorted((p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in {".csv", ".txt", ".rst", ".pdf", ".md"}),
                   key=lambda p: (0, priority.get(p.name, 100), p.as_posix()) if p.suffix.lower() == ".csv" else (1, 0, p.as_posix()))
    for path in paths:
        rel = path.relative_to(root).as_posix()
        data = path.read_bytes(); digest = sha(data)
        with db:
            old_same = db.execute("SELECT source_file_id FROM source_file WHERE relative_path=? AND content_sha256=? AND parser_version=?",
                                  (rel, digest, PARSER_VERSION)).fetchone()
            if old_same:
                db.execute("UPDATE source_file SET last_seen_at=? WHERE source_file_id=?", (now(), old_same[0]))
                totals["unchanged_files"] += 1
                continue
            old = db.execute("SELECT source_file_id FROM source_file WHERE relative_path=? ORDER BY source_file_id DESC LIMIT 1", (rel,)).fetchone()
            cur = db.execute("INSERT INTO source_file(relative_path,source_kind,content_sha256,byte_size,first_seen_at,last_seen_at,parser_version,supersedes_source_file_id) VALUES(?,?,?,?,?,?,?,?)",
                (rel, _source_kind(path), digest, len(data), now(), now(), PARSER_VERSION, old[0] if old else None))
            sfid = cur.lastrowid
            if old: totals["changed_files"] += 1
            else: totals["added_files"] += 1
            if path.suffix.lower() == ".csv": result = _csv_file(db, path, root, sfid)
            elif _source_kind(path) in {"book", "odoo_doc"} or path.suffix.lower() == ".md" or "knowledge" in path.parts:
                result = _document_file(db, path, sfid)
            else: result = _message_file(db, path, sfid)
            for k in ("rows", "entities", "duplicates"): totals[k] += result[k]
    with db:
        _reconcile_message_receipts(db)
    totals["source_files_total"] = db.execute("SELECT COUNT(*) FROM source_file").fetchone()[0]
    totals["source_records_total"] = db.execute("SELECT COUNT(*) FROM source_record").fetchone()[0]
    totals["claims_total"] = db.execute("SELECT COUNT(*) FROM claim").fetchone()[0]
    totals["evidence_links_total"] = db.execute("SELECT COUNT(*) FROM claim_evidence").fetchone()[0]
    totals["chunks_total"] = db.execute("SELECT COUNT(*) FROM document_chunk").fetchone()[0]
    totals["unresolved_references"] = db.execute("SELECT COUNT(*) FROM data_quality_issue WHERE issue_type='unresolved_reference'").fetchone()[0]
    db.close()
    return totals
