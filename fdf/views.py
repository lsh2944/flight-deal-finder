"""レポート表示用のデータ: 直行/韓国経由ごとの「入力日程 TOP N」「周辺日程の安い日」「出発×帰国の組み合わせ表」。

表示形式(Markdown/HTML)に依存しない計算だけをここに置く。
"""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

CATEGORIES = (("direct", "✅ 직항"), ("via", "🔁 한국 경유"))
DETAIL, CALENDAR = "확인", "달력"


@dataclass
class Cell:
    """組み合わせ表の1マス。kind=確認(詳細検索した総額) / 달력(カレンダー最安の合計、手荷物別の場合あり)。"""
    total: float
    airline: str
    kind: str
    link: str


def input_dates(log_dir: Path, route) -> dict:
    """利用者が入力した日程(柔軟日を含まない)。帰国日の入力があれば滞在泊数を固定する。"""
    try:
        params = json.loads((Path(log_dir) / "params.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        params = {}
    rb = params.get("return_date_base") if isinstance(params, dict) else None
    if route.trip != "round" or not isinstance(rb, str):
        rb = None
    nights = None
    if rb and route.depart_start == route.depart_end:
        nights = (date.fromisoformat(rb) - date.fromisoformat(route.depart_start)).days
    return {"depart_start": route.depart_start, "depart_end": route.depart_end, "nights": nights, "return_base": rb}


def cand_dates(c) -> tuple[str, str | None]:
    """候補の (出発日, 帰国日)。片道2枚の組み合わせは往路の出発日と復路の出発日。"""
    first = c.parts[0]
    if len(c.parts) == 2:
        return first["depart_date"], c.parts[1]["depart_date"]
    return first["depart_date"], first.get("return_date")


def category(c) -> str:
    return "direct" if c.direct else "via"


def _nights(d: str, r: str) -> int:
    return (date.fromisoformat(r) - date.fromisoformat(d)).days


def is_input(c, inp: dict, route) -> bool:
    d, r = cand_dates(c)
    if not inp["depart_start"] <= d <= inp["depart_end"]:
        return False
    if route.trip != "round":
        return True
    if r is None:
        return False
    if inp["return_base"]:
        return r == inp["return_base"]  # 帰国日を入力していればその日に戻る日程
    return route.stay_min_nights <= _nights(d, r) <= route.stay_max_nights


def link_of(r) -> str:
    """予約リンク: 日付入りの予約 URL があればそれ、なければ出典 URL。"""
    return r.get("booking_url") or r["source_url"]


def calendar_estimates(calendar: list[dict], route, cat: str) -> dict[tuple, Cell]:
    """同じ航空会社のカレンダー最安(往路+復路)を合計した概算。異なる航空会社は混ぜない(往復運賃の内訳は単独購入できないため)。

    カレンダーは大人 1 人分の価格なので、詳細確認の総額(大人 N 人分)と比べられるよう ×N する。"""
    by_air: dict[str, dict[str, dict]] = defaultdict(lambda: {"out": {}, "back": {}})
    lo = (date.fromisoformat(route.depart_start) - timedelta(days=route.flex_days)).isoformat()
    hi = (date.fromisoformat(route.depart_end) + timedelta(days=route.flex_days)).isoformat()
    for e in calendar:
        if e.get("price_jpy") is None or ("direct" if e["stops"] == 0 else "via") != cat:
            continue
        if e["direction"] == "out" and not lo <= e["date"] <= hi:
            continue  # 検索範囲外の出発日(カレンダー1か月分など)は混ぜない。帰国日は滞在泊数で絞る
        m = by_air[e["airline"]][e["direction"]]
        if e["date"] not in m or e["price_jpy"] < m[e["date"]][0]:
            m[e["date"]] = (e["price_jpy"], link_of(e))
    est: dict[tuple, Cell] = {}
    for air, m in by_air.items():
        if route.trip != "round":
            pairs = [((d, None), p, u) for d, (p, u) in m["out"].items()]
        else:
            pairs = [((d, r), po + pb, u) for d, (po, u) in m["out"].items() for r, (pb, _) in m["back"].items()
                     if route.stay_min_nights <= _nights(d, r) <= route.stay_max_nights]
        for key, total, url in pairs:
            total *= route.adults
            if key not in est or total < est[key].total:
                est[key] = Cell(total, air, CALENDAR, url)
    return est


def matrix(cands: list, estimates: dict[tuple, Cell]) -> dict[tuple, Cell]:
    """(出発日, 帰国日) → 最安。詳細検索した総額を優先し、ないマスだけカレンダー概算で埋める。"""
    cells: dict[tuple, Cell] = {}
    for c in cands:
        key = cand_dates(c)
        if key not in cells or c.total < cells[key].total:
            air = "+".join(dict.fromkeys(p["carriers"] for p in c.parts))
            cells[key] = Cell(c.total, air, DETAIL, link_of(c.parts[0]))
    for key, cell in estimates.items():
        cells.setdefault(key, cell)
    return cells


def build(passing: list, calendar: list[dict], route, log_dir: Path, top_n: int) -> dict:
    """区分ごとの表示データ。passing は総額順に並んだ条件内の候補。"""
    inp = input_dates(log_dir, route)
    out = {}
    for cat, label in CATEGORIES:
        if cat == "via" and route.max_stops == 0:
            continue
        cs = [c for c in passing if category(c) == cat]
        cells = matrix(cs, calendar_estimates(calendar, route, cat))
        by_dep: dict[str, tuple] = {}
        by_ret: dict[str, tuple] = {}
        for (d, r), cell in cells.items():
            if d not in by_dep or cell.total < by_dep[d][0].total:
                by_dep[d] = (cell, r)
            if r and (r not in by_ret or cell.total < by_ret[r][0].total):
                by_ret[r] = (cell, d)
        out[cat] = {
            "label": label,
            "input": inp,
            "top": [c for c in cs if is_input(c, inp, route)][:top_n],
            "cells": cells,
            "cheapest": sorted(cells.items(), key=lambda kv: kv[1].total)[:3],
            "by_depart": dict(sorted(by_dep.items())),
            "by_return": dict(sorted(by_ret.items())),
        }
    return out
