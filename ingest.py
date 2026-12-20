from __future__ import annotations

import argparse
import json
from pathlib import Path

from factorykg.graph import export_graph
from factorykg.ingest import ingest_folder
from factorykg.integrity import check_integrity


def main() -> int:
    parser = argparse.ArgumentParser(description="Incrementally ingest factory source files into SQLite.")
    parser.add_argument("folder", help="Folder containing CSV, message, book, and Odoo source files")
    parser.add_argument("--db", default="factorykg.sqlite3", help="SQLite database path")
    parser.add_argument("--graph-export", default="graph.json", help="NetworkX node-link JSON export")
    args = parser.parse_args()
    result = ingest_folder(args.folder, args.db)
    integrity = check_integrity(args.db)
    result["integrity"] = integrity
    result["graph"] = export_graph(args.db, args.graph_export)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if integrity["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
