"""特価確認モード: 登録航空会社全体の進行中・予定セールと、過去履歴に基づく時期予想をまとめる。

運賃は扱わない。結果は sale_log/<日時>/ に results.json・report.md・summary.json として残す。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from . import expire, sales
from .config import ROOT, Config
from .report import yen
from .validate import failures_of, iso_jst

SALE_LOG_ROOT = ROOT / "sale_log"


class SaleWatchError(Exception):
    pass


def _airline_index(cfg: Config) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for a in cfg.airlines:
        out.setdefault(a["code"], a)
    return out


def prepare(conn: sqlite3.Connection, cfg: Config, now: datetime, log_root: Path | None = None) -> dict:
    log_root = log_root or SALE_LOG_ROOT
    ret = cfg.settings["retention"]
    today = now.date()
    expire.run(conn, ret, today, now)  # 終了日を過ぎたセールを先に整理してから計画を出す
    recheck_cut = iso_jst(now - timedelta(days=ret["sale_recheck_days"]))
    soon = (today + timedelta(days=2)).isoformat()
    known = [dict(r) for r in conn.execute(
        "SELECT sale_id, route_id, airline, name, market, sale_start, sale_end, source_url, verified_at, status "
        "FROM sales WHERE status != 'ended' ORDER BY sale_end")]
    for s in known:
        s["needs_recheck"] = s["verified_at"] < recheck_cut or (s["sale_end"] is not None and s["sale_end"] <= soon)
    airlines = list(_airline_index(cfg).values())
    log_dir = log_root / now.strftime("%Y%m%d-%H%M%S")
    log_dir.mkdir(parents=True, exist_ok=False)
    return {
        "mode": "sales",
        "airlines": [{k: a.get(k) for k in ("code", "name", "type", "routes", "browser_access", "note") if a.get(k)}
                     for a in airlines],
        "browser_allowed": [a["code"] for a in airlines if a.get("browser_access") == "allowed"],
        "known_sales": known,
        "known_sources": [dict(r) for r in conn.execute("SELECT url, airline, market, kind, last_ok_at FROM sources")],
        "past_sales": [dict(r) for r in conn.execute(
            "SELECT airline, name, sale_start, sale_end, route_id FROM sales WHERE status='ended' ORDER BY airline, sale_start")],
        "log_dir": str(log_dir),
        "results_file": str(log_dir / "results.json"),
        "now": iso_jst(now),
    }


def _anniversary(d: date, year: int) -> date:
    try:
        return d.replace(year=year)
    except ValueError:  # 2/29
        return d.replace(year=year, day=28)


def predictions(conn: sqlite3.Connection, today: date, horizon_days: int) -> list[dict]:
    """過去の(終了済み)セールが例年どおりなら horizon_days 以内に始まる/開催中になる航空会社。

    実際の発表ではなく履歴からの推定。進行中・予定のセールがある航空会社は除く(実情報を優先)。
    """
    live = {r["airline"] for r in conn.execute("SELECT DISTINCT airline FROM sales WHERE status != 'ended'")}
    end_h = today + timedelta(days=horizon_days)
    found: dict[str, dict] = {}
    for r in conn.execute("SELECT * FROM sales WHERE status='ended'"):
        if r["airline"] in live:
            continue
        start = date.fromisoformat(r["sale_start"] or r["sale_end"])
        end = date.fromisoformat(r["sale_end"] or r["sale_start"])
        for year in (today.year - 1, today.year, today.year + 1):
            a_start = _anniversary(start, year)
            a_end = a_start + (end - start)
            if a_end >= today and a_start <= end_h and a_start.year >= today.year - 1:
                item = found.setdefault(r["airline"], {"airline": r["airline"], "windows": [], "basis": []})
                item["windows"].append((a_start, a_end))
                item["basis"].append(dict(r))
                break
    out = []
    for item in found.values():
        first = min(w[0] for w in item["windows"])
        item["expected_from"] = first
        item["in_progress_season"] = first <= today
        out.append(item)
    return sorted(out, key=lambda x: x["expected_from"])


def build_report(conn: sqlite3.Connection, cfg: Config, log_dir: Path, failures: list[dict], rejected: list,
                 now: datetime) -> str:
    today = now.date()
    sc = cfg.settings["sales"]
    names = {code: a.get("name", code) for code, a in _airline_index(cfg).items()}
    label = lambda code: f"{names.get(code, code)}({code})"  # noqa: E731
    route_label = lambda r: "전체" if r == sales.ALL_ROUTES else r  # noqa: E731
    covers = {1: "포함", 0: "미포함", None: "미확인"}

    L = [f"# 항공사 특가 현황 ({today.isoformat()})", ""]
    L.append(f"> 대상: 등록 항공사 {len(names)}곳. 이번 실행({log_dir.name})에서 확인·재확인한 특가와 누적 이력입니다. "
             "특가 조건·좌석은 수시로 바뀌므로 예약 전에 반드시 출처(항공사 공식)에서 다시 확인하세요.")
    L.append("")

    rows = conn.execute("SELECT * FROM sales WHERE status != 'ended' ORDER BY COALESCE(sale_end, '9999')").fetchall()
    active = [r for r in rows if r["status"] == "active"]
    upcoming = sorted([r for r in rows if r["status"] == "upcoming"], key=lambda r: r["sale_start"] or "9999")

    L.append("## 진행 중 특가")
    L.append("")
    if active:
        L.append("| 항공사 | 특가 | 판매 종료 | 탑승 기간 | 노선(이번 노선 포함 여부) | 최저가 | 출처 |")
        L.append("|---|---|---|---|---|---|---|")
        for r in active:
            if r["sale_end"]:
                left = (date.fromisoformat(r["sale_end"]) - today).days
                end = f"{r['sale_end']} (D-{left})" + (" ⚠️ 곧 종료" if left <= sc["soon_end_days"] else "")
            else:
                end = "미상"
            L.append(f"| {label(r['airline'])} | {r['name']} | {end} | {r['travel_start'] or '?'} ~ {r['travel_end'] or '?'} | "
                     f"{route_label(r['route_id'])} ({covers[r['covers_route']]}) | {yen(r['from_price_jpy'])} | "
                     f"[{'공식' if r['official'] else '기타'}]({r['source_url']}) |")
    else:
        L.append("확인된 진행 중 특가가 없습니다.")
    L.append("")

    L.append("## 예정 특가 (발표됨)")
    L.append("")
    if upcoming:
        L.append("| 항공사 | 특가 | 판매 시작 | 판매 종료 | 탑승 기간 | 노선 | 출처 |")
        L.append("|---|---|---|---|---|---|---|")
        for r in upcoming:
            until = (date.fromisoformat(r["sale_start"]) - today).days
            start = f"{r['sale_start']} (D-{until})" + (" 🔔 곧 시작" if until <= sc["soon_start_days"] else "")
            L.append(f"| {label(r['airline'])} | {r['name']} | {start} | {r['sale_end'] or '미상'} | "
                     f"{r['travel_start'] or '?'} ~ {r['travel_end'] or '?'} | {route_label(r['route_id'])} | "
                     f"[{'공식' if r['official'] else '기타'}]({r['source_url']}) |")
    else:
        L.append("발표된 예정 특가가 없습니다.")
    L.append("")

    preds = predictions(conn, today, sc["soon_start_days"])
    L.append(f"## {sc['soon_start_days']}일 이내 특가 가능성 (과거 이력 기반 예상 · 발표 아님)")
    L.append("")
    if preds:
        L.append("| 항공사 | 예상 | 근거(과거 특가) |")
        L.append("|---|---|---|")
        for p in preds:
            when = "예년 기준 지금이 특가 시기" if p["in_progress_season"] else f"{p['expected_from'].isoformat()} 전후"
            basis = "; ".join(f"[{b['name']} {b['sale_start'] or '?'}~{b['sale_end'] or '?'}]({b['source_url']})"
                              for b in p["basis"])
            L.append(f"| {label(p['airline'])} | {when} | {basis} |")
    else:
        L.append("과거 이력상 가까운 시기에 특가가 있던 항공사가 없습니다(이력이 쌓일수록 정확해집니다).")
    L.append("")

    ended = conn.execute("SELECT airline, sale_start, sale_end FROM sales WHERE status='ended'").fetchall()
    L.append("## 항공사별 과거 특가 시기")
    L.append("")
    if ended:
        by: dict[str, set] = {}
        for r in ended:
            by.setdefault(r["airline"], set()).add((r["sale_start"] or r["sale_end"])[:7])
        for code in sorted(by):
            L.append(f"- {label(code)}: {', '.join(sorted(by[code]))}")
    else:
        L.append("기록된 과거 특가가 없습니다.")
    L.append("")

    L.append("## 이번 실행에서 확인 못 한 것")
    L.append("")
    if not failures and not rejected:
        L.append("없음.")
    for f in failures:
        L.append(f"- 조사 실패: {f['target']} — {f['reason']}")
    for kind, ref, reason in rejected:
        L.append(f"- 저장 거절({kind}): {ref} — {reason}")
    L.append("")
    return "\n".join(L)


def ingest(conn: sqlite3.Connection, cfg: Config, log_dir: Path, now: datetime, fx_fetcher=None) -> dict:
    log_dir = Path(log_dir)
    if (log_dir / "summary.json").exists():
        raise SaleWatchError(f"이미 반영된 실행입니다: {log_dir.name} (중복 반영 방지)")
    rp = log_dir / "results.json"
    if not rp.exists():
        raise SaleWatchError(f"파일이 없습니다: {rp}")
    payload = json.loads(rp.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise SaleWatchError(f"results.json 최상위가 객체가 아님: {type(payload).__name__}")
    if payload.get("fares"):
        raise SaleWatchError("특가 확인 모드의 results.json 에는 fares 를 넣지 않습니다")
    rejected: list[tuple[str, str, str]] = []
    to_jpy, fx_notes = sales.make_converter(conn, cfg, now.date(), fx_fetcher)
    n_sales, n_rechecks = sales.apply_sales(conn, payload, sales.ALL_ROUTES, now, to_jpy,
                                            lambda k, r, why: rejected.append((k, r, why)))
    expired = expire.run(conn, cfg.settings["retention"], now.date(), now)
    failures = failures_of(payload, lambda k, r, why: rejected.append((k, r, why)))
    (log_dir / "report.md").write_text(build_report(conn, cfg, log_dir, failures, rejected, now), encoding="utf-8")
    summary = {"log_dir": log_dir.name, "mode": "sales", "ingested_at": iso_jst(now), "sales": n_sales,
               "rechecks": n_rechecks, "rejected": rejected, "failures": len(failures), "fx_notes": fx_notes,
               "expire": expired}
    (log_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary
