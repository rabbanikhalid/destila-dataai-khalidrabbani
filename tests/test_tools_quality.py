import json
import sqlite3
from pathlib import Path
from ask import _dispatch

from factorykg.integrity import check_integrity
from factorykg.graph import build_graph
from factorykg.tools import FactoryTools


DB = Path(__file__).resolve().parents[1] / "factorykg.sqlite3"


def test_order_path_is_scoped_and_has_supplier_identity():
    tools = FactoryTools(DB)
    result = tools.order_material_path("SO-179", "2026-12-26")
    assert len(json.dumps(result)) < 25_000
    paths = {c["material_code"]: c for fg in result["finished_goods"] for c in fg["components"]}
    motor_pos = paths["RM-MTR-BLDC"]["purchase_orders"]
    assert [(p["po_id"], p["so_id"]) for p in motor_pos] == [("PO-4981", "SO-179")]
    assert motor_pos[0]["vendor_name"] == "Pearl River Motor Works"
    assert motor_pos[0]["vendor_country"] == "China"
    assert {p["build_date"] for fg in result["finished_goods"] for p in fg["plans"]} >= {"2026-12-18", "2026-12-26"}


def test_blocker_result_cites_only_relevant_path_and_stays_compact():
    result = FactoryTools(DB).production_blockers("SO-179", "2026-12-18")
    assert len(json.dumps(result)) < 10_000
    assert result["blocked"] is False  # no order-scoped stock snapshot cannot prove a shortage
    assert result["at_risk"] is True
    relevant = {(b["material_code"], po["po_id"]) for b in result["risks"] for po in b.get("open_purchase_orders", [])}
    assert ("RM-MTR-BLDC", "PO-4981") in relevant
    assert all(s.get("file") and s.get("locator") for s in result["sources"])
    assert all(s["file"] != "tables/purchase_order_lines.csv" or s["locator"] != "purchase_order_lines.csv:row:1341"
               or ("PO-4981" in json.dumps(result)) for s in result["sources"])


def test_po_lookup_connects_dispatch_context_and_receipt_absence():
    result = FactoryTools(DB).lookup_po("PO-5054")
    assert result["receipt_status"] == "no_receipt_record"
    assert result["purchase_order"]["lines"][0]["qty_received"] == 0
    dispatch = [m for m in result["message_context"] if "kal tak bhej denge" in m["text"].casefold()]
    assert len(dispatch) == 1
    assert dispatch[0]["direct_po_match"] is False
    assert dispatch[0]["source"]["file"] == "messages/2026-12-12_whatsapp_sunrise-glass-purchase.txt"
    assert all(s.get("file") and s.get("locator") for s in result["sources"])


def test_po_lookup_explicitly_returns_erp_message_receipt_conflict():
    result = FactoryTools(DB).lookup_po("PO-5054")
    conflict = next(x for x in result["receipt_conflicts"]
                    if x["conflict_group_id"] == "receipt-quantity:PO-5054:message-vs-erp-export")
    evidence = conflict["evidence"]
    assert {item["value"] for item in evidence} >= {"600", "0"}
    assert any("600 pcs" in (item["quoted_text"] or "") and "whatsapp_stores-and-quality.txt" in item["source"]["file"]
               for item in evidence)
    context = conflict["message_context"]
    assert any("600 pcs pass" in item["text"] for item in context)
    assert any("GRN kal subah" in item["text"] for item in context)
    assert any(item["value"] == "0" and item["source"]["file"] == "tables/purchase_order_lines.csv"
               for item in evidence)


def test_supplier_stats_compact_ranking_and_targeted_supplier_evidence():
    tools = FactoryTools(DB)
    ranking = tools.supplier_delivery_stats("2026-10-01", "2026-11-30", 10)
    selected = tools.supplier_delivery_stats("2026-10-01", "2026-11-30", 10,
                                             vendor_name="Sunrise Glass Works")
    assert len(json.dumps(ranking)) < 20_000
    assert ranking["most_variable"]["vendor_name"] == "Shree Ram Glass Processors"
    assert ranking["most_variable"]["sources"]
    sunrise = selected["selected_supplier"]
    assert sunrise["deliveries"] == 45 and sunrise["median_days"] == 19
    assert sunrise["sources"]


