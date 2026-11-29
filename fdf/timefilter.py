"""出発・到着の時間帯条件の判定。データは全件保存し、レポート作成時に絞り込む。"""
from __future__ import annotations

import json
import re

PASS, FAIL, UNKNOWN = "pass", "fail", "unknown"
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

WINDOW_KEYS = {
    ("out", "depart"): "out_depart_window",
    ("out", "arrive"): "out_arrive_window",
    ("back", "depart"): "back_depart_window",
    ("back", "arrive"): "back_arrive_window",
}
LABEL = {("out", "depart"): "가는 편 출발", ("out", "arrive"): "가는 편 도착",
         ("back", "depart"): "오는 편 출발", ("back", "arrive"): "오는 편 도착"}


def _minutes(hhmm: str, field: str) -> int:
    m = _HHMM.match(hhmm or "")
    if not m:
        raise ValueError(f"{field}: 시각은 'HH:MM' 형식이어야 합니다 ({hhmm!r})")
    return int(m.group(1)) * 60 + int(m.group(2))


def parse_window(window, field: str) -> tuple[int, int]:
    if not isinstance(window, (list, tuple)) or len(window) != 2:
        raise ValueError(f"{field}: [\"HH:MM\", \"HH:MM\"] 형식이어야 합니다 ({window!r})")
    return _minutes(window[0], field), _minutes(window[1], field)


def is_active(window) -> bool:
    """終日(00:00~23:59)なら条件なしとみなす。"""
    start, end = parse_window(window, "window")
    return not (start == 0 and end == 23 * 60 + 59)


def in_window(minutes: int, window) -> bool:
    start, end = parse_window(window, "window")
    if start <= end:
        return start <= minutes <= end
    return minutes >= start or minutes <= end  # 日付をまたぐ帯


def split_legs(segments: list[dict], trip: str, direction: str, destination: list[str]) -> dict[str, list[dict]]:
    """保存済みの区間リストを往路・復路に分ける(往復は目的地到着までが往路)。"""
    if trip == "one-way":
        return {direction: segments}
    for i, s in enumerate(segments):
        if s.get("to") in destination:
            return {"out": segments[: i + 1], "back": segments[i + 1:]}
    return {"out": segments, "back": []}


def _clock(value: str | None) -> int | None:
    if not value or "T" not in value:
        return None
    hhmm = value.split("T", 1)[1][:5]
    return _minutes(hhmm, "segment") if _HHMM.match(hhmm) else None


def leg_times(leg: list[dict]) -> tuple[str | None, str | None]:
    """区間の最初の出発時刻と最後の到着時刻(ISO 文字列)を返す。"""
    if not leg:
        return None, None
    return leg[0].get("depart"), leg[-1].get("arrive")


def fare_status(row, route) -> tuple[str, list[str]]:
    """運賃1件が時間帯条件を満たすか: pass / fail / unknown と理由。"""
    segments = json.loads(row["segments_json"])
    legs = split_legs(segments, row["trip"], row["direction"], route.destination)
    status, notes = PASS, []
    for (leg_name, kind), key in WINDOW_KEYS.items():
        window = getattr(route, key)
        if leg_name not in legs or not is_active(window):
            continue
        dep, arr = leg_times(legs[leg_name])
        minutes = _clock(dep if kind == "depart" else arr)
        if minutes is None:
            if status == PASS:
                status = UNKNOWN
            notes.append(f"{LABEL[(leg_name, kind)]} 시각 미확인")
        elif not in_window(minutes, window):
            status = FAIL
            notes.append(f"{LABEL[(leg_name, kind)]} 조건({window[0]}~{window[1]}) 밖")
    return status, notes


def combine(statuses: list[str]) -> str:
    if FAIL in statuses:
        return FAIL
    if UNKNOWN in statuses:
        return UNKNOWN
    return PASS
