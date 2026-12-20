"""Small local HTTP API for the React knowledge graph explorer.

The API delegates answers to the existing ask.py tool loop and reads evidence
from the canonical SQLite database. It never sends database contents to the
browser except for the selected, query-specific neighborhood and cited records.
"""
from __future__ import annotations

import json
import os
import csv
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sqlite3
from typing import Any
from urllib.parse import urlparse

import ask

ROOT = Path(__file__).resolve().parent
DEFAULT_DB = ROOT / "factorykg.sqlite3"
MAX_BODY_BYTES = 128_000
MAX_GRAPH_SOURCES = 32
MAX_GRAPH_CLAIMS = 32
MAX_NODE_EVIDENCE = 30
EVAL_DIR = ROOT / "submission_template" / "03_evals"
GRAPH_LITERAL_PREDICATES = (
    "QTY_PER_FG", "PLANNED_QTY", "BUILD_DATE", "QTY", "QTY_RECEIVED",
    "ERP_QTY_RECEIVED_AS_OF_EXPORT", "RECEIVED_QTY_ASSERTION", "PROMISED_DATE",
    "APPROVED_AT", "STATUS", "QTY_USABLE", "PLAN_STATUS", "PLAN_VERSION",
)


def _db_path() -> Path:
    return Path(os.getenv("DESTILA_DB", str(DEFAULT_DB))).resolve()


def _connect(db_path: str | Path) -> sqlite3.Connection:
    db = sqlite3.connect(str(db_path))
    db.row_factory = sqlite3.Row
    return db


def evidence_record(db_path: str | Path, source_record_id: int) -> dict[str, Any] | None:
    db = _connect(db_path)
    row = db.execute("""SELECT r.*,f.relative_path,f.source_kind,f.content_sha256
        FROM source_record r JOIN source_file f USING(source_file_id)
        WHERE r.source_record_id=? AND f.source_file_id=(
          SELECT MAX(f2.source_file_id) FROM source_file f2 WHERE f2.relative_path=f.relative_path)""",
        (source_record_id,)).fetchone()
    if not row:
        db.close(); return None
    record = dict(row)
    try: record["raw_json"] = json.loads(record["raw_json"]) if record["raw_json"] else None
    except (TypeError, json.JSONDecodeError): pass
    chunks = [dict(r) for r in db.execute("SELECT heading,text,page_start,page_end,chunk_index FROM document_chunk WHERE source_record_id=? ORDER BY chunk_index",(source_record_id,))]
    claims = [dict(r) for r in db.execute("""SELECT c.claim_id,c.predicate,c.literal_value,c.value_type,c.claim_origin,
        c.conflict_group_id,e.evidence_role,e.quoted_text,e.source_columns_json
        FROM claim_evidence e JOIN claim c USING(claim_id) WHERE e.source_record_id=? ORDER BY c.predicate,c.claim_id""",
        (source_record_id,))]
    db.close()
    for claim in claims:
        try: claim["source_columns"] = json.loads(claim.pop("source_columns_json") or "[]")
        except (TypeError,json.JSONDecodeError): claim["source_columns"] = []
    record["document_chunks"] = chunks
    record["claims"] = claims
    return record


