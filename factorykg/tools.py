"""Deterministic, provenance-returning query tools for the factory graph."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import date
from pathlib import Path
from statistics import median
from typing import Any

REFERENCE_DATE = "2026-12-15"


class FactoryTools:
    def __init__(self, db_path: str | Path, reference_date: str = REFERENCE_DATE):
        self.db_path = str(db_path)
        self.reference_date = reference_date
        self._cache: dict[str, list[dict[str, Any]]] = {}

    def _db(self):
        db = sqlite3.connect(self.db_path)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _date(s: str | None) -> date | None:
        if not s: return None
        try: return date.fromisoformat(s[:10])
        except ValueError: return None

    def _records(self, table: str) -> list[dict[str, Any]]:
        if table in self._cache:
            return self._cache[table]
        db = self._db()
        rows = db.execute("""SELECT r.*,f.relative_path FROM source_record r JOIN source_file f USING(source_file_id)
                           WHERE r.record_kind=? AND f.source_file_id=(SELECT MAX(f2.source_file_id) FROM source_file f2 WHERE f2.relative_path=f.relative_path)
                           ORDER BY r.source_record_id""", (f"csv_row:{table}",)).fetchall()
        db.close()
        records = [{**dict(r), "data": json.loads(r["raw_json"] or "{}"),
                 "source": {"file": r["relative_path"], "locator": r["locator"], "source_record_id": r["source_record_id"]}}
                for r in rows]
        self._cache[table] = records
        return records

    @staticmethod
    def _ref(record: dict[str, Any], columns: list[str] | None = None) -> dict[str, Any]:
        ref = dict(record["source"])
        if columns: ref["columns"] = columns
        return ref

    def lookup_po(self, po_id: str) -> dict[str, Any]:
        po = next((r for r in self._records("purchase_orders") if r["data"].get("po_id") == po_id), None)
        if not po: return {"found": False, "po_id": po_id, "sources": []}
        data = po["data"]
        people = {r["data"].get("person_id"): r["data"] for r in self._records("people")}
        vendors = {r["data"].get("vendor_id"): r["data"] for r in self._records("vendors")}
        lines = [r for r in self._records("purchase_order_lines") if r["data"].get("po_id") == po_id and r["aggregate_eligible"]]
        receipts = self._records("receipts")
        checks = self._records("quality_checks")
        line_out = []
        for r in lines:
            d = r["data"]
            line_receipts = [x for x in receipts if x["data"].get("po_line_id") == d.get("po_line_id")]
            receipt_ids = {x["data"].get("receipt_id") for x in line_receipts}
            line_checks = [x for x in checks if x["data"].get("receipt_id") in receipt_ids]
            line_out.append({"po_line_id": d.get("po_line_id"), "material_code": d.get("rm_code"),
                             "quantity": _num(d.get("qty")), "unit_price": _num(d.get("unit_price")),
                             "currency": data.get("currency"), "promised_date": d.get("promised_date"),
                             "qty_received": _num(d.get("qty_received")), "source": self._ref(r),
                             "receipts": [{**x["data"], "source": self._ref(x)} for x in line_receipts],
                             "quality_checks": [{**x["data"], "source": self._ref(x)} for x in line_checks]})
        v = vendors.get(data.get("vendor_id"), {})
        p = people.get(data.get("buyer_id"), {})
        refs = [self._ref(po, ["po_id", "vendor_id", "buyer_id", "created_at", "approved_at", "currency", "status"])] + [x["source"] for x in line_out]
        vendor_rec = next((r for r in self._records("vendors") if r["data"].get("vendor_id") == data.get("vendor_id")), None)
        person_rec = next((r for r in self._records("people") if r["data"].get("person_id") == data.get("buyer_id")), None)
        if vendor_rec: refs.append(self._ref(vendor_rec, ["vendor_id", "name"]))
        if person_rec: refs.append(self._ref(person_rec, ["person_id", "name", "role"]))
        refs.extend(x["source"] for line in line_out for x in line["receipts"])
        refs.extend(x["source"] for line in line_out for x in line["quality_checks"])
        message_context = self._message_context_for_po(po_id)
        refs.extend(x["source"] for x in message_context)
        receipt_conflicts = self._receipt_conflicts_for_lines([x["source"]["source_record_id"] for x in line_out])
        for conflict in receipt_conflicts:
            message_files = {item["source"]["file"] for item in conflict["evidence"]
                             if item["origin"] == "message_assertion"}
            conflict["message_context"] = [item for item in message_context
                if item["source"]["file"] in message_files]
        refs.extend(evidence["source"] for conflict in receipt_conflicts for evidence in conflict["evidence"])
        receipt_count = sum(len(x["receipts"]) for x in line_out)
        return {"found": True, "purchase_order": {**data, "vendor_name": v.get("name"), "buyer_name": p.get("name"), "lines": line_out},
                "receipt_status": "receipt_recorded" if receipt_count else "no_receipt_record",
                "receipt_conflicts": receipt_conflicts, "message_context": message_context, "sources": _dedupe_refs(refs)}

    def _receipt_conflicts_for_lines(self, source_record_ids: list[int]) -> list[dict[str, Any]]:
        """Return preserved ERP/message receipt conflicts linked to these PO rows."""
        if not source_record_ids: return []
        db = self._db()
        marks = ",".join("?" for _ in source_record_ids)
        groups = [row[0] for row in db.execute(f"""SELECT DISTINCT c.conflict_group_id
            FROM claim c JOIN claim_evidence ce USING(claim_id)
            WHERE ce.source_record_id IN ({marks}) AND c.conflict_group_id IS NOT NULL
              AND c.conflict_group_id LIKE 'receipt-quantity:%'""", source_record_ids)]
        output = []
        for group in groups:
            rows = db.execute("""SELECT c.claim_id,c.predicate,c.literal_value,c.claim_origin,
                c.conflict_group_id,ce.evidence_role,ce.quoted_text,r.source_record_id,r.locator,
                r.raw_text,f.relative_path FROM claim c JOIN claim_evidence ce USING(claim_id)
                JOIN source_record r USING(source_record_id) JOIN source_file f USING(source_file_id)
                WHERE c.conflict_group_id=? AND f.source_file_id=(SELECT MAX(f2.source_file_id)
                FROM source_file f2 WHERE f2.relative_path=f.relative_path)
                ORDER BY c.claim_origin,r.source_record_id""", (group,)).fetchall()
            by_claim: dict[str, dict[str, Any]] = {}
            for row in rows:
                item = by_claim.setdefault(row["claim_id"], {"value": row["literal_value"],
                    "predicate": row["predicate"], "origin": row["claim_origin"], "roles": [],
                    "quoted_text": row["quoted_text"] or row["raw_text"],
                    "source": {"file": row["relative_path"], "locator": row["locator"],
                               "source_record_id": row["source_record_id"]}})
                if row["evidence_role"] not in item["roles"]: item["roles"].append(row["evidence_role"])
            evidence = list(by_claim.values())
            if evidence:
                output.append({"conflict_group_id": group, "evidence": evidence})
        db.close()
        return output

    def _message_context_for_po(self, po_id: str) -> list[dict[str, Any]]:
        """Return messages mentioning a PO and their same-file conversation context."""
        db = self._db()
        direct = db.execute("""SELECT r.source_file_id FROM source_record r JOIN source_file f USING(source_file_id)
            WHERE f.source_kind IN ('whatsapp','email','meeting_note')
              AND f.source_file_id=(SELECT MAX(f2.source_file_id) FROM source_file f2 WHERE f2.relative_path=f.relative_path)
              AND r.raw_text LIKE ?""", (f"%{po_id}%",)).fetchall()
        file_ids = sorted({r[0] for r in direct})
        if not file_ids:
            db.close(); return []
        placeholders = ",".join("?" for _ in file_ids)
        rows = db.execute(f"""SELECT r.source_record_id,r.locator,r.record_kind,r.observed_at,r.speaker_or_author,r.raw_text,
            f.relative_path FROM source_record r JOIN source_file f USING(source_file_id)
            WHERE r.source_file_id IN ({placeholders}) ORDER BY r.source_file_id,r.source_record_id""", file_ids).fetchall()
        db.close()
        return [{"text": (r["raw_text"] or "")[:1200], "record_kind": r["record_kind"],
                 "observed_at": r["observed_at"], "speaker_or_author": r["speaker_or_author"],
                 "direct_po_match": po_id.casefold() in (r["raw_text"] or "").casefold(),
                 "source": {"file": r["relative_path"], "locator": r["locator"],
                            "source_record_id": r["source_record_id"]}} for r in rows]

    def order_material_path(self, so_id: str, as_of_date: str | None = None) -> dict[str, Any]:
        cutoff = as_of_date or self.reference_date
        so = next((r for r in self._records("sales_orders") if r["data"].get("so_id") == so_id), None)
        if not so: return {"found": False, "so_id": so_id, "as_of_date": cutoff, "sources": []}
        sol = [r for r in self._records("sales_order_lines") if r["data"].get("so_id") == so_id]
        plans = [r for r in self._records("production_plan") if r["data"].get("so_id") == so_id and r["data"].get("build_date", "") <= cutoff]
        boms = self._records("bom")
        products = {r["data"].get("product_code"): r["data"] for r in self._records("products")}
        vendors = {r["data"].get("vendor_id"): r["data"] for r in self._records("vendors")}
        polines = [r for r in self._records("purchase_order_lines") if r["aggregate_eligible"]]
        pos = {r["data"].get("po_id"): r["data"] for r in self._records("purchase_orders")}
        stocks = [r for r in self._records("inventory_snapshots") if r["data"].get("snapshot_date", "") <= cutoff]
        result = []
        sources = [self._ref(so)]
        for line in sol:
            fg = line["data"].get("fg_code")
            related_plans = [p for p in plans if p["data"].get("fg_code") == fg]
            components = [b for b in boms if b["data"].get("fg_code") == fg]
            comp_out = []
            for bom in components:
                bd = bom["data"]; material = bd.get("rm_code")
                ps = [x for x in polines if x["data"].get("rm_code") == material]
                po_out = []
                for pl in ps:
                    pod = pos.get(pl["data"].get("po_id"), {})
                    # This path is centered on one sales order. Including every PO
                    # ever placed for the same material made ordinary paths enormous
                    # and forced the model to rediscover the SO association.
                    if pod.get("so_id") != so_id:
                        continue
                    vendor = vendors.get(pod.get("vendor_id"), {})
                    po_out.append({"po_id": pod.get("po_id"), "so_id": pod.get("so_id"), "status": pod.get("status"), "vendor_id": pod.get("vendor_id"),
                                   "vendor_name": vendor.get("name"), "vendor_country": vendor.get("country"), "vendor_lane": vendor.get("lane"),
                                   "buyer_id": pod.get("buyer_id"), "approved_at": pod.get("approved_at"),
                                   "qty_ordered": _num(pl["data"].get("qty")), "qty_received": _num(pl["data"].get("qty_received")),
                                   "promised_date": pl["data"].get("promised_date"), "source": self._ref(pl),
                                   "po_source": next((self._ref(x) for x in self._records("purchase_orders") if x["data"].get("po_id") == pod.get("po_id")), None)})
                # Snapshot stock is associated with a sales order in this export. Never add
                # allocations belonging to other orders to infer this order's availability.
                dated_stock = [s for s in stocks if s["data"].get("rm_code") == material
                               and s["data"].get("so_id") == so_id]
                latest = max((s["data"].get("snapshot_date", "") for s in dated_stock), default=None)
                latest_stock = [s for s in dated_stock if s["data"].get("snapshot_date") == latest]
                stock_qty = sum(_num(s["data"].get("qty_usable")) or 0 for s in latest_stock)
                comp_out.append({"material_code": material, "material_name": products.get(material, {}).get("name"),
                                 "qty_per_fg": _num(bd.get("qty_per_fg")), "bom_version": bd.get("bom_version"),
                                 "bom_status": bd.get("bom_status"), "latest_stock_date": latest,
                                 "stock_qty_usable": stock_qty if latest_stock else None,
                                 "stock_assessment": "recorded_for_order" if latest_stock else "no_snapshot_for_order_material",
                                 "stock_sources": [self._ref(s) for s in latest_stock],
                                 "purchase_orders": po_out, "source": self._ref(bom)})
                sources.append(self._ref(bom))
                sources.extend(self._ref(s) for s in latest_stock)
                sources.extend(x["source"] for x in po_out)
                sources.extend(x["po_source"] for x in po_out if x["po_source"])
            for p in related_plans: sources.append(self._ref(p))
            sources.append(self._ref(line))
            result.append({"finished_good_code": fg, "finished_good_name": products.get(fg, {}).get("name"),
                           "sales_order_quantity": _num(line["data"].get("qty")),
                           "plans": [{**p["data"], "source": self._ref(p)} for p in related_plans],
                           "components": comp_out, "source": self._ref(line)})
        return {"found": True, "so_id": so_id, "as_of_date": cutoff, "finished_goods": result, "sources": _dedupe_refs(sources)}

    def production_blockers(self, so_id: str, build_date: str) -> dict[str, Any]:
        path = self.order_material_path(so_id, build_date)
        blockers = []; risks = []; unknowns = []
        for fg in path.get("finished_goods", []):
            plans = [p for p in fg["plans"] if p.get("build_date") == build_date]
            planned = sum(_num(p.get("planned_qty")) or 0 for p in plans)
            plan_sources = [p["source"] for p in plans if p.get("source")]
            if not planned: continue
            for comp in fg["components"]:
                if comp.get("bom_status", "").lower() != "approved":
                    continue
                demand = planned * (_num(comp.get("qty_per_fg")) or 0)
                open_pos = [p for p in comp["purchase_orders"] if p.get("so_id") == so_id and
                            (p.get("qty_ordered") or 0) > (p.get("qty_received") or 0)]
                if comp.get("stock_qty_usable") is not None and demand > comp["stock_qty_usable"]:
                    blockers.append({"finished_good": fg["finished_good_name"], "build_date": build_date,
                                     "planned_qty": planned, "material_code": comp["material_code"],
                                     "material_name": comp["material_name"], "demand_qty": demand,
                                     "stock_qty_usable": comp["stock_qty_usable"], "shortage_qty": demand - comp["stock_qty_usable"],
                                     "reason": "recorded stock is below planned BOM demand",
                                     "open_purchase_orders": open_pos, "bom_source": comp["source"],
                                     "plan_sources": plan_sources, "stock_sources": comp.get("stock_sources", [])})
                elif comp.get("stock_qty_usable") is None and open_pos:
                    risks.append({"finished_good": fg["finished_good_name"], "build_date": build_date,
                                     "planned_qty": planned, "material_code": comp["material_code"],
                                     "material_name": comp["material_name"], "demand_qty": demand,
                                     "stock_qty_usable": None, "shortage_qty": None,
                                     "reason": "open PO is linked to this sales order, but no order-scoped stock snapshot is recorded; shortage is unverified",
                                     "open_purchase_orders": open_pos,
                                     "bom_source": comp["source"], "plan_sources": plan_sources,
                                     "stock_sources": comp.get("stock_sources", [])})
                elif comp.get("stock_qty_usable") is None:
                    unknowns.append({"material_code": comp["material_code"], "material_name": comp["material_name"],
                                     "reason": "no order-scoped stock snapshot or open order-linked PO found",
                                     "bom_source": comp["source"], "plan_sources": plan_sources,
                                     "stock_sources": comp.get("stock_sources", [])})
        sources: list[dict[str, Any] | None] = [path.get("sources", [None])[0] if path.get("sources") else None]
        for item in blockers + risks + unknowns:
            sources.extend([item.get("bom_source"), *item.get("plan_sources", []), *item.get("stock_sources", [])])
            for po in item.get("open_purchase_orders", []):
                sources.extend([po.get("source"), po.get("po_source")])
        return {"so_id": so_id, "build_date": build_date, "blockers": blockers, "risks": risks,
                "unknowns": unknowns, "blocked": bool(blockers), "at_risk": bool(risks),
                "sources": _dedupe_refs(sources)}

    def count_unreceived_pos(self, approval_month: str) -> dict[str, Any]:
        if not re.fullmatch(r"\d{4}-\d{2}", approval_month): raise ValueError("approval_month must be YYYY-MM")
        orders = [r for r in self._records("purchase_orders") if (r["data"].get("approved_at") or "").startswith(approval_month)]
        lines = [r for r in self._records("purchase_order_lines") if r["aggregate_eligible"]]
        by_po: dict[str, list[dict[str, Any]]] = {}
        for line in lines: by_po.setdefault(line["data"].get("po_id", ""), []).append(line)
        missed = []
        for po in orders:
            d = po["data"]; po_lines = by_po.get(d.get("po_id"), [])
            received = sum(_num(x["data"].get("qty_received")) or 0 for x in po_lines)
            if po_lines and received == 0:
                missed.append({"po_id": d.get("po_id"), "vendor_id": d.get("vendor_id"), "buyer_id": d.get("buyer_id"),
                               "approved_at": d.get("approved_at"), "line_count": len(po_lines), "qty_received": 0,
                               "source": self._ref(po), "line_sources": [self._ref(x) for x in po_lines]})
        return {"approval_month": approval_month, "count": len(missed), "purchase_order_ids": [x["po_id"] for x in missed],
                "purchase_orders": missed, "sources": _dedupe_refs([x["source"] for x in missed] + [r for x in missed for r in x["line_sources"]])}

    def supplier_delivery_stats(self, start_date: str, end_date: str, min_deliveries: int = 10,
                                vendor_name: str | None = None) -> dict[str, Any]:
        start, end = self._date(start_date), self._date(end_date)
        if not start or not end or end < start: raise ValueError("Invalid delivery date range")
        pos = {r["data"].get("po_id"): r for r in self._records("purchase_orders")}
        lines = {r["data"].get("po_line_id"): r for r in self._records("purchase_order_lines") if r["aggregate_eligible"]}
        vendors = {r["data"].get("vendor_id"): r["data"].get("name") for r in self._records("vendors")}
        by_vendor: dict[str, list[tuple[int, dict[str, Any], dict[str, Any]]]] = {}
        for receipt in self._records("receipts"):
            rd = receipt["data"]
            gate = self._date(rd.get("gate_date"))
            if not gate or gate < start or gate > end: continue
            line = lines.get(rd.get("po_line_id")); po = pos.get(line["data"].get("po_id")) if line else None
            if not line or not po: continue
            approved = self._date(po["data"].get("approved_at"))
            if not approved: continue
            days = (gate - approved).days
            by_vendor.setdefault(po["data"].get("vendor_id", ""), []).append((days, receipt, po))
        stats = []
        for vendor_id, items in by_vendor.items():
            vendor_name_value = vendors.get(vendor_id)
            if vendor_name and (vendor_name_value or "").casefold() != vendor_name.casefold():
                continue
            if len(items) < min_deliveries: continue
            values = sorted(x[0] for x in items)
            med = median(values)
            p90 = _percentile(values, .9)
            stats.append({"vendor_id": vendor_id, "vendor_name": vendor_name_value, "deliveries": len(items),
                          "median_days": med, "p90_days": p90, "p90_minus_median_days": p90 - med,
                          "source_count": len(items), "sources": _dedupe_refs([self._ref(x[1]) for x in items] + [self._ref(x[2]) for x in items])})
        stats.sort(key=lambda x: (-x["p90_minus_median_days"], x["vendor_id"]))
        summaries = [{k: v for k, v in row.items() if k != "sources"} for row in stats]
        top = stats[0] if stats and not vendor_name else None
        return {"start_date": start_date, "end_date": end_date, "min_deliveries": min_deliveries,
                "ranking": summaries, "most_variable": top,
                "selected_supplier": stats[0] if vendor_name and stats else None}

    def january_plan_exposure(self, plan_month: str = "2027-01", as_of_date: str | None = None) -> dict[str, Any]:
        """Rank material/PO risks by gross planned sales value, with cited calculation inputs.

        Exposure is a planning proxy, not confirmed lost revenue: for each draft-plan
        sales-order/material pair, value is planned finished-good quantity times the
        matching sales-order-line unit price. Pairs with a missing/insufficient
        order-scoped snapshot and an open, unreceived order-linked PO are included.
        If multiple open POs cover one pair, the exposure is intentionally flagged as
        overlapping rather than summed as independent value.
        """
        cutoff = as_of_date or self.reference_date
        if not re.fullmatch(r"\d{4}-\d{2}", plan_month): raise ValueError("plan_month must be YYYY-MM")
        plans = [r for r in self._records("production_plan")
                 if r["data"].get("build_date", "").startswith(plan_month)
                 and "draft" in (str(r["data"].get("plan_status", "")) + " " + str(r["data"].get("plan_version", ""))).casefold()]
        sales = {(r["data"].get("so_id"), r["data"].get("fg_code")): r for r in self._records("sales_order_lines")}
        bom_by_fg: dict[str, list[dict[str, Any]]] = {}
        for r in self._records("bom"):
            if str(r["data"].get("bom_status", "")).casefold() == "approved":
                bom_by_fg.setdefault(r["data"].get("fg_code"), []).append(r)
        orders = {r["data"].get("po_id"): r for r in self._records("purchase_orders")}
        vendors = {r["data"].get("vendor_id"): r for r in self._records("vendors")}
        people = {r["data"].get("person_id"): r for r in self._records("people")}
        po_lines: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in self._records("purchase_order_lines"):
            if not r["aggregate_eligible"]: continue
            d = r["data"]; po = orders.get(d.get("po_id"))
            if po:
                po_lines.setdefault((po["data"].get("so_id"), d.get("rm_code")), []).append(r)
        stock: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in self._records("inventory_snapshots"):
            d = r["data"]
            if d.get("snapshot_date", "") <= cutoff:
                stock.setdefault((d.get("so_id"), d.get("rm_code")), []).append(r)

        grouped: dict[tuple[str, str], dict[str, Any]] = {}
        for plan in plans:
            pd = plan["data"]; so_id, fg = pd.get("so_id"), pd.get("fg_code")
            quantity = _num(pd.get("planned_qty")) or 0
            sale = sales.get((so_id, fg))
            unit_price = _num(sale["data"].get("unit_price")) if sale else None
            for bom in bom_by_fg.get(fg, []):
                bd = bom["data"]; material = bd.get("rm_code")
                key = (so_id, material)
                row = grouped.setdefault(key, {"so_id":so_id,"material_code":material,"plan_qty":0,
                    "demand_qty":0,"planned_sales_value_inr":0.0,"unit_price_missing":False,
                    "plan_sources":[],"sales_sources":[],"bom_sources":[]})
                row["plan_qty"] += quantity
                row["demand_qty"] += quantity * (_num(bd.get("qty_per_fg")) or 0)
                if unit_price is None: row["unit_price_missing"] = True
                else: row["planned_sales_value_inr"] += quantity * unit_price
                row["plan_sources"].append(self._ref(plan))
                row["bom_sources"].append(self._ref(bom))
                if sale: row["sales_sources"].append(self._ref(sale))

        candidates = []
        for (so_id, material), item in grouped.items():
            snapshots = stock.get((so_id, material), [])
            latest = max((r["data"].get("snapshot_date", "") for r in snapshots), default=None)
            latest_rows = [r for r in snapshots if r["data"].get("snapshot_date") == latest] if latest else []
            available = sum(_num(r["data"].get("qty_usable")) or 0 for r in latest_rows) if latest_rows else None
            if available is not None and available >= item["demand_qty"]: continue
            open_lines = [r for r in po_lines.get((so_id, material), [])
                          if (_num(r["data"].get("qty")) or 0) > (_num(r["data"].get("qty_received")) or 0)]
            if not open_lines: continue
            product = next((r["data"] for r in self._records("products") if r["data"].get("product_code") == material), {})
            for line in open_lines:
                ld = line["data"]; po = orders[ld["po_id"]]; pod = po["data"]
                vendor = vendors.get(pod.get("vendor_id")); buyer = people.get(pod.get("buyer_id"))
                refs = [*item["plan_sources"], *item["sales_sources"], *item["bom_sources"],
                        self._ref(line), self._ref(po), *(self._ref(r) for r in latest_rows)]
                if vendor: refs.append(self._ref(vendor))
                if buyer: refs.append(self._ref(buyer))
                candidates.append({"so_id":so_id,"material_code":material,"material_name":product.get("name"),
                    "po_id":pod.get("po_id"),"po_status":pod.get("status"),"buyer_name":buyer["data"].get("name") if buyer else None,
                    "vendor_name":vendor["data"].get("name") if vendor else None,"plan_qty":item["plan_qty"],
                    "demand_qty":item["demand_qty"],"stock_snapshot_date":latest,"stock_qty_usable":available,
                    "po_qty_open":max(0,(_num(ld.get("qty")) or 0)-(_num(ld.get("qty_received")) or 0)),
                    "planned_sales_value_inr":round(item["planned_sales_value_inr"],2),
                    "unit_price_missing":item["unit_price_missing"],"overlaps_other_open_pos":len(open_lines)>1,
                    "reason":"order-scoped stock is missing or below total draft-plan demand and this linked PO still has unreceived quantity",
                    "sources":_dedupe_refs(refs)})
        candidates.sort(key=lambda x:(-x["planned_sales_value_inr"],x["material_code"],x["po_id"]))
        if not candidates:
            return {"plan_month":plan_month,"as_of_date":cutoff,"metric":"gross planned sales value (INR)",
                    "candidate_count":0,"leaders":[],"ranking":[]}
        highest = candidates[0]["planned_sales_value_inr"]
        leaders = [r for r in candidates if r["planned_sales_value_inr"] == highest]
        ranking = [{k:v for k,v in r.items() if k != "sources"} for r in candidates[:25]]
        return {"plan_month":plan_month,"as_of_date":cutoff,
                "metric":"gross planned sales value (INR) = January draft planned FG quantity × sales-order-line unit price; at-risk material/PO pairs may overlap",
                "candidate_count":len(candidates),"leader_count":len(leaders),"leaders":leaders,"ranking":ranking}

    def person_open_pos(self, person_id: str, as_of_date: str | None = None,
                        limit: int | None = None, offset: int = 0) -> dict[str, Any]:
        cutoff = as_of_date or self.reference_date
        person = next((r for r in self._records("people") if r["data"].get("person_id") == person_id
                       or r["data"].get("name", "").casefold() == person_id.casefold()), None)
        if not person: return {"found": False, "person_id": person_id, "purchase_orders": [], "sources": []}
        resolved_person_id = person["data"].get("person_id")
        pos = [r for r in self._records("purchase_orders") if r["data"].get("buyer_id") == resolved_person_id and r["data"].get("created_at", "")[:10] <= cutoff]
        lines = [r for r in self._records("purchase_order_lines") if r["aggregate_eligible"]]
        result = []
        for po in pos:
            pd = po["data"]; pls = [x for x in lines if x["data"].get("po_id") == pd.get("po_id")]
            line_details = []
            for x in pls:
                ordered = _num(x["data"].get("qty")) or 0
                received = _num(x["data"].get("qty_received")) or 0
                line_details.append({"material_code": x["data"].get("rm_code"), "qty_ordered": ordered,
                                     "qty_received": received, "qty_open": max(0, ordered - received), "source": self._ref(x)})
            open_lines = [x for x in line_details if x["qty_open"] > 0]
            if pls and open_lines:
                result.append({"po_id": pd.get("po_id"), "status": pd.get("status"), "vendor_id": pd.get("vendor_id"),
                               "open_line_count": len(open_lines), "lines": line_details,
                               "source": self._ref(po), "line_sources": [self._ref(x) for x in pls]})
        start = max(0, int(offset))
        page = result[start:start + max(1, min(int(limit), 100))] if limit is not None else result
        return {"found": True, "person": person["data"], "as_of_date": cutoff, "total_open_pos": len(result),
                "offset": start if limit is not None else 0, "returned_count": len(page),
                "has_more": limit is not None and start + len(page) < len(result), "purchase_orders": page,
                "sources": _dedupe_refs([self._ref(person)] + [x["source"] for x in page] + [r for x in page for r in x["line_sources"]])}

    def search_evidence(self, query: str, limit: int = 10) -> dict[str, Any]:
        # The model may request an unbounded result set; keep lexical retrieval small.
        limit = max(1, min(int(limit), 20))
        db = self._db()
        pattern = f"%{query}%"
        rows = db.execute("""SELECT r.source_record_id,r.locator,r.record_kind,r.observed_at,r.speaker_or_author,r.raw_text,r.raw_json,f.relative_path
           FROM source_record r JOIN source_file f USING(source_file_id)
           WHERE f.source_file_id=(SELECT MAX(f2.source_file_id) FROM source_file f2 WHERE f2.relative_path=f.relative_path)
             AND (r.raw_text LIKE ? OR r.raw_json LIKE ?) ORDER BY r.observed_at DESC,r.source_record_id DESC LIMIT ?""",
           (pattern, pattern, limit)).fetchall()
        db.close()
        hits = []
        for r in rows:
            raw = r["raw_text"] or r["raw_json"] or ""
            hits.append({"text": raw[:1200], "record_kind": r["record_kind"], "observed_at": r["observed_at"],
                         "speaker_or_author": r["speaker_or_author"],
                         "source": {"file": r["relative_path"], "locator": r["locator"], "source_record_id": r["source_record_id"]}})
        return {"query": query, "hits": hits, "sources": [x["source"] for x in hits]}

    def book_guidance(self, query: str, limit: int = 5) -> dict[str, Any]:
        limit = max(1, min(int(limit), 8))
        db = self._db()
        terms = [x for x in re.findall(r"[\w-]+", query.lower()) if len(x) > 2]
        if not terms: return {"query": query, "passages": [], "sources": []}
        # AND-style filtering keeps small, relevant passages without another service.
        sql = """SELECT d.*,f.relative_path FROM document_chunk d JOIN source_record r USING(source_record_id)
                 JOIN source_file f USING(source_file_id) WHERE f.source_kind='book'
                 AND f.source_file_id=(SELECT MAX(f2.source_file_id) FROM source_file f2 WHERE f2.relative_path=f.relative_path)"""
        rows = db.execute(sql).fetchall(); db.close()
        scored = []
        for row in rows:
            body = row["text"].lower()
            score = sum(len(re.findall(r"(?<!\w)" + re.escape(term) + r"(?!\w)", body)) for term in terms)
            if " ".join(terms) in body: score += 10
            if score: scored.append((score, row))
        scored.sort(key=lambda x: (-x[0], x[1]["relative_path"], x[1]["chunk_index"]))
        passages = [{"text": r["text"], "heading": r["heading"], "page_start": r["page_start"], "page_end": r["page_end"],
                     "source": {"file": r["relative_path"], "locator": f"page:{r['page_start']}:chunk:{r['chunk_index']}" if r["page_start"] else f"chunk:{r['chunk_index']}", "source_record_id": r["source_record_id"]},
                     "score": score} for score, r in scored[:limit]]
        return {"query": query, "passages": passages, "sources": [p["source"] for p in passages]}


def _num(value: Any) -> int | float | None:
    if value in (None, ""): return None
    try:
        n = float(value)
        return int(n) if n.is_integer() else n
    except (TypeError, ValueError): return None


def _percentile(values: list[float], q: float) -> float:
    if not values: return 0
    if len(values) == 1: return float(values[0])
    position = (len(values) - 1) * q
    lower = int(position); upper = min(lower + 1, len(values) - 1)
    return values[lower] + (values[upper] - values[lower]) * (position - lower)


def _dedupe_refs(refs: list[dict[str, Any] | None]) -> list[dict[str, Any]]:
    result = []; seen = set()
    for ref in refs:
        if not ref: continue
        key = (ref.get("source_record_id"), ref.get("file"), ref.get("locator"))
        if key not in seen: seen.add(key); result.append(ref)
    return result
