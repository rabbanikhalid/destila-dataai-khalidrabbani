from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import networkx as nx


def build_graph(db_path: str | Path) -> nx.MultiDiGraph:
    """Build a disposable NetworkX projection, preserving claim/evidence IDs."""
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    graph = nx.MultiDiGraph()
    for r in db.execute("SELECT * FROM entity"):
        graph.add_node(r["entity_id"], entity_type=r["entity_type"], key=r["canonical_key"],
                       name=r["canonical_name"], attributes=json.loads(r["attributes_json"]))
    for r in db.execute("""SELECT c.*,
                          group_concat(DISTINCT e.source_record_id) AS evidence_ids,
                          group_concat(DISTINCT CAST(e.source_record_id AS TEXT) || ':' || e.evidence_role) AS evidence_links
                          FROM claim c LEFT JOIN claim_evidence e ON e.claim_id=c.claim_id AND EXISTS (
                            SELECT 1 FROM source_record sr JOIN source_file sf USING(source_file_id)
                            WHERE sr.source_record_id=e.source_record_id AND sf.source_file_id=(
                              SELECT MAX(sf2.source_file_id) FROM source_file sf2 WHERE sf2.relative_path=sf.relative_path))
                          WHERE EXISTS (SELECT 1 FROM claim_evidence ce JOIN source_record sr USING(source_record_id)
                            JOIN source_file sf USING(source_file_id) WHERE ce.claim_id=c.claim_id
                            AND sf.source_file_id=(SELECT MAX(sf2.source_file_id) FROM source_file sf2 WHERE sf2.relative_path=sf.relative_path))
                          GROUP BY c.claim_id"""):
        if r["object_entity_id"]:
            attrs = {"predicate":r["predicate"],"claim_id":r["claim_id"],"origin":r["claim_origin"],
                     "evidence_ids":[int(x) for x in (r["evidence_ids"] or "").split(",") if x]}
            for field in ("observed_at", "valid_from", "valid_to"):
                if r[field] is not None: attrs[field] = r[field]
            if not r["is_current"]: attrs["is_current"] = False
            if r["confidence"] is not None: attrs["confidence"] = r["confidence"]
            if r["conflict_group_id"]: attrs["conflict_group_id"] = r["conflict_group_id"]
            properties = json.loads(r["properties_json"] or "{}")
            if properties: attrs["properties"] = properties
            derivation = json.loads(r["derivation_json"] or "null")
            if derivation is not None: attrs["derivation"] = derivation
            if r["conflict_group_id"] or r["claim_origin"] == "derived_calculation":
                attrs["evidence_links"] = [{"source_record_id":int(x.split(":", 1)[0]), "role":x.split(":", 1)[1]}
                                            for x in (r["evidence_links"] or "").split(",") if ":" in x]
            graph.add_edge(r["subject_entity_id"], r["object_entity_id"], key=r["claim_id"], **attrs)
        else:
            claim_attrs = {
                "claim_id": r["claim_id"], "predicate": r["predicate"], "value": r["literal_value"],
                "value_type": r["value_type"], "origin": r["claim_origin"],
                "evidence_ids": [int(x) for x in (r["evidence_ids"] or "").split(",") if x]}
            for field in ("observed_at", "valid_from", "valid_to"):
                if r[field] is not None: claim_attrs[field] = r[field]
            if not r["is_current"]: claim_attrs["is_current"] = False
            if r["confidence"] is not None: claim_attrs["confidence"] = r["confidence"]
            if r["conflict_group_id"]: claim_attrs["conflict_group_id"] = r["conflict_group_id"]
            properties = json.loads(r["properties_json"] or "{}")
            if properties: claim_attrs["properties"] = properties
            derivation = json.loads(r["derivation_json"] or "null")
            if derivation is not None: claim_attrs["derivation"] = derivation
            if r["conflict_group_id"] or r["claim_origin"] == "derived_calculation":
                claim_attrs["evidence_links"] = [{"source_record_id":int(x.split(":", 1)[0]), "role":x.split(":", 1)[1]}
                                                  for x in (r["evidence_links"] or "").split(",") if ":" in x]
            graph.nodes[r["subject_entity_id"]].setdefault("literal_claims", []).append(claim_attrs)
    db.close()
    return graph


def export_graph(db_path: str | Path, output_path: str | Path) -> dict[str, int]:
    graph = build_graph(db_path)
    payload = nx.node_link_data(graph)
    Path(output_path).write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return {"nodes": graph.number_of_nodes(), "edges": graph.number_of_edges()}
