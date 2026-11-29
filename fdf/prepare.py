"""検索計画の生成。Claude はこの計画に沿って Web 検索する。"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta

from .config import Config, ROOT
from .validate import iso_jst


class PrepareError(Exception):
    pass


def sample_dates(start: date, end: date, flex_days: int, max_points: int = 6) -> list[str]:
    """期間内の代表日を均等に選ぶ(全日検索は量が多すぎるため)。各代表日の前後 flex_days も検索対象。"""
    span = (end - start).days
    if span < 0:
        raise PrepareError("depart_end 가 depart_start 보다 앞섭니다")
    step = max(1, span // max(1, max_points - 1), flex_days * 2 + 1)
    days = [start + timedelta(days=d) for d in range(0, span + 1, step)]
    if days[-1] != end and len(days) < max_points:
        days.append(end)
    return [d.isoformat() for d in days]


TERMS_RECHECK_DAYS = 180


def _terms_stale(checked: str | None, today: date) -> bool:
    """約款確認日が古い(または不明)なら再確認対象とする。"""
    if not checked:
        return True
    return (today - date.fromisoformat(checked)).days > TERMS_RECHECK_DAYS


def build_plan(conn: sqlite3.Connection, cfg: Config, route_id: str, now: datetime) -> dict:
    route = cfg.route(route_id)
    if not (route.depart_start and route.depart_end):
        raise PrepareError(
            f"routes.toml 의 '{route_id}' 에 depart_start / depart_end 가 비어 있습니다. 여행 시기를 먼저 정해 주세요.")
    start, end = date.fromisoformat(route.depart_start), date.fromisoformat(route.depart_end)
    today = now.date()
    if end < today:
        raise PrepareError(f"출발일 범위({start}~{end})가 이미 지났습니다. routes.toml 을 갱신해 주세요.")
    start = max(start, today)

    ret = cfg.settings["retention"]
    recheck_cut = iso_jst(now - timedelta(days=ret["sale_recheck_days"]))
    soon = (today + timedelta(days=2)).isoformat()
    active = [dict(r) for r in conn.execute(
        "SELECT sale_id, airline, name, market, sale_start, sale_end, source_url, verified_at, status FROM sales "
        "WHERE route_id=? AND status != 'ended' ORDER BY sale_end", (route_id,))]
    for s in active:
        s["needs_recheck"] = s["verified_at"] < recheck_cut or (s["sale_end"] is not None and s["sale_end"] <= soon)
    history_count = conn.execute(
        "SELECT airline, COUNT(*) AS n FROM sales WHERE route_id=? AND status='ended' GROUP BY airline", (route_id,)).fetchall()
    sources = [dict(r) for r in conn.execute("SELECT url, airline, market, kind, last_ok_at FROM sources ORDER BY airline")]
    airlines = cfg.airlines_for(route_id)
    if route.max_stops == 0:
        airlines = [a for a in airlines if a.get("role") != "via_kr"]

    return {
        "route": route_id,
        "name": route.name,
        "conditions": {
            "origin": route.origin, "destination": route.destination, "trip": route.trip,
            "depart_range": [start.isoformat(), end.isoformat()],
            "stay_nights": [route.stay_min_nights, route.stay_max_nights] if route.trip == "round" else None,
            "flex_days": route.flex_days, "max_stops": route.max_stops, "allowed_via": route.allowed_via,
            "allow_self_transfer": route.allow_self_transfer, "min_connection_min": route.min_connection_min,
            "max_layover_hours": route.max_layover_hours, "baggage_kg": route.baggage_kg,
            "target_price_jpy": route.target_price_jpy, "markets": route.markets,
        },
        "sample_depart_dates": sample_dates(start, end, route.flex_days),
        "airlines": [{k: a.get(k) for k in ("code", "name", "type", "role", "note", "browser_access") if a.get(k)}
                     for a in airlines],
        # 約款上問題のない航空会社だけをブラウザでの日付検索対象にする
        "browser_targets": [
            {"code": a["code"], "name": a["name"], "role": a.get("role"), "terms_url": a.get("terms_url"),
             "terms_checked": a.get("terms_checked"),
             "terms_recheck": _terms_stale(a.get("terms_checked"), today)}
            for a in airlines if a.get("browser_access") == "allowed"
        ],
        "known_sales": active,
        "sale_history_counts": {r["airline"]: r["n"] for r in history_count},
        "known_sources": sources,
        "run_id": f"{route_id}-{now.strftime('%Y%m%d%H%M%S')}",
        "inbox_file": str(ROOT / "data" / "inbox" / f"{route_id}-{now.strftime('%Y%m%d%H%M%S')}.json"),
        "now": iso_jst(now),
    }