def graph_neighborhood(db_path: str | Path, source_record_ids: list[int]) -> dict[str, Any]:
    clean_ids = list(dict.fromkeys(int(x) for x in source_record_ids if isinstance(x, int) and x > 0))[:MAX_GRAPH_SOURCES]
    if not clean_ids:
        return {"elements":{"nodes":[],"edges":[]},"source_count":0,"claim_count":0,"truncated":False}
    db = _connect(db_path)
    marks = ",".join("?" for _ in clean_ids)
    evidence_filter = f"ce.source_record_id IN ({marks}) AND EXISTS (SELECT 1 FROM source_record sr JOIN source_file sf USING(source_file_id) WHERE sr.source_record_id=ce.source_record_id AND sf.source_file_id=(SELECT MAX(sf2.source_file_id) FROM source_file sf2 WHERE sf2.relative_path=sf.relative_path))"
    literal_marks = ",".join("?" for _ in GRAPH_LITERAL_PREDICATES)
    path_filter = f"(c.object_entity_id IS NOT NULL OR c.predicate IN ({literal_marks}))"
    query_args = [*clean_ids, *GRAPH_LITERAL_PREDICATES]
    total = db.execute(f"SELECT COUNT(DISTINCT c.claim_id) FROM claim c JOIN claim_evidence ce USING(claim_id) WHERE {evidence_filter} AND {path_filter}",query_args).fetchone()[0]
    claims = db.execute(f"""SELECT DISTINCT c.* FROM claim c JOIN claim_evidence ce USING(claim_id)
        WHERE {evidence_filter} AND {path_filter}
        ORDER BY CASE WHEN c.conflict_group_id IS NOT NULL THEN 0
                      WHEN c.object_entity_id IS NOT NULL THEN 1 ELSE 2 END,
                 c.predicate,c.claim_id LIMIT ?""",[*query_args,MAX_GRAPH_CLAIMS]).fetchall()
    # If one cited claim belongs to a preserved conflict group, include its opposing
    # claim and evidence even when that message was not separately cited by the model.
    conflict_groups = list(dict.fromkeys(r["conflict_group_id"] for r in claims if r["conflict_group_id"]))
    if conflict_groups:
        placeholders = ",".join("?" for _ in conflict_groups)
        existing = {r["claim_id"] for r in claims}
        claims += [r for r in db.execute(f"SELECT * FROM claim WHERE conflict_group_id IN ({placeholders}) ORDER BY claim_id",
                                         conflict_groups).fetchall() if r["claim_id"] not in existing]
    claim_ids = [r["claim_id"] for r in claims]
    if not claim_ids:
        db.close(); return {"elements":{"nodes":[],"edges":[]},"source_count":len(clean_ids),"claim_count":0,"truncated":False}
    cm = ",".join("?" for _ in claim_ids)
    evidence_rows = db.execute(f"""SELECT ce.claim_id,ce.source_record_id,ce.evidence_role,ce.quoted_text,
        ce.source_columns_json,sr.locator,f.relative_path FROM claim_evidence ce
        JOIN source_record sr USING(source_record_id) JOIN source_file f USING(source_file_id)
        WHERE ce.claim_id IN ({cm}) AND f.source_file_id=(SELECT MAX(f2.source_file_id) FROM source_file f2 WHERE f2.relative_path=f.relative_path)
        ORDER BY ce.claim_id,ce.source_record_id""",claim_ids).fetchall()
    entity_ids = {r["subject_entity_id"] for r in claims if r["subject_entity_id"]}
    entity_ids.update(r["object_entity_id"] for r in claims if r["object_entity_id"])
    entities = {}
    if entity_ids:
        em = ",".join("?" for _ in entity_ids)
        entities = {r["entity_id"]:dict(r) for r in db.execute(f"SELECT * FROM entity WHERE entity_id IN ({em})",list(entity_ids))}
    db.close()
    by_claim: dict[str,list[dict[str,Any]]] = {}
    for e in evidence_rows:
        by_claim.setdefault(e["claim_id"],[]).append({"source_record_id":e["source_record_id"],"role":e["evidence_role"],
            "file":e["relative_path"],"locator":e["locator"],"quoted_text":e["quoted_text"]})
    nodes = {}
    for entity_id, row in entities.items():
        try: attrs = json.loads(row["attributes_json"] or "{}")
        except json.JSONDecodeError: attrs = {}
        nodes[entity_id] = {"data":{"id":entity_id,"label":row["canonical_name"],"kind":"entity",
            "entity_type":row["entity_type"],"canonical_key":row["canonical_key"],"attributes":attrs}}
    edges = []
    for c in claims:
        cid = c["claim_id"]
        if c["object_entity_id"]:
            source, target = c["subject_entity_id"], c["object_entity_id"]
        else:
            source = c["subject_entity_id"]
            target = f"fact:{cid}"
            nodes[target] = {"data":{"id":target,"label":f"{c['predicate']}: {c['literal_value']}",
                "kind":"fact","predicate":c["predicate"],"value":c["literal_value"],"value_type":c["value_type"]}}
        edges.append({"data":{"id":f"edge:{cid}","source":source,"target":target,"label":c["predicate"],
            "claim_id":cid,"origin":c["claim_origin"],"conflict_group_id":c["conflict_group_id"],
            "confidence":c["confidence"],"evidence":by_claim.get(cid,[])}})
    return {"elements":{"nodes":list(nodes.values()),"edges":edges},"source_count":len(clean_ids),
            "claim_count":len(claims),"total_matching_claims":total,"truncated":total>len(claims)}


