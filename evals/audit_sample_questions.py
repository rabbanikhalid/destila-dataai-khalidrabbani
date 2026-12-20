"""Audit the assessment's 12 sample questions with deterministic Python tools only."""
from __future__ import annotations

import csv
import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from factorykg.tools import FactoryTools

DB = ROOT / "factorykg.sqlite3"
OUT = ROOT / "submission_template" / "03_evals" / "sample_question_audit.csv"


def refs(value: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(value, dict):
        if value.get("file") and value.get("locator"):
            found.append({k: value[k] for k in ("file", "locator", "source_record_id") if k in value})
        for k, v in value.items():
            if k not in {"file", "locator", "source_record_id"}: found.extend(refs(v))
    elif isinstance(value, list):
        for v in value: found.extend(refs(v))
    unique, seen = [], set()
    for r in found:
        key = (r.get("file"), r.get("locator"), r.get("source_record_id"))
        if key not in seen: seen.add(key); unique.append(r)
    return unique


def main() -> int:
    t = FactoryTools(DB)
    rows = []
    def add(n: int, question: str, status: str, finding: str, *evidence: Any) -> None:
        source_refs = refs(list(evidence))
        rows.append({"question_id":f"SAMPLE-{n:02d}","question":question,"status":status,
                     "finding":finding,"source_count":len(source_refs),
                     "sources":json.dumps(source_refs, ensure_ascii=False)})

    q1 = t.book_guidance("lead time", 5)
    p1 = next((p for p in q1["passages"] if "lead time" in p["text"].casefold()), {})
    add(1,"What is lead time, and why does it matter for planning?",
        "complete" if p1 else "fail", "Book passages define lead time and connect longer replenishment times to planning/inventory.",p1)

    q2 = t.lookup_po("PO-5054")
    add(2,"Who is the buyer on PO-5054, and which supplier is it with?",
        "complete" if q2["purchase_order"].get("buyer_name")=="Rohan Mehta" and q2["purchase_order"].get("vendor_name")=="Sunrise Glass Works" else "fail",
        "Rohan Mehta (P08, Buyer) and Sunrise Glass Works (V01).",q2)

    q3 = t.order_material_path("SO-179","2026-12-26"); eta=t.search_evidence("PO-4981",5)
    fg=next((g for g in q3["finished_goods"] if g["finished_good_code"]=="CH-90-BS"),{})
    motor=next((c for c in fg.get("components",[]) if c["material_code"]=="RM-MTR-BLDC"),{})
    po=next((p for p in motor.get("purchase_orders",[]) if p["po_id"]=="PO-4981"),{})
    builds={p.get("build_date") for p in fg.get("plans",[])}
    add(3,"Which finished goods on SO-179 are waiting on parts from an import supplier?",
        "complete" if po.get("vendor_country")=="China" and po.get("qty_received")==0 and {"2026-12-18","2026-12-26"} <= builds and eta["hits"] else "fail",
        "Chimney 90cm BLDC Silver, 600 pcs; PO-4981, Pearl River Motor Works (China), 0/600 received; builds 18 and 26 Dec; email reports ETA 27 Dec.",q3,eta)

    q4=t.count_unreceived_pos("2026-11")
    add(4,"How many POs approved in November have received nothing so far?",
        "complete" if q4["count"]==56 and len(q4["purchase_order_ids"])==56 else "fail",
        f"{q4['count']} POs; all IDs are returned with PO and eligible line provenance.",q4)

    q5=t.supplier_delivery_stats("2026-10-01","2026-11-30",10,vendor_name="Sunrise Glass Works")
    sunrise=q5.get("selected_supplier") or {}
    add(5,"What was Sunrise Glass Works' median days from PO approval to gate entry, in Oct and Nov?",
        "complete" if sunrise.get("deliveries")==45 and sunrise.get("median_days")==19 else "fail",
        f"{sunrise.get('median_days')} days across {sunrise.get('deliveries')} qualifying deliveries; gate-date window is inclusive.",sunrise)

    q6=t.lookup_po("PO-5054")
    dispatch=next((m for m in q6["message_context"] if "kal tak bhej denge" in m["text"].casefold()),{})
    add(6,"Has the supplier for PO-5054 said anything about dispatch?",
        "complete" if dispatch and q6["receipt_status"]=="no_receipt_record" else "fail",
        "Supplier WhatsApp on 12 Dec says dispatch by tomorrow (13 Dec); PO line remains qty_received=0 and no receipt/GRN row is recorded.",q6)

    q7p=t.order_material_path("SO-179","2026-12-15"); q7m=t.search_evidence("PO-5054",10); q7po=t.lookup_po("PO-5054")
    glass=next((c for g in q7p["finished_goods"] for c in g["components"] if c["material_code"]=="RM-GLS-90S"),{})
    msg_text=" ".join(x["text"] for x in q7m["hits"]).casefold()
    add(7,"Is the toughened glass for SO-179 in stock?",
        "partial" if glass.get("stock_assessment")=="no_snapshot_for_order_material" and "600 pcs pass" in msg_text else "fail",
        "ERP line says 0 received and stores messages say 600 passed quality, but there is no SO-179 stock snapshot. The supplied tools cannot substantiate the sample answer's specific 15 Dec zero-stock snapshot; current evidence supports 'unknown/ERP and message disagree'.",
        q7p,q7m,q7po)

    q8=t.person_open_pos("Rohan Mehta","2026-12-15"); leave=t.search_evidence("Rohan is on leave",5)
    add(8,"Rohan is on leave this week. Who should follow up on his open POs?",
        "complete" if q8["found"] and q8["purchase_orders"] and leave["hits"] else "fail",
        f"Leave email assigns domestic suppliers to Arjun Bhatia and imports to Kavya Nair; tool returns {len(q8['purchase_orders'])} open POs with line evidence.",q8,leave)

    q9=t.supplier_delivery_stats("2026-10-01","2026-11-30",10); top=q9.get("most_variable") or {}
    stock_book=t.book_guidance("safety stock variability",5)
    sourcing_book=t.book_guidance("single sourcing multiple suppliers",5)
    follow=t.search_evidence("follow up on your orders",5)
    book_text=" ".join(p["text"] for p in stock_book["passages"]+sourcing_book["passages"]).casefold()
    book_support="safety stock" in book_text and "single sourcing" in book_text
    add(9,"Among suppliers with 10+ deliveries, which is most variable and what do books suggest?",
        "partial" if top and book_support else "fail",
        f"Top supplier: {top.get('vendor_name')} (n={top.get('deliveries')}, median={top.get('median_days')}, P90={top.get('p90_days')}, spread={top.get('p90_minus_median_days')}). Book passages support safety stock and discuss single sourcing/multiple supply options; an explicit close-follow-up recommendation is not found in supplied book passages (Odoo docs mention following up on orders).",
        top,stock_book,sourcing_book,follow)

    q10=t.production_blockers("SO-169","2026-12-24"); po10=t.lookup_po("PO-5173"); mail10=t.search_evidence("PO-5173",5)
    target=next((b for b in q10["blockers"]+q10.get("risks",[]) if b["finished_good"]=="Induction Cooker 2100W Black" and b["material_code"]=="RM-GLT-IC"),{})
    add(10,"Why can't we build Induction Cooker 2100W for SO-169 on 24 Dec?",
        "complete" if any(p["po_id"]=="PO-5173" for p in target.get("open_purchase_orders",[])) and mail10["hits"] else "fail",
        "Induction glass top is on draft PO-5173 (420 pcs) with no order-scoped stock; Eastline email says it is unapproved and production starts after approval, about 25 days plus shipping.",q10,po10,mail10)

    q11=t.search_evidence("Pearl River Motor Works production capacity",5); near=t.lookup_po("PO-4981")
    add(11,"What is Pearl River's production capacity for BLDC motors?",
        "complete" if not q11["hits"] and near["purchase_order"]["vendor_name"]=="Pearl River Motor Works" else "fail",
        "No capacity evidence is found. Closest sourced facts: Pearl River's PO-4981 orders 600 BLDC motors; supplier is in China; do not infer production capacity.",q11,near)

    q12=t.january_plan_exposure("2027-01","2026-12-15")
    leaders=q12.get("leaders",[])
    leader=leaders[0] if leaders else {}
    add(12,"In the draft January plan, which part, PO and owner block the most value?",
        "complete" if leaders and q12.get("leader_count")==1 else "partial",
        f"Under the tool's explicit gross planned sales value metric, the leader is {leader.get('material_name')} ({leader.get('material_code')}), {leader.get('po_id')}, owner {leader.get('buyer_name')}: INR {leader.get('planned_sales_value_inr'):,.2f}. Demand {leader.get('demand_qty')} vs {leader.get('stock_qty_usable')} usable in the 15 Dec SO snapshot; {leader.get('po_qty_open')} units remain open on the linked PO. This is an exposure proxy, not confirmed lost revenue.",q12)

    OUT.parent.mkdir(parents=True,exist_ok=True)
    with OUT.open("w",newline="",encoding="utf-8-sig") as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    counts={s:sum(r["status"]==s for r in rows) for s in sorted({r["status"] for r in rows})}
    print(json.dumps({"questions":len(rows),"statuses":counts,"output":str(OUT),
                      "results":[{"id":r["question_id"],"status":r["status"],"finding":r["finding"],"source_count":r["source_count"]} for r in rows]},ensure_ascii=True,indent=2))
    return 0

if __name__=="__main__": raise SystemExit(main())
