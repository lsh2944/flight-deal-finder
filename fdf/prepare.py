"""検索計画の生成と search_log フォルダの作成。Claude はこの計画に沿って Web 検索する。"""
from __future__ import annotations

import json
import sqlite3
import tomllib
from datetime import date, datetime, timedelta
from pathlib import Path

from .config import ROOT, Config, make_route
from .validate import iso_jst

LOG_ROOT = ROOT / "search_log"
TERMS_RECHECK_DAYS = 180


class PrepareError(Exception):
    pass


def build_params(key: str, name: str, origin: list[str], destination: list[str], depart: str,
                 depart_end: str | None, return_date: str | None, one_way: bool, flex_days: int,
                 overrides: dict | None = None) -> dict:
    """実行時に聞いた条件を params にまとめる。往復の滞在泊数は 基準泊数 ± flex_days。"""
    params = {"key": key, "name": name, "origin": origin, "destination": destination,
              "depart_start": depart, "depart_end": depart_end or depart}
    params.update(overrides or {})
    flex = int(params.get("flex_days", flex_days))
    if one_way:
        params["trip"] = "one-way"
    else:
        if not return_date:
            raise PrepareError("왕복은 귀국일이 필요합니다(편도면 --one-way)")
        nights = (date.fromisoformat(return_date) - date.fromisoformat(params["depart_end"])).days
        if nights < 0:
            raise PrepareError("귀국일이 출발일보다 앞섭니다")
        params["trip"] = "round"
        params.setdefault("stay_min_nights", max(0, nights - flex))
        params.setdefault("stay_max_nights", nights + flex)
        params["return_date_base"] = return_date
    return params


def parse_overrides(items: list[str]) -> dict:
    """--set key=value(値は TOML 表記: 0, true, ["ICN"], "08:00" など)。"""
    out = {}
    for item in items or []:
        if "=" not in item:
            raise PrepareError(f"--set 은 key=value 형식이어야 합니다: {item!r}")
        k, v = item.split("=", 1)
        try:
            out[k.strip()] = tomllib.loads(f"v = {v.strip()}")["v"]
        except tomllib.TOMLDecodeError:
            raise PrepareError(f"--set 값 형식 오류: {item!r} (문자열은 따옴표로 감싸기)")
    return out


def sample_dates(start: date, end: date, flex_days: int, max_points: int = 6) -> list[str]:
    """期間内の代表日を均等に選ぶ(全日検索は量が多すぎるため)。各代表日の前後 flex_days も検索対象。"""
    span = (end - start).days
    step = max(1, span // max(1, max_points - 1), flex_days * 2 + 1)
    days = [start + timedelta(days=d) for d in range(0, span + 1, step)]
    if days[-1] != end and len(days) < max_points:
        days.append(end)
    return [d.isoformat() for d in days]


def _terms_stale(checked: str | None, today: date) -> bool:
    if not checked:
        return True
    return (today - date.fromisoformat(checked)).days > TERMS_RECHECK_DAYS


def build_plan(conn: sqlite3.Connection, cfg: Config, params: dict, now: datetime,
               log_root: Path | None = None) -> dict:
    log_root = log_root or LOG_ROOT
    base_return = params.pop("return_date_base", None)
    route = make_route(cfg, params)
    today = now.date()
    start, end = date.fromisoformat(route.depart_start), date.fromisoformat(route.depart_end)
    if end < today:
        raise PrepareError(f"출발일({route.depart_end})이 이미 지났습니다")
    start = max(start, today)

    ret = cfg.settings["retention"]
    recheck_cut = iso_jst(now - timedelta(days=ret["sale_recheck_days"]))
    soon = (today + timedelta(days=2)).isoformat()
    active = [dict(r) for r in conn.execute(
        "SELECT sale_id, route_id, airline, name, market, sale_start, sale_end, source_url, verified_at, status FROM sales "
        "WHERE route_id IN (?, '*') AND status != 'ended' ORDER BY sale_end", (route.key,))]
    for s in active:
        s["needs_recheck"] = s["verified_at"] < recheck_cut or (s["sale_end"] is not None and s["sale_end"] <= soon)
    history = conn.execute(
        "SELECT airline, COUNT(*) AS n FROM sales WHERE route_id IN (?, '*') AND status='ended' GROUP BY airline",
        (route.key,)).fetchall()
    sources = [dict(r) for r in conn.execute("SELECT url, airline, market, kind, last_ok_at FROM sources ORDER BY airline")]
    airlines = cfg.airlines_for(route.key)
    if route.max_stops == 0:
        airlines = [a for a in airlines if a.get("role") != "via_kr"]

    log_dir = log_root / f"{now.strftime('%Y%m%d-%H%M%S')}_{route.key}"
    log_dir.mkdir(parents=True, exist_ok=False)
    saved = route.to_dict()
    if base_return:
        saved["return_date_base"] = base_return
    (log_dir / "params.json").write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "key": route.key,
        "name": route.name,
        "conditions": route.to_dict(),
        "return_date_base": base_return,
        "sample_depart_dates": sample_dates(start, end, route.flex_days),
        "airlines": [{k: a.get(k) for k in ("code", "name", "type", "role", "note", "browser_access") if a.get(k)}
                     for a in airlines],
        "airlines_missing": not airlines,
        # 約款上問題のない航空会社だけをブラウザでの日付検索対象にする
        "browser_targets": [
            {"code": a["code"], "name": a["name"], "role": a.get("role"), "terms_url": a.get("terms_url"),
             "terms_checked": a.get("terms_checked"), "terms_recheck": _terms_stale(a.get("terms_checked"), today)}
            for a in airlines if a.get("browser_access") == "allowed"
        ],
        "known_sales": active,
        "sale_history_counts": {r["airline"]: r["n"] for r in history},
        "known_sources": sources,
        "log_dir": str(log_dir),
        "results_file": str(log_dir / "results.json"),
        "now": iso_jst(now),
    }
