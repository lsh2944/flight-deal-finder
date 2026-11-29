"""CLI: python -m fdf <prepare|ingest|report|expire> ..."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

from . import config, db, expire, ingest, prepare, report
from .config import ROOT
from .validate import JST


def main(argv: list[str] | None = None) -> int:
    # Windows コンソールでも韓国語を出力できるようにする
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="fdf")
    p.add_argument("--db", default=None, help="DB 경로 (기본: data/fdf.sqlite)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("prepare", help="검색 계획 출력")
    sp.add_argument("--route", required=True)
    si = sub.add_parser("ingest", help="결과 JSON 반영")
    si.add_argument("file")
    sr = sub.add_parser("report", help="리포트 생성")
    sr.add_argument("--route", required=True)
    sub.add_parser("expire", help="만료 데이터 정리")
    args = p.parse_args(argv)

    cfg = config.load()
    conn = db.connect(args.db)
    now = datetime.now(JST)
    try:
        if args.cmd == "prepare":
            plan = prepare.build_plan(conn, cfg, args.route, now)
            print(json.dumps(plan, ensure_ascii=False, indent=2))
        elif args.cmd == "ingest":
            path = Path(args.file)
            payload = json.loads(path.read_text(encoding="utf-8"))
            summary = ingest.ingest(conn, cfg, payload, path.name, now)
            done = ROOT / "data" / "inbox" / "processed"
            done.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(done / path.name))
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        elif args.cmd == "report":
            text = report.build(conn, cfg, args.route, now)
            out = ROOT / "reports" / f"{args.route}-{now.date().isoformat()}.md"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
            print(text)
            print(f"\n[저장됨] {out}")
        elif args.cmd == "expire":
            counts = expire.run(conn, cfg.settings["retention"], now.date(), now)
            print(json.dumps(counts, ensure_ascii=False, indent=2))
    except (prepare.PrepareError, ingest.IngestError, KeyError, ValueError) as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
