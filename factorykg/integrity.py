from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any


def check_integrity(db_path: str | Path) -> dict[str, Any]:
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    foreign_key_violations = [dict(r) for r in db.execute("PRAGMA foreign_key_check")]
    claims_without_evidence = db.execute("""SELECT COUNT(*) FROM claim c
       WHERE NOT EXISTS (SELECT 1 FROM claim_evidence e WHERE e.claim_id=c.claim_id)
       AND c.claim_origin <> 'derived_calculation'""").fetchone()[0]
    duplicate_groups = [dict(r) for r in db.execute("""SELECT r.duplicate_group_id, COUNT(*) AS row_count,
       SUM(r.aggregate_eligible) AS eligible_count FROM source_record r JOIN source_file f USING(source_file_id)
       WHERE r.duplicate_group_id IS NOT NULL
         AND f.source_file_id=(SELECT MAX(f2.source_file_id) FROM source_file f2 WHERE f2.relative_path=f.relative_path)
       GROUP BY r.duplicate_group_id""")]
    duplicate_policy_violations = [g for g in duplicate_groups if g["eligible_count"] != 1]
    unresolved_references = db.execute("SELECT COUNT(*) FROM data_quality_issue WHERE issue_type='unresolved_reference'").fetchone()[0]
    result = {"foreign_key_violations": foreign_key_violations,
              "claims_without_evidence": claims_without_evidence,
              "unresolved_references": unresolved_references,
              "duplicate_groups": duplicate_groups,
              "duplicate_policy_violations": duplicate_policy_violations,
              "ok": not foreign_key_violations and claims_without_evidence == 0 and not duplicate_policy_violations and unresolved_references == 0}
    db.close()
    return result
