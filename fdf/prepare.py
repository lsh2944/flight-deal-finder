"""検索計画の生成と search_log フォルダの作成。Claude はこの計画に沿って Web 検索する。"""
from __future__ import annotations

import json
import re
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


def parse_adults(value) -> int:
    """大人の人数(1 以上の整数)。CLI の文字列も受け付け、それ以外は理由付きで止める。"""
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise PrepareError(f"성인 인원은 1 이상의 정수여야 합니다: {value!r}")
    return value


def build_params(key: str, name: str, origin: list[str], destination: list[str], depart: str,
                 depart_end: str | None, return_date: str | None, one_way: bool, flex_days: int,
                 overrides: dict | None = None, adults=1) -> dict:
    """実行時に聞いた条件を params にまとめる。往復の滞在泊数は 基準泊数 ± flex_days。"""
    params = {"key": key, "name": name, "origin": origin, "destination": destination,
              "depart_start": depart, "depart_end": depart_end or depart, "adults": adults}
    params.update(overrides or {})
    # --set adults=N で上書きされても同じ基準で検証する
    params["adults"] = parse_adults(params["adults"])
    flex = int(params.get("flex_days", flex_days))
    if one_way:
        params["trip"] = "one-way"
    else:
        if not return_date:
            raise PrepareError("왕복은 귀국일이 필요합니다(편도면 --one-way)")
        ret = date.fromisoformat(return_date)
        nights = (ret - date.fromisoformat(params["depart_end"])).days
        if nights < 0:
            raise PrepareError("귀국일이 출발일보다 앞섭니다")
        # 出発日が範囲なら、最初の出発日から入力帰国日までの泊数も含める(以前は最後の出発日だけ基準で早い出発が拒否された)
        longest = (ret - date.fromisoformat(params["depart_start"])).days
        params["trip"] = "round"
        params.setdefault("stay_min_nights", max(0, nights - flex))
        params.setdefault("stay_max_nights", longest + flex)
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
    # 切り上げで間隔を決め、代表日が max_points を超えないようにする(切り捨てだと短い期間で全日になる)
    step = max(1, -(-span // max(1, max_points - 1)), flex_days * 2 + 1)
    days = [start + timedelta(days=d) for d in range(0, span + 1, step)]
    if days[-1] != end and len(days) < max_points:
        days.append(end)
    return [d.isoformat() for d in days]


def last_carrier_check(log_root: Path, key: str) -> tuple[str, str] | None:
    """同じ路線キーで運航航空会社をウェブ検索で確認した最新の実行 (確認日時, フォルダ名)。search_log の summary から求める。"""
    best = None
    if not log_root.exists():
        return None
    for d in log_root.iterdir():
        sp = d / "summary.json"
        if not sp.is_file():
            continue
        try:
            s = json.loads(sp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        at = s.get("carriers_checked_at") if isinstance(s, dict) else None
        if isinstance(at, str) and s.get("key") == key and (best is None or at > best[0]):
            best = (at, d.name)
    return best


def carrier_check_plan(log_root: Path, key: str, today: date, max_age_days: int, airlines_missing: bool) -> dict:
    """運航航空会社の再確認が必要か。航空会社の就航・撤退は月単位では稀なので、同じ路線で max_age_days 以内の確認は再利用する。"""
    last = last_carrier_check(log_root, key)
    last_date = date.fromisoformat(last[0][:10]) if last else None
    needed = airlines_missing or last_date is None or (today - last_date).days > max_age_days
    return {"needed": needed, "last_checked": last_date.isoformat() if last_date else None,
            "last_log": last[1] if last else None, "max_age_days": max_age_days}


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

    carrier_check = carrier_check_plan(log_root, route.key, today, cfg.settings["search"]["carrier_recheck_days"],
                                       not airlines)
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
        "carrier_check": carrier_check,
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