def test_january_plan_exposure_returns_ranked_leader_with_complete_provenance():
    result = FactoryTools(DB).january_plan_exposure("2027-01", "2026-12-15")
    assert result["leaders"] and result["leader_count"] == 1
    leader = result["leaders"][0]
    assert (leader["material_code"], leader["po_id"], leader["buyer_name"]) == (
        "RM-TCH-0001", "PO-4968", "Arjun Bhatia")
    assert leader["demand_qty"] == 2100 and leader["stock_qty_usable"] == 1680
    assert leader["po_qty_open"] == 420 and leader["planned_sales_value_inr"] == 27622752
    assert all(s.get("file") and s.get("locator") for s in leader["sources"])


def test_person_open_pos_supports_compact_pages_without_changing_full_tool_results():
    tools = FactoryTools(DB)
    full = tools.person_open_pos("Rohan Mehta", "2026-12-15")
    first = tools.person_open_pos("Rohan Mehta", "2026-12-15", limit=30, offset=0)
    second = tools.person_open_pos("Rohan Mehta", "2026-12-15", limit=30, offset=30)
    model_page = _dispatch(tools, "person_open_pos", {"person_id": "Rohan Mehta", "as_of_date": "2026-12-15"})
    assert len(full["purchase_orders"]) == first["total_open_pos"]
    assert first["returned_count"] == 30 and first["has_more"] is True
    assert second["offset"] == 30 and second["purchase_orders"][0]["po_id"] != first["purchase_orders"][0]["po_id"]
    assert model_page["returned_count"] == 30 and model_page["has_more"] is True
    assert len(json.dumps(first)) < len(json.dumps(full))


def test_conflicting_erp_and_message_claims_remain_distinct_and_sourced():
    db = sqlite3.connect(DB)
    rows = db.execute("""SELECT c.claim_origin,c.literal_value,c.conflict_group_id,e.evidence_role,
        f.relative_path,r.locator FROM claim c JOIN claim_evidence e USING(claim_id)
        JOIN source_record r USING(source_record_id) JOIN source_file f USING(source_file_id)
        WHERE c.conflict_group_id='receipt-quantity:PO-5054:message-vs-erp-export'
        AND f.source_file_id=(SELECT MAX(f2.source_file_id) FROM source_file f2 WHERE f2.relative_path=f.relative_path)""").fetchall()
    db.close()
    assert {(r[0], r[1]) for r in rows} >= {("message_assertion", "600"), ("derived_calculation", "0")}
    assert any(r[3] == "supports" and r[4].endswith("whatsapp_stores-and-quality.txt") for r in rows)
    assert any(r[3] == "derived_from" and r[4] == "tables/purchase_order_lines.csv" for r in rows)
    assert check_integrity(DB)["ok"] is True


def test_networkx_projection_preserves_conflict_and_evidence_roles():
    db = sqlite3.connect(DB)
    claim_ids = {r[0] for r in db.execute("SELECT claim_id FROM claim WHERE conflict_group_id=?",
                                          ("receipt-quantity:PO-5054:message-vs-erp-export",))}
    db.close()
    graph = build_graph(DB)
    literal_claims = [claim for _, attrs in graph.nodes(data=True)
                      for claim in attrs.get("literal_claims", []) if claim["claim_id"] in claim_ids]
    assert len(literal_claims) == 2
    assert {x["conflict_group_id"] for x in literal_claims} == {"receipt-quantity:PO-5054:message-vs-erp-export"}
    assert any(any(e["role"] == "derived_from" for e in x["evidence_links"]) for x in literal_claims)
    assert all(x["evidence_ids"] for x in literal_claims)