def node_evidence(db_path: str | Path, node_id: str) -> list[dict[str, Any]]:
    """Lazily load evidence attached to a clicked graph entity or fact node."""
    db = _connect(db_path)
    if node_id.startswith("fact:"):
        rows = db.execute("""SELECT DISTINCT r.source_record_id,r.locator,f.relative_path,r.record_kind,
            r.observed_at,r.speaker_or_author FROM claim_evidence ce JOIN source_record r USING(source_record_id)
            JOIN source_file f USING(source_file_id) WHERE ce.claim_id=? ORDER BY r.source_record_id LIMIT ?""",
            (node_id[5:], MAX_NODE_EVIDENCE)).fetchall()
    else:
        rows = db.execute("""SELECT DISTINCT r.source_record_id,r.locator,f.relative_path,r.record_kind,
            r.observed_at,r.speaker_or_author FROM claim c JOIN claim_evidence ce USING(claim_id)
            JOIN source_record r USING(source_record_id) JOIN source_file f USING(source_file_id)
            WHERE (c.subject_entity_id=? OR c.object_entity_id=?)
              AND f.source_file_id=(SELECT MAX(f2.source_file_id) FROM source_file f2 WHERE f2.relative_path=f.relative_path)
            ORDER BY r.source_record_id LIMIT ?""", (node_id,node_id,MAX_NODE_EVIDENCE)).fetchall()
    db.close()
    return [{"source_record_id":r["source_record_id"],"locator":r["locator"],"file":r["relative_path"],
             "record_kind":r["record_kind"],"observed_at":r["observed_at"],"speaker_or_author":r["speaker_or_author"]}
            for r in rows]


