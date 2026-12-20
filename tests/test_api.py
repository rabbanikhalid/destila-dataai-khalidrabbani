from pathlib import Path

from api import evidence_record, evaluation_summary, graph_neighborhood, node_evidence


DB = Path(__file__).resolve().parents[1] / "factorykg.sqlite3"


def test_api_graph_neighborhood_uses_only_cited_claims():
    result = graph_neighborhood(DB, [1333, 3559, 116, 15])
    assert result["claim_count"] > 0
    assert result["elements"]["nodes"]
    assert result["elements"]["edges"]
    assert result["source_count"] == 4
    assert any(edge["data"]["evidence"] for edge in result["elements"]["edges"])
    assert len(result["elements"]["nodes"]) < 100


def test_api_graph_expands_selected_conflict_to_both_evidence_sides():
    result = graph_neighborhood(DB, [3559])
    matching = [edge["data"] for edge in result["elements"]["edges"]
                if edge["data"].get("conflict_group_id") == "receipt-quantity:PO-5054:message-vs-erp-export"]
    assert len(matching) == 2
    source_files = {evidence["file"] for edge in matching for evidence in edge["evidence"]}
    assert "tables/purchase_order_lines.csv" in source_files
    assert any("whatsapp_stores-and-quality.txt" in path for path in source_files)


def test_api_node_click_loads_related_source_records():
    records = node_evidence(DB, "PurchaseOrder:PO-5054")
    assert records
    assert any(record["file"] == "tables/purchase_order_lines.csv" for record in records)


def test_evaluation_summary_uses_saved_results_and_labels_recall_separately():
    summary = evaluation_summary()
    assert summary["deterministic"]["total"] == 35
    assert summary["deterministic"]["passed"] == 35
    assert round(summary["retrieval_recall"]["graph"], 3) == 0.849
    assert round(summary["retrieval_recall"]["plain_text"], 3) == 0.312
    assert summary["llm_answer_accuracy"] is None


def test_api_evidence_returns_original_message_and_claim_provenance():
    record = evidence_record(DB, 27033)
    assert record is not None
    assert record["relative_path"] == "messages/2026-12-12_whatsapp_sunrise-glass-purchase.txt"
    assert "Kal tak bhej denge" in record["raw_text"]
    assert record["claims"]


def test_api_evidence_missing_record_returns_none():
    assert evidence_record(DB, -1) is None
