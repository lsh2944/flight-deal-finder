"""CLI: python -m fdf <prepare|ingest|report|expire> ..."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from . import config, db, expire, ingest, prepare, report, salewatch
from .validate import JST


def _codes(s: str) -> list[str]:
    return [c.strip().upper() for c in s.split(",") if c.strip()]


def main(argv: list[str] | None = None) -> int:
    # Windows コンソールでも韓国語を出力できるようにする
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="fdf")
    p.add_argument("--db", default=None, help="DB 경로 (기본: data/fdf.sqlite)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("prepare", help="검색 조건으로 search_log 폴더를 만들고 검색 계획 출력")
    sp.add_argument("--key", required=True, help="도시 코드 노선키 (예: TYO-BKK)")
    sp.add_argument("--name", required=True, help="표시 이름 (예: 도쿄-방콕)")
    sp.add_argument("--origin", required=True, help="출발 공항 코드, 쉼표 구분 (예: NRT,HND)")
    sp.add_argument("--destination", required=True, help="도착 공항 코드, 쉼표 구분 (예: BKK,DMK)")
    sp.add_argument("--depart", required=True, help="출발일 YYYY-MM-DD (범위면 시작일)")
    sp.add_argument("--depart-end", help="출발일 범위의 끝 (생략하면 --depart 와 같음)")
    sp.add_argument("--return", dest="return_date", help="귀국일 YYYY-MM-DD (왕복)")
    sp.add_argument("--one-way", action="store_true", help="편도")
    sp.add_argument("--adults", default="1", help="성인 인원 (1 이상 정수, 기본 1). 운임은 이 인원 합계로 기록")
    sp.add_argument("--set", action="append", default=[], help="이번 실행만 바꿀 기본 조건 key=value (TOML 표기)")
    si = sub.add_parser("ingest", help="search_log 폴더의 results.json 반영 + 리포트 생성")
    si.add_argument("log_dir")
    spv = sub.add_parser("preview", help="results.json 검증 + 임시 TOP N·최종 확인 대상 출력(파일·특가 DB 변경 없음)")
    spv.add_argument("log_dir")
    sr = sub.add_parser("report", help="search_log 폴더의 리포트 다시 만들기")
    sr.add_argument("log_dir")
    sub.add_parser("expire", help="만료된 특가 정리")
    sub.add_parser("sale-prepare", help="특가 확인 모드: sale_log 폴더를 만들고 확인 계획 출력")
    ssi = sub.add_parser("sale-ingest", help="특가 확인 모드: sale_log 폴더의 results.json 반영 + 리포트")
    ssi.add_argument("log_dir")
    ssr = sub.add_parser("sale-report", help="특가 확인 모드: 리포트 다시 만들기")
    ssr.add_argument("log_dir")
    args = p.parse_args(argv)

    cfg = config.load()
    conn = db.connect(args.db)
    now = datetime.now(JST)
    try:
        if args.cmd == "prepare":
            overrides = prepare.parse_overrides(args.set)
            params = prepare.build_params(
                args.key.upper(), args.name, _codes(args.origin), _codes(args.destination), args.depart,
                args.depart_end, args.return_date, args.one_way, cfg.defaults.get("flex_days", 1), overrides,
                args.adults)
            plan = prepare.build_plan(conn, cfg, params, now)
            print(json.dumps(plan, ensure_ascii=False, indent=2))
        elif args.cmd == "ingest":
            summary = ingest.ingest(conn, cfg, Path(args.log_dir), now)
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            print(f"\n[리포트] {Path(args.log_dir) / 'report.md'}")
        elif args.cmd == "preview":
            print(json.dumps(ingest.preview(conn, cfg, Path(args.log_dir), now), ensure_ascii=False, indent=2))
        elif args.cmd == "report":
            log_dir = Path(args.log_dir)
            route = ingest.load_route(cfg, log_dir)
            fares = json.loads((log_dir / "fares.json").read_text(encoding="utf-8"))
            results = json.loads((log_dir / "results.json").read_text(encoding="utf-8"))
            summary = json.loads((log_dir / "summary.json").read_text(encoding="utf-8"))
            # 区間航空券(直接乗り継ぎ用)は hub_legs.json がある実行だけ(旧形式は None で従来と同じ出力)
            hub_path = log_dir / "hub_legs.json"
            hub_legs = json.loads(hub_path.read_text(encoding="utf-8")) if hub_path.exists() else None
            text, _, html = report.build_from_log(conn, cfg, route, log_dir, fares, results.get("failures", []),
                                                  summary.get("rejected", []), now, pruned=summary.get("pruned", []),
                                                  calendar=summary.get("calendar", []), hub_legs=hub_legs)
            (log_dir / "report.md").write_text(text, encoding="utf-8")
            (log_dir / "report.html").write_text(html, encoding="utf-8")
            print(text)
        elif args.cmd == "expire":
            print(json.dumps(expire.run(conn, cfg.settings["retention"], now.date(), now), ensure_ascii=False, indent=2))
        elif args.cmd == "sale-prepare":
            print(json.dumps(salewatch.prepare(conn, cfg, now), ensure_ascii=False, indent=2))
        elif args.cmd == "sale-ingest":
            summary = salewatch.ingest(conn, cfg, Path(args.log_dir), now)
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            print(f"\n[리포트] {Path(args.log_dir) / 'report.html'}\n[리포트] {Path(args.log_dir) / 'report.md'}")
        elif args.cmd == "sale-report":
            log_dir = Path(args.log_dir)
            results = json.loads((log_dir / "results.json").read_text(encoding="utf-8"))
            summary = json.loads((log_dir / "summary.json").read_text(encoding="utf-8"))
            text, html = salewatch.build_reports(conn, cfg, log_dir, results.get("failures", []),
                                                 summary.get("rejected", []), now)
            salewatch.write_reports(log_dir, text, html)
            print(text)
    except (prepare.PrepareError, ingest.IngestError, salewatch.SaleWatchError, KeyError, ValueError,
            FileExistsError) as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