def evaluation_summary() -> dict[str, Any]:
    """Read the committed deterministic evaluation artifacts without model calls."""
    # Eval rows preserve full tool results, so some CSV cells are larger than csv's
    # default 128 KiB. The API returns only compact per-case summaries below.
    csv.field_size_limit(10 * 1024 * 1024)
    eval_path, baseline_path = EVAL_DIR / "eval_results.csv", EVAL_DIR / "baseline_results.csv"
    if not eval_path.is_file() or not baseline_path.is_file():
        return {"available": False, "message": "Run python evals/run_eval.py to create evaluation results."}
    with eval_path.open(encoding="utf-8-sig", newline="") as handle:
        eval_rows = list(csv.DictReader(handle))
    with baseline_path.open(encoding="utf-8-sig", newline="") as handle:
        baseline_rows = {row["question_id"]: row for row in csv.DictReader(handle)}
    source_rows = [row for row in eval_rows if row.get("sources") and row.get("gold_source_recall") not in (None, "")]
    graph_recall = sum(float(row["gold_source_recall"]) for row in source_rows) / len(source_rows) if source_rows else 0
    base_values = [float(baseline_rows[row["question_id"]]["gold_source_recall"])
                   for row in source_rows if row["question_id"] in baseline_rows]
    base_recall = sum(base_values) / len(base_values) if base_values else 0
    categories: dict[str, dict[str, int]] = {}
    for row in eval_rows:
        group = categories.setdefault(row.get("question_type", "other"), {"total": 0, "passed": 0})
        group["total"] += 1
        group["passed"] += row.get("verdict") == "correct"
    cases = [{"id": row.get("question_id"), "type": row.get("question_type"),
              "question": row.get("question"), "verdict": row.get("verdict"),
              "gold_source_recall": float(row.get("gold_source_recall") or 0),
              "baseline_source_recall": float(baseline_rows.get(row.get("question_id", ""), {}).get("gold_source_recall") or 0)}
             for row in eval_rows]
    test_report = EVAL_DIR / "python_test_results.xml"
    python_tests = None
    if test_report.is_file():
        root = ET.parse(test_report).getroot()
        suites = [root] if "tests" in root.attrib else root.findall(".//testsuite")
        python_tests = {key: sum(int(suite.attrib.get(key, "0")) for suite in suites)
                        for key in ("tests", "failures", "errors", "skipped")}
        python_tests["total"] = python_tests.pop("tests")
        python_tests["passed"] = python_tests["total"] - python_tests["failures"] - python_tests["errors"] - python_tests["skipped"]
    return {"available": True, "deterministic": {"total": len(eval_rows),
            "passed": sum(row.get("verdict") == "correct" for row in eval_rows),
            "failed": sum(row.get("verdict") != "correct" for row in eval_rows), "categories": categories, "cases": cases},
            "retrieval_recall": {"metric": "mean gold source-file recall among cases with gold evidence; lexical baseline uses top 5 records",
                "source_cases": len(source_rows), "graph": graph_recall, "plain_text": base_recall},
            "python_tests": python_tests, "frontend_build_present": (ROOT / "frontend" / "dist" / "index.html").is_file(),
            "llm_answer_accuracy": None}


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload,ensure_ascii=False,separators=(",",":"),default=str).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = "DestilaGraph/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Keep local logs to route/status only; request bodies and credentials stay private.
        super().log_message(fmt,*args)

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        body = _json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.end_headers(); self.wfile.write(body)

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length","0"))
        if length < 1 or length > MAX_BODY_BYTES: raise ValueError("Request body is empty or too large.")
        data = json.loads(self.rfile.read(length))
        if not isinstance(data,dict): raise ValueError("Request body must be a JSON object.")
        return data

    def do_GET(self) -> None:
        url = urlparse(self.path)
        if url.path == "/api/health":
            path = _db_path()
            if not path.is_file():
                self._send(503,{"ok":False,"message":"Factory database not found. Run python ingest.py data first."}); return
            try:
                db = _connect(path)
                counts = {"entities":db.execute("SELECT COUNT(*) FROM entity").fetchone()[0],
                          "claims":db.execute("SELECT COUNT(*) FROM claim").fetchone()[0]}
                db.close(); self._send(200,{"ok":True,"assessment_date":"2026-12-15","counts":counts})
            except sqlite3.Error:
                self._send(503,{"ok":False,"message":"Factory database is unavailable or invalid."})
            return
        if url.path == "/api/evaluation":
            self._send(200,evaluation_summary()); return
        prefix = "/api/evidence/"
        if url.path.startswith(prefix):
            try: record_id=int(url.path[len(prefix):])
            except ValueError: self._send(400,{"error":"Evidence ID must be an integer."}); return
            record=evidence_record(_db_path(),record_id)
            self._send(200,{"record":record} if record else {"error":"Evidence record not found."}) if record else self._send(404,{"error":"Evidence record not found."})
            return
        node_prefix = "/api/graph/node/"
        if url.path.startswith(node_prefix):
            node_id = url.path[len(node_prefix):]
            if not node_id or len(node_id) > 256:
                self._send(400,{"error":"Node ID is invalid."}); return
            self._send(200,{"evidence":node_evidence(_db_path(),node_id)}); return
        self._send(404,{"error":"Route not found."})

    def do_POST(self) -> None:
        try: body=self._body()
        except (ValueError,json.JSONDecodeError) as exc: self._send(400,{"error":str(exc)}); return
        if self.path == "/api/ask":
            question=str(body.get("question","")).strip()
            if not question or len(question)>2000:
                self._send(400,{"error":"Enter a question of 1 to 2,000 characters."}); return
            path=_db_path()
            if not path.is_file():
                self._send(503,{"error":"Factory database not found. Run python ingest.py data first."}); return
            try:
                config=ask.provider_config()
                if config["provider"]=="openrouter" and not config.get("api_key"):
                    raise RuntimeError("OPENROUTER_API_KEY is not set for OpenRouter.")
                if config["provider"]=="ollama" and str(config["host"]).startswith("https://") and not config.get("api_key"):
                    raise RuntimeError("OLLAMA_API_KEY is not set for Ollama Cloud.")
                request_cap=max(1,min(int(os.getenv("DESTILA_UI_MAX_API_REQUESTS","4")),8))
                result=ask.run_question(question,str(config["model"]),str(config["host"]),config["api_key"],path,
                    provider=str(config["provider"]),max_api_requests=request_cap)
                if result["answer"].startswith("I could not complete the answer:"):
                    self._send(502,{"error":result["answer"],"result":result}); return
                self._send(200,{"result":result})
            except Exception as exc:
                self._send(502,{"error":str(exc)})
            return
        if self.path == "/api/graph/neighborhood":
            raw=body.get("source_record_ids",[])
            if not isinstance(raw,list): self._send(400,{"error":"source_record_ids must be a list."}); return
            try: result=graph_neighborhood(_db_path(),raw)
            except (ValueError,sqlite3.Error) as exc: self._send(400,{"error":"Could not build this graph view.","detail":str(exc)}); return
            self._send(200,result); return
        self._send(404,{"error":"Route not found."})


def main() -> None:
    ask._load_dotenv()
    host=os.getenv("DESTILA_API_HOST","127.0.0.1")
    port=int(os.getenv("DESTILA_API_PORT","8000"))
    server=ThreadingHTTPServer((host,port),Handler)
    print(f"Destila API listening on http://{host}:{port}")
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()


if __name__=="__main__": main()
