"""Markdown レポートの生成。"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from . import html_report, hub
from . import timefilter as tf
from . import views as vw
from .config import Config
from .validate import CONFIDENCE_ORDER

MARKET_LABEL = {"JP": "일본 사이트", "KR": "한국 사이트", "TH": "태국 사이트", "OTHER": "기타"}


def yen(v) -> str:
    return "-" if v is None else f"¥{int(round(v)):,}"


CONF_LABEL = {"final": "최종 확인", "page": "검색 화면", "snippet": "검색 요약"}


def per_person(total, adults: int) -> str:
    """大人 2 人以上なら総額に 1 人あたり(総額÷人数)を添える。1 人なら何も付けない。"""
    if adults <= 1 or total is None:
        return ""
    return f" (1인 {yen(total / adults)})"


def _money(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (int, float)):
        return "무료" if v == 0 else f"¥{int(v):,}"
    return str(v)


def baggage_text(r) -> str:
    """手荷物を「含む/含まない」ではなく許容量で表示する(例: 위탁 23kg×2 · 기내 7kg)。"""
    a = r.get("baggage_allowance") if isinstance(r, dict) else None
    parts = []
    if a:
        pcs, kg = a.get("checked_pieces"), a.get("checked_kg")
        if (pcs or 0) > 0 or (kg or 0) > 0:
            parts.append("위탁 " + (f"{kg:g}kg" if kg else "용량 미확인") + (f"×{pcs}" if pcs and pcs > 1 else ""))
        elif pcs == 0 or kg == 0:
            parts.append("위탁 없음")
        if a.get("carry_on_kg"):
            parts.append(f"기내 {a['carry_on_kg']:g}kg")
    elif r["baggage_included"] == 1:
        parts.append("위탁 포함(허용량 미확인)")
    elif r["baggage_included"] == 0:
        parts.append("위탁 없음" + (f"(추가 {_money(r['baggage_fee_jpy'])})" if r.get("baggage_fee_jpy") else ""))
    return " · ".join(parts) or "수하물 미확인"


def tickets(r) -> list:
    """運賃行を構成する航空券。直接乗り継ぎの合成片道(hub_parts)は区間航空券 2 枚、それ以外はその行 1 枚。"""
    return r.get("hub_parts") or [r]


def cand_tickets(c) -> list:
    """候補を構成する航空券(リンク・元通貨・条件は 1 枚ごとに出す)。"""
    return [t for p in c.parts for t in tickets(p)]


def flights_text(r) -> str:
    """便の表示(航空会社 便名)。合成片道は航空券ごとに「 + 」でつなぐ。"""
    return " + ".join(f"{t['carriers']} {t['flight_nos'] or ''}".strip() for t in tickets(r))


def currency_notes(r) -> list[str]:
    """円以外で表示された価格の元の金額(航空券ごと)。"""
    return [f"{t['price']:,.0f} {t['currency']} 표시" for t in tickets(r) if t["currency"] != "JPY"]


def conditions_text(r) -> str:
    """確認段階・運賃種別・手荷物許容量・変更/払戻条件を1つにまとめる。合成片道は航空券ごと(「 + 」区切り)。"""
    if r.get("hub_parts"):
        return " + ".join(conditions_text(t) for t in r["hub_parts"])
    items = [CONF_LABEL.get(r["confidence"], r["confidence"])]
    if r.get("fare_brand"):
        items.append(r["fare_brand"])
    items.append(baggage_text(r))
    if r.get("change_fee") is not None:
        items.append(f"변경 {_money(r['change_fee'])}")
    if r.get("refund") is not None:
        items.append(f"환불 {_money(r['refund'])}")
    return " · ".join(items)


def _legs(r, route) -> dict[str, list[dict]]:
    """運賃1件の区間を往路・復路に分ける(空の区間は除く)。"""
    legs = tf.split_legs(json.loads(r["segments_json"]), r["trip"], r["direction"], route.destination)
    return {name: legs[name] for name in ("out", "back") if legs.get(name)}


def route_mark(r, route) -> str:
    """直行/乗り継ぎを一目で区別できる経路マーク。乗り継ぎは区間ごとの経由地、別発券は警告を付ける。"""
    if r.get("hub_parts"):
        return hub_mark(r)
    legs = _legs(r, route)
    vias = {name: [s["to"] for s in leg[:-1]] for name, leg in legs.items()}
    if not any(vias.values()):
        return "✅ 직항"
    same_via_both = all(vias.values()) and len({tuple(v) for v in vias.values()}) == 1
    if len(vias) == 1 or same_via_both:
        mark = f"🔁 환승({','.join(next(v for v in vias.values() if v))})"
    else:
        label = {"out": "가는 편", "back": "오는 편"}
        mark = "🔁 환승(" + " / ".join(f"{label[n]} {','.join(v) if v else '직항'}" for n, v in vias.items()) + ")"
    if r.get("self_transfer"):
        mark += " ⚠ 별도 발권"
    return mark


def hub_mark(r) -> str:
    """直接乗り継ぎの合成片道の経路マーク(例: 🔁 직접 환승(ICN) ⚠ 항공권 2장、空港移動は GMP→ICN)。"""
    h = r["hub_transfer"]
    where = h["from"] if h["from"] == h["to"] else f"{h['from']}→{h['to']}"
    inner = [s["to"] for t in r["hub_parts"] for s in json.loads(t["segments_json"])[:-1]]
    return (f"🔁 직접 환승({where})" + (f" · 환승({','.join(inner)})" if inner else "")
            + f" ⚠ 항공권 {len(r['hub_parts'])}장")


def hub_date_note(r) -> str:
    """直接乗り継ぎで 2 枚目が翌日出発(韓国で 1 泊)なら日付欄に添える注記(Markdown/HTML 共通)。"""
    d = hub.second_date(r) if r.get("hub_parts") else None
    return f" (2구간 {d[5:]} 출발)" if d else ""


def _minutes_text(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    return (f"{h}시간" if h else "") + (f"{m}분" if m or not h else "")


def _wait(arrive: str | None, depart: str | None) -> str:
    """同じ空港での乗り継ぎ待ち時間(両方とも現地時刻)。分からなければ「미확인」。"""
    try:
        minutes = int((datetime.fromisoformat(depart) - datetime.fromisoformat(arrive)).total_seconds() // 60)
    except (TypeError, ValueError):
        return "미확인"
    if minutes < 0:
        return "미확인"
    return _minutes_text(minutes)


def _segment_text(s) -> str:
    if not s.get("depart") and not s.get("arrive"):
        return f"{s['from']}→{s['to']} 시각 미확인"
    return f"{s['from']} {_hm(s.get('depart'))}→{s['to']} {_hm(s.get('arrive'))}"


def _fare_line(r, route) -> str:
    warns = json.loads(r["warnings"] or "[]")
    route_desc = route_mark(r, route)
    dates = r["depart_date"] + (f" ~ {r['return_date']}" if r["return_date"] else "") + hub_date_note(r)
    if r["trip"] == "one-way":
        dates += " (편도·" + ("가는 편" if r["direction"] == "out" else "오는 편") + ")"
    if r.get("hub_parts"):
        orig = "".join(f" ({t['price']:,.0f} {t['currency']})" for t in r["hub_parts"] if t["currency"] != "JPY")
        flights = flights_text(r)
        source = " + ".join(f"{MARKET_LABEL.get(t['market'], t['market'])} · [{t['site']}]({t['source_url']})"
                            for t in r["hub_parts"])
    else:
        orig = "" if r["currency"] == "JPY" else f" ({r['price']:,.0f} {r['currency']})"
        flights = f"{r['carriers']} {r['flight_nos'] or ''}"
        source = f"{MARKET_LABEL.get(r['market'], r['market'])} · [{r['site']}]({r['source_url']})"
    return (f"| {yen(r['total_jpy'])} | {yen(r['price_jpy'])}{orig} | {flights} | "
            f"{route_desc} | {dates} | {source} | "
            f"{conditions_text(r)} | {'; '.join(warns)} |")


FARE_HEADER = ("| 총액(수하물 포함) | 운임 | 항공편 | 경로 | 날짜 | 출처 | 조건 | 주의 |\n"
               "|---|---|---|---|---|---|---|---|")

CAND_HEADER = ("| 순위 | 총액(수하물 포함) | 구성 | 항공편 | 경로 | 일정(현지 시각) | 조건 | 링크 | 주의 |\n"
               "|---|---|---|---|---|---|---|---|---|")


@dataclass
class Candidate:
    """実際に購入できる単位の旅程(往復1枚、または往路片道+復路片道)。"""
    total: float
    parts: list
    kind: str
    status: str
    notes: list[str] = field(default_factory=list)

    @property
    def final(self) -> bool:
        return all(p["confidence"] == "final" for p in self.parts)


def sort_key(c: Candidate):
    # 同額なら最終確認済みを上に
    return (c.total, not c.final)


def direction_top_n(rep: dict) -> int:
    """方向別(②往路・③復路)TOP の件数。設定がなければ 10。"""
    return rep.get("direction_top_n", 10)


def rank(fares: list[dict], route) -> list[Candidate]:
    """時間帯条件を満たす購入単位の候補を総額順に並べる(preview とレポートで同じ計算)。"""
    cands = build_candidates([r for r in fares if r["total_jpy"] is not None], route)
    return sorted([c for c in cands if c.status == tf.PASS], key=sort_key)


def kind_label(c: Candidate) -> str:
    """構成の表示。航空券が 2 枚以上(片道 2 枚・直接乗り継ぎの区間航空券)なら変更・払戻・手荷物が別々になることを示す。"""
    n = len(cand_tickets(c))
    return c.kind + (f" {vw.tickets_mark(n)}" if n >= 2 else "")


def describe(rank_no: int, c: Candidate, route) -> dict:
    return {
        "rank": rank_no, "total_jpy": c.total, "kind": kind_label(c), "final": c.final,
        "flights": " + ".join(flights_text(p) for p in c.parts),
        "path": " + ".join(route_mark(p, route) for p in c.parts),
        "schedule": " / ".join(_schedule(p, route) for p in c.parts),
        "conditions": " / ".join(conditions_text(p) for p in c.parts),
        "sources": [t["source_url"] for t in cand_tickets(c)],
    }


def describe_row(rank_no: int, row: dict, route) -> dict:
    """方向別 TOP の 1 行(preview 用)。カレンダー行(≈)は 1 人分 × 人数の総額。"""
    c = direction_cells(row, route)
    out = {"rank": rank_no, "kind": "달력" if row["kind"] == vw.CALENDAR else "상세", "date": row["date"],
           "total_jpy": row["total"], "final": row["final"], "flights": c["flights"], "times": c["times"],
           "path": c["path"], "conditions": c["conditions"], "link": c["link"][1]}
    if len(c["links"]) > 1:
        out["links"] = [u for _, u in c["links"]]  # 直接乗り継ぎは航空券ごとの予約リンク
    if row["notes"]:
        out["notes"] = row["notes"]
    return out


def build_candidates(priced: list, route) -> list[Candidate]:
    status = {r["id"]: tf.fare_status(r, route) for r in priced}
    cands: list[Candidate] = []
    for r in priced:
        if r["trip"] == route.trip:
            st, notes = status[r["id"]]
            cands.append(Candidate(r["total_jpy"], [r], "왕복" if r["trip"] == "round" else "편도", st, notes))
    if route.trip == "round":
        outs = [r for r in priced if r["trip"] == "one-way" and r["direction"] == "out"]
        backs = [r for r in priced if r["trip"] == "one-way" and r["direction"] == "back"]
        for o in outs:
            for b in backs:
                nights = (date.fromisoformat(b["depart_date"]) - date.fromisoformat(o["depart_date"])).days
                if not route.stay_min_nights <= nights <= route.stay_max_nights:
                    continue
                st = tf.combine([status[o["id"]][0], status[b["id"]][0]])
                cands.append(Candidate(o["total_jpy"] + b["total_jpy"], [o, b], "편도+편도", st,
                                       status[o["id"]][1] + status[b["id"]][1]))
    return cands


def _hm(value: str | None) -> str:
    return value.split("T", 1)[1][:5] if value and "T" in value else "?"


def _schedule(r, route) -> str:
    """直行は出発→到着、乗り継ぎは区間ごとの時刻と経由地での待ち時間を並べる。"""
    if r.get("hub_parts"):
        return f"{'가는 편' if r['direction'] == 'out' else '오는 편'} {r['depart_date'][5:]} {_hub_text(r)}"
    out = []
    dates = {"out": r["depart_date"], "back": r["return_date"] if r["trip"] == "round" else r["depart_date"]}
    for name, leg in _legs(r, route).items():
        label = "가는 편" if name == "out" else "오는 편"
        out.append(f"{label} {dates[name][5:]} {_leg_text(leg)}")
    return " / ".join(out)


def _leg_text(leg: list[dict]) -> str:
    """片道分の時刻。直行は 出発→到着、乗り継ぎは区間ごとの時刻と経由地での待ち時間。"""
    if len(leg) == 1:
        dep, arr = tf.leg_times(leg)
        return f"{_hm(dep)}→{_hm(arr)}"
    parts = [_segment_text(leg[0])]
    for a, b in zip(leg, leg[1:]):
        parts.append(f"{a['to']} 대기 {_wait(a.get('arrive'), b.get('depart'))}")
        parts.append(_segment_text(b))
    return " · ".join(parts)


def _hub_text(r) -> str:
    """直接乗り継ぎの合成片道の時刻: 区間ごとの時刻と、乗り継ぎ空港での待ち時間(空港移動は「GMP→ICN 공항 이동」)。"""
    parts, prev = [], None
    for k, t in enumerate(r["hub_parts"]):
        for i, s in enumerate(json.loads(t["segments_json"])):
            if prev is not None:
                if k > 0 and i == 0:
                    h = r["hub_transfer"]
                    where = h["from"] if h["from"] == h["to"] else f"{h['from']}→{h['to']} 공항 이동"
                    parts.append(f"{where} 직접 환승 대기 {_minutes_text(h['minutes'])}")
                else:
                    parts.append(f"{prev['to']} 대기 {_wait(prev.get('arrive'), s.get('depart'))}")
            # 2 枚目が 1 枚目と違う日に出発する(韓国で 1 泊)ときは、その日付を明示する
            day = hub.second_date(r) if k > 0 and i == 0 else None
            parts.append((f"{day[5:]} " if day else "") + _segment_text(s))
            prev = s
    return " · ".join(parts)


def _cand_line(rank: int, c: Candidate, route) -> str:
    flights = " + ".join(flights_text(p) for p in c.parts)
    paths = " + ".join(route_mark(p, route) for p in c.parts)
    sched = " / ".join(_schedule(p, route) for p in c.parts)
    links = " + ".join(f"[{t['site']}]({vw.link_of(t)})" for t in cand_tickets(c))
    warns = _warnings_of(c)
    cond = " / ".join(conditions_text(p) for p in c.parts)
    return f"| {rank} | {yen(c.total)}{per_person(c.total, route.adults)} | {kind_label(c)} | {flights} | {paths} | {sched} | {cond} | {links} | {'; '.join(warns)} |"


_STAMP = re.compile(r"^(\d{8}-\d{6})(?:_|$)")


def _run_stamp(name: str) -> str | None:
    """search_log のフォルダ名先頭の実行開始時刻(YYYYMMDD-HHMMSS)。読めなければ None。"""
    m = _STAMP.match(name)
    return m.group(1) if m else None


def previous_best(log_root: Path, current_dir: Path, route) -> tuple[float, str] | None:
    """同じ条件(路線キー・出発日・旅程種別・滞在泊数・大人の人数)で過去に検索した実行の最安総額。

    総額は人数分の合計なので人数が違う実行とは比べない(人数の無い旧 summary は 1 人)。
    「以前」はフォルダ名先頭の実行開始時刻(YYYYMMDD-HHMMSS)が今回より前の実行だけ(後の実行で再生成しても混ざらない)。
    時刻が読めないフォルダ名どうしは前後が分からないので比べない。"""
    best = None
    if not log_root.exists():
        return None
    now_key = _run_stamp(current_dir.name)
    for d in log_root.iterdir():
        sp = d / "summary.json"
        if d == current_dir or not sp.exists():
            continue
        stamp = _run_stamp(d.name)
        if now_key is None or stamp is None or stamp >= now_key:
            continue
        s = json.loads(sp.read_text(encoding="utf-8"))
        same = (s.get("key") == route.key and s.get("depart_start") == route.depart_start
                and s.get("depart_end") == route.depart_end and s.get("trip") == route.trip
                and s.get("stay_nights") == [route.stay_min_nights, route.stay_max_nights]
                and s.get("adults", 1) == route.adults)
        if same and s.get("best_total_jpy") is not None and (best is None or s["best_total_jpy"] < best[0]):
            best = (s["best_total_jpy"], d.name[:8])
    return best


def input_label(inp: dict, route) -> str:
    dep = inp["depart_start"] + (f"~{inp['depart_end']}" if inp["depart_end"] != inp["depart_start"] else "")
    if route.trip != "round":
        return f"{dep} 출발 (편도)"
    if inp["return_base"]:
        return f"{dep} 출발 · {inp['return_base']} 귀국" + (f" ({inp['nights']}박)" if inp["nights"] is not None else "")
    return f"{dep} 출발 · 체류 {route.stay_min_nights}~{route.stay_max_nights}박"


def calendar_note(adults: int) -> str:
    """カレンダー概算(≈)は 1 人分の価格 × 人数であることの注記。"""
    return f" × 성인 {adults}명" if adults > 1 else ""


def combo_title(route, top_n: int) -> str:
    return f"① 추천 조합 TOP {top_n}" if route.trip == "round" else f"① 추천 TOP {top_n} (편도)"


DIRECTION_TITLE = {"out": "② 출국 편도", "back": "③ 귀국 편도"}
DIRECTION_LABEL = {"out": "출국", "back": "귀국"}


def direction_title(direction: str, n: int) -> str:
    return f"{DIRECTION_TITLE[direction]} TOP {n} (입력 날짜)"


def window_label(win: tuple[str, str]) -> str:
    return win[0] if win[0] == win[1] else f"{win[0]}~{win[1]}"


def _neighbor_leg(fare: dict, leg: list[dict], day: str, price: float | None = None) -> str:
    """④の片方向の便名・経路・現地時刻。往復運賃でも方向別の区間だけを表示する。"""
    flights = " + ".join(s.get("flight_no") or f"{s['carrier']} 편명 미확인" for s in leg)
    if fare.get("hub_parts"):
        path, times = hub_mark(fare), _hub_text(fare)
    else:
        # ①と同じく経由空港を付ける(この方向の区間だけで判定)
        vias = [s["to"] for s in leg[:-1]]
        path = f"🔁 환승({','.join(vias)})" if vias else "✅ 직항"
        if fare.get("self_transfer"):
            path += " ⚠ 별도 발권"
        times = _segment_text(leg[0]) if len(leg) == 1 else _leg_text(leg)
    arrival = leg[-1].get("arrive")
    arrival_day = f" · {arrival[5:10]} 도착" if arrival and arrival[:10] != day else ""
    total = f" · {yen(price)}" if price is not None else ""
    return f"{day[5:]} · {flights} · {path} · {times.replace('?', '미확인')}{arrival_day}{total}"


def _neighbor_calendar_leg(part: dict) -> str:
    basis = "달력" if part["basis"] == vw.ONE_WAY else "달력·왕복 내역"
    path = "✅ 직항" if part["stops"] == 0 else "🔁 경유(경유지 미확인)"
    return (f"{part['date'][5:]} · {part['airline']} {basis} · {path} · 편명·시각 미확인"
            f" · ≈{yen(part['total'])}")


def _neighbor_row(rank_no: int, e: dict, base: float | None, route) -> dict:
    """④の表の表示データ。混合候補は方向ごとに詳細とカレンダーを使い分ける。"""
    days = {"out": e["depart"], "back": e["ret"]}
    legs = {direction: f"{day[5:]} · 편명·시각 미확인" for direction, day in days.items() if day}
    estimated = e["kind"] == vw.CALENDAR
    if estimated:
        status = "≈ 추정"
        kind = "왕복 내역" if e["ret"] else "편도"
        if e["two_tickets"]:
            kind = f"편도+편도 {vw.tickets_mark(e['tickets'])}"
        for part in e["parts"]:
            direction = part["direction"]
            if part["kind"] == vw.CALENDAR:
                legs[direction] = _neighbor_calendar_leg(part)
            else:
                fare = part["fare"]
                legs[direction] = _neighbor_leg(fare, _legs(fare, route)[direction], part["date"], part["total"])
    else:
        cand = e["cand"]
        conf = min((p["confidence"] for p in cand.parts), key=lambda x: CONFIDENCE_ORDER.get(x, -1))
        status = f"● 확정 · {CONF_LABEL.get(conf, conf)}"
        kind = kind_label(cand)
        for fare in cand.parts:
            price = fare["total_jpy"] if len(cand.parts) > 1 else None
            for direction, leg in _legs(fare, route).items():
                legs[direction] = _neighbor_leg(fare, leg, days[direction], price)

    diff = "입력 날짜" if e["input"] else "—"
    if base is not None:
        delta = e["total"] - base
        diff = f"{'+' if delta > 0 else '−'}{yen(abs(delta))}" if delta else yen(0)
        if e["input"]:
            diff = f"입력 날짜 · {diff}" if delta else "입력 날짜 · 기준"
    total = ("≈" if estimated else "") + yen(e["total"]) + per_person(e["total"], route.adults)
    directions = [legs["out"]]
    if route.trip == "round":
        directions.append(legs["back"])
        kind = f"{vw._nights(e['depart'], e['ret'])}박 · {kind}"
    return {"cells": [str(rank_no), status, *directions, total, diff, kind],
            "links": _neighbor_links(e), "estimated": estimated}


def _neighbor_links(e: dict) -> list[tuple[str, str]]:
    """④の予約・出典リンク(ラベル, URL)。直接乗り継ぎは航空券ごと。"""
    if e["kind"] == vw.DETAIL:
        return [(f"{t['site']} 예약", vw.link_of(t)) for t in cand_tickets(e["cand"])]
    out = []
    for p in e["parts"]:
        if p["kind"] == vw.DETAIL and p["fare"].get("hub_parts"):
            out += [(f"{t['site']} 예약", vw.link_of(t)) for t in p["fare"]["hub_parts"]]
        else:
            out.append((f"{p['airline']} {'달력' if p['kind'] == vw.CALENDAR else '예약'}", p["link"]))
    return out


def neighbor_title(route, n: int) -> str:
    head = f"④ 주변 날짜 포함 최저 조합 TOP {n}" if route.trip == "round" else f"④ 주변 날짜 포함 최저 TOP {n} (편도)"
    return f"{head} (±{route.flex_days}일)"


def neighbor_range(views: dict, route) -> str:
    w = views["flex_windows"]
    text = f"대상: 출발 {window_label(w['out'])}"
    if route.trip == "round":
        text += f" · 귀국 {window_label(w['back'])} · 체류 {route.stay_min_nights}~{route.stay_max_nights}박"
    return text + " (입력 날짜 포함)"


NEIGHBOR_EMPTY = "확정 일정·달력 추정이 없습니다."


def neighbor_note(route) -> str:
    pair = ("편도 운임 달력은 다른 항공사와도 조합(항공권 2장), 왕복 검색 화면의 방향별 금액은 같은 항공사끼리만 조합. "
            if route.trip == "round" else "")
    return (f"● 확정 = 상세 확인한 총액(수하물 포함, 위 날짜 범위·시간 조건 안). "
            f"≈ 추정 = 달력 최저가로 만든 추정{calendar_note(route.adults)}(세금·수하물 제외일 수 있음, 편·시각 미확인). "
            f"날짜·구성(항공사)마다 최저 1건이고, 같은 날짜·같은 구성의 확정(시간 조건 밖 포함)이 있거나 "
            f"같은 항공사·날짜의 편도 상세가 있으면 ≈ 를 만들지 않습니다. {pair}총액 순(같으면 ● 먼저)이며, "
            f"≈ 만으로 채워지면 마지막 줄을 가장 싼 ● 로 바꿉니다.")


def by_date_title(route, n: int) -> str:
    return f"⑤ 날짜별 편도 TOP {n} (±{route.flex_days}일)"


def by_date_heading(b: dict) -> str:
    rows = b["rows"]
    if rows:
        cheapest = f" · 최저 {'≈' if rows[0]['kind'] == vw.CALENDAR else ''}{yen(rows[0]['total'])}"
    else:
        cheapest = " · 기록 없음"
    return f"{DIRECTION_LABEL[b['direction']]} {b['date'][5:]}{' (입력 날짜)' if b['input'] else ''}{cheapest}"


BY_DATE_EMPTY = "이 날짜의 편도 운임 기록이 없습니다."


def combo_desc(route) -> str:
    """①の説明(Markdown/HTML 共通)。"""
    if route.trip == "round":
        return "왕복 운임과 편도 2장(항공사 무관) 조합을 총액(수하물 포함) 순으로 섞었습니다. 상세 확인한 가격만 사용합니다."
    return "편도 운임을 총액(수하물 포함) 순으로 보여 줍니다. 상세 확인한 가격만 사용합니다."


COMBO_EMPTY = "입력 날짜에 총액 확인된 일정이 없습니다. 아래 편도 목록·주변 날짜와 '총액 비교 불가'를 참고하세요."


def direction_note(route) -> str:
    """②③⑤の注記(Markdown/HTML 共通)。"""
    return ("편도 상세 운임과 편도 운임 달력(≈, 같은 항공사·날짜의 상세가 없을 때만)을 총액 순으로 보여 줍니다. "
            "왕복 운임·왕복 검색 화면의 방향별 금액은 넣지 않습니다."
            + (f" ≈는 1인 달력 가격{calendar_note(route.adults)}." if route.adults > 1 else ""))


def _cal_conditions(leg: dict, adults: int) -> str:
    def flag(v, yes, no):
        return "미확인" if v is None else (yes if v else no)
    per = f" · 1인 {yen(leg['per_person'])} × {adults}명" if adults > 1 else ""
    return (f"≈ 달력 최저가{per} · 세금 {flag(leg['taxes_included'], '포함', '제외')} · "
            f"수하물 {flag(leg['bag_included'], '포함', '별도')}")


def direction_cells(row: dict, route) -> dict:
    """方向別 TOP の 1 行を表示用の文字列にする(Markdown/HTML 共通)。"""
    if row["kind"] == vw.CALENDAR:
        leg = row["cal"]
        return {"date": row["date"][5:], "flights": f"{leg['airline']} (달력)", "times": "시각 미확인",
                "path": "✅ 직항" if leg["stops"] == 0 else "🔁 경유(경유지 미확인)",
                "total": f"≈{yen(row['total'])}{per_person(row['total'], route.adults)}",
                "conditions": _cal_conditions(leg, route.adults), "link": ("달력", leg["link"]),
                "links": [("달력", leg["link"])],
                "warnings": ["편·시각·수하물 상세 미확인"] + row["notes"], "is_calendar": True}
    r = row["fare"]
    leg = next(iter(_legs(r, route).values()), [])
    if r.get("hub_parts"):
        times = _hub_text(r)
    else:
        times = _leg_text(leg) if any(s.get("depart") or s.get("arrive") for s in leg) else "시각 미확인"
    warns = json.loads(r["warnings"] or "[]") + currency_notes(r)
    links = [(t["site"], vw.link_of(t)) for t in tickets(r)]
    return {"date": row["date"][5:], "flights": flights_text(r), "times": times,
            "path": route_mark(r, route), "total": f"{yen(row['total'])}{per_person(row['total'], route.adults)}",
            "conditions": conditions_text(r), "link": links[0], "links": links,
            "warnings": warns + [n for n in row["notes"] if n not in warns], "is_calendar": False}


DIR_HEADER = ("| 순위 | 날짜 | 항공편 | 시각(현지) | 경로 | 총액 | 조건 | 링크 | 주의 |\n"
              "|---|---|---|---|---|---|---|---|---|")

NO_ONE_WAY = ("이 방향의 편도 운임 기록이 없습니다(상세 검색·편도 운임 달력 모두 없음). "
              "왕복 검색 화면의 방향별 금액은 단독으로 살 수 없어 여기에 넣지 않습니다.")


def _md_combo(v: dict, route, top_n: int) -> list[str]:
    """①推奨組み合わせ TOP N(入力日程・確定価格のみ)。"""
    L = [f"## {combo_title(route, top_n)}", "", f"입력 날짜: {input_label(v['input'], route)}", ""]
    L.append(combo_desc(route))
    L.append("")
    if v["top"]:
        L.append(CAND_HEADER)
        L.extend(_cand_line(i + 1, c, route) for i, c in enumerate(v["top"]))
        L.append("")
        L.append("### 상세")
        L.append("")
        for i, c in enumerate(v["top"]):
            flights = " + ".join(flights_text(p) for p in c.parts)
            n_tickets = len(cand_tickets(c))
            L.append(f"**{i + 1}위 {yen(c.total)}{per_person(c.total, route.adults)} — {flights}** ({' + '.join(route_mark(p, route) for p in c.parts)})"
                     + (f" {vw.tickets_mark(n_tickets)}" if n_tickets >= 2 else ""))
            L.append(f"- 일정: {' / '.join(_schedule(p, route) for p in c.parts)}")
            for p in cand_tickets(c):
                L.append(f"- 운임·수하물: {p['site']} · {conditions_text(p)} · 운임 {yen(p['price_jpy'])}"
                         + ("" if p["baggage_included"] == 1 or p["baggage_fee_jpy"] is None
                            else f" + 수하물 {yen(p['baggage_fee_jpy'])}"))
                L.append(f"- 예약: [{p['site']}]({vw.link_of(p)})")
            L.append("")
    else:
        L.append(COMBO_EMPTY)
        L.append("")
    return L


def _md_dir_table(rows: list[dict], route) -> list[str]:
    L = [DIR_HEADER]
    for i, row in enumerate(rows):
        c = direction_cells(row, route)
        links = " + ".join(f"[{lab}]({u})" for lab, u in c["links"])
        L.append(f"| {i + 1} | {c['date']} | {c['flights']} | {c['times']} | {c['path']} | {c['total']} | "
                 f"{c['conditions']} | {links} | {'; '.join(c['warnings'])} |")
    return L


def _md_direction(d: dict, direction: str, route, n: int) -> list[str]:
    """②出国・③帰国の片道 TOP(入力日程だけ)。"""
    L = [f"## {direction_title(direction, n)}", "", f"대상 날짜: {window_label(d['window'])}", ""]
    if not d["rows"]:
        L.append(NO_ONE_WAY)
        L.append("")
        return L
    L.extend(_md_dir_table(d["rows"], route))
    L.append("")
    L.append(direction_note(route))
    L.append("")
    return L


def _neighbor_table(views: dict, route, n: int) -> dict:
    """④の列と行を Markdown / HTML で共有する。"""
    headers = ["순위", "상태", "출국편(현지)"]
    if route.trip == "round":
        headers.append("귀국편(현지)")
    headers.extend(["총액", "입력 날짜 1위 대비", "구성", "링크"])
    base = views["top"][0].total if views["top"] else None
    return {"title": neighbor_title(route, n), "range": neighbor_range(views, route),
            "empty": NEIGHBOR_EMPTY, "note": neighbor_note(route), "headers": headers,
            "rows": [_neighbor_row(i, e, base, route) for i, e in enumerate(views["neighbor"], start=1)]}


def _md_neighbor(table: dict) -> list[str]:
    """④周辺日程を含む最安組み合わせ表(● 確定 / ≈ 推定)。"""
    L = [f"## {table['title']}", "", table["range"], ""]
    if table["rows"]:
        L.append("| " + " | ".join(table["headers"]) + " |")
        L.append("|" + "|".join(["---"] * len(table["headers"])) + "|")
        for row in table["rows"]:
            links = " + ".join(f"[{label}]({url})" for label, url in row["links"])
            cells = [c.replace("|", r"\|") for c in [*row["cells"], links]]
            L.append("| " + " | ".join(cells) + " |")
    else:
        L.append(table["empty"])
    L.append("")
    L.append(table["note"])
    L.append("")
    return L


def _md_by_date(views: dict, route, n: int) -> list[str]:
    """⑤日付別の片道 TOP(出国日の昇順 → 帰国日の昇順)。Markdown は全部展開して出す。"""
    L = [f"## {by_date_title(route, n)}", ""]
    for b in views["by_date"]:
        L.append(f"### {by_date_heading(b)}")
        L.append("")
        L.extend(_md_dir_table(b["rows"], route) if b["rows"] else [BY_DATE_EMPTY])
        L.append("")
    L.append(direction_note(route))
    L.append("")
    return L


PRUNED_LABEL = {"round": "왕복", "out": "편도 가는 편", "back": "편도 오는 편",
                "direct": "✅ 직항", "via": "🔁 한국 경유",  # direct/via は旧形式(区分別 TOP の時代)の記録
                **{k: f"직접 환승 {v}" for k, v in hub.HUB_LEG_LABEL.items()}}


def _pruned_rows(pruned: list[dict], top: list, top_n: int, adults: int = 1,
                 opposite: dict | None = None, hub_best: dict | None = None, trip: str = "round") -> list[dict]:
    """省略記録に判定メモを付ける。基準は①推奨組み合わせ TOP N の最下位(区分のない旧記録は当時の基準とだけ比べる)。

    lower_jpy は ingest で大人 N 人分(1 人分の下限 × N、片道は当時の反対方向確定片道総額 pair_total_jpy を加算)に換算済み。
    lower_bound は 1 人分のまま。片道(out/back)の最終判定は、反対方向の金額をこの実行の確定片道最安(opposite)に
    置き換えて再計算する(入力日程の日付の確定片道だけ)。なければ保存値、それもなければ 0(⚠ が付きやすい)。

    区間航空券(out1/out2/back1/back2)は、pair をこの実行の「同じ方向のもう一方の区間の確定最安(hub_best)
    + 反対方向の確定片道最安(opposite、直接乗り継ぎの合成片道を含む。片道路線は無し)」に置き換えて再計算する。
    どちらかがこの実行に無ければ「생략 근거 부족」の ⚠ を付ける(保存値で代用しない)。"""
    opposite = opposite or {}
    hub_best = hub_best or {}
    rows = []
    for p in pruned:
        cat = p.get("category")
        label = PRUNED_LABEL.get(cat, cat) if cat else "구분 없음(이전 기준: 당시 1위)"
        notes = [p["note"]] if p.get("note") else []
        lower = p.get("lower_jpy")  # 省略した時点の判定値
        judged = lower
        if lower is not None and cat in ("out", "back"):
            stored = p.get("pair_total_jpy")
            current = opposite.get("back" if cat == "out" else "out")
            judged = lower - (stored or 0) + (current if current is not None else (stored or 0))
            if current is not None and current != stored:
                notes.append(f"재계산: 이번 실행 반대 방향 확정 편도 최저 {yen(current)} 기준 하한 {yen(judged)}")
        missing = []
        if lower is not None and cat in hub.OTHER_LEG:
            stored = p.get("pair_total_jpy")
            other = hub_best.get(hub.OTHER_LEG[cat])
            opp = opposite.get("back" if cat.startswith("out") else "out") if trip == "round" else 0
            if other is None:
                missing.append(f"같은 방향 {hub.HUB_LEG_LABEL[hub.OTHER_LEG[cat]]} 확정 운임")
            if opp is None:
                missing.append("반대 방향 확정 편도")
            if not missing:
                judged = lower - (stored or 0) + other + opp
                if other + opp != stored:
                    notes.append(f"재계산: 이번 실행 {hub.HUB_LEG_LABEL[hub.OTHER_LEG[cat]]} 최저 {yen(other)}"
                                 + (f" + 반대 방향 확정 편도 최저 {yen(opp)}" if trip == "round" else "")
                                 + f" 기준 하한 {yen(judged)}")
        if lower is None:
            notes.append("⚠ 엔화 환산 불가 — 생략 근거 확인 불가")
        elif lower < p["best_total_jpy"]:
            notes.append("⚠ 하한이 당시 기준보다 낮음 — 생략 근거 부족")
        elif not cat:
            pass  # 旧形式の記録: 当時の基準との比較だけ示す
        elif missing:
            notes.append(f"⚠ 이번 실행에 {' · '.join(missing)}이(가) 없어 하한을 다시 계산할 수 없음 — 생략 근거 부족")
        elif len(top) < top_n:
            notes.append(f"⚠ 추천 조합 TOP {top_n} 후보가 {len(top)}건뿐 — 이 항공사가 목록에 들 수 있었음(다시 검색 필요)")
        elif judged < top[-1].total:
            notes.append(f"⚠ 최종 {top_n}위 {yen(top[-1].total)}보다 낮음 — 다시 검색했어야 함")
        parts = []
        if adults > 1:
            parts.append(f"1인 {p['lower_bound']:,.0f} {p['currency']} × {adults}명")
        elif p["currency"] != "JPY":
            parts.append(f"{p['lower_bound']:,.0f} {p['currency']}")
        if p.get("pair_total_jpy") is not None:
            if cat in hub.OTHER_LEG:
                parts.append(f"{'다른 구간·반대 방향' if trip == 'round' else '다른 구간'} {yen(p['pair_total_jpy'])} 포함")
            else:
                parts.append(f"반대 방향 편도 {yen(p['pair_total_jpy'])} 포함")
        orig = f" ({' · '.join(parts)})" if parts else ""
        rows.append({**p, "label": label, "notes": notes, "lower_text": f"{yen(lower)}{orig}"})
    return rows




def _warnings_of(c) -> list[str]:
    warns: list[str] = []
    for p in c.parts:
        for w in json.loads(p["warnings"] or "[]") + currency_notes(p):
            if w not in warns:
                warns.append(w)
    return warns + [n for n in c.notes if n not in warns]


def _html_card(i: int, c, route) -> dict:
    conf = min((p["confidence"] for p in c.parts), key=lambda x: CONFIDENCE_ORDER.get(x, -1))
    details = [f"일정: {' / '.join(_schedule(p, route) for p in c.parts)}"]
    for p in cand_tickets(c):
        money = f"운임 {yen(p['price_jpy'])}" + ("" if p["baggage_included"] == 1 or p["baggage_fee_jpy"] is None
                                                 else f" + 수하물 {yen(p['baggage_fee_jpy'])}")
        details.append(f"{p['site']}: {conditions_text(p)} · {money}")
    return {"rank": i + 1, "total": c.total, "per_person": per_person(c.total, route.adults).strip(), "mark": " + ".join(route_mark(p, route) for p in c.parts),
            "kind": kind_label(c), "confidence": CONF_LABEL.get(conf, conf), "conf_class": conf,
            "flights": " + ".join(flights_text(p) for p in c.parts),
            "details": details, "warnings": _warnings_of(c),
            "links": [(t["site"], vw.link_of(t)) for t in cand_tickets(c)]}


def _html_data(title, conditions, route, views, neighbor, top_n, direction_n, pruned_rows, failures, rejected, no_total,
               headline, active, n_fail, hub_lines: list[str] | None = None) -> dict:
    directions = []
    for name in ("out", "back"):
        d = views[name]
        if d is None:
            continue  # 片道旅程は③なし
        directions.append({"title": direction_title(name, direction_n), "window": window_label(d["window"]),
                           "rows": [direction_cells(row, route) for row in d["rows"]]})
    return {
        "title": title, "conditions": conditions, "headline": headline.replace("**", ""),
        "time_cond": "시간 조건: " + (", ".join(active) if active else "없음(모든 시간)")
                     + (f" — 조건 밖 {n_fail}건 제외" if n_fail else ""),
        "combo": {"title": combo_title(route, top_n), "input_label": input_label(views["input"], route),
                  "desc": combo_desc(route), "empty": COMBO_EMPTY,
                  "cards": [_html_card(i, c, route) for i, c in enumerate(views["top"])]},
        "directions": directions, "no_one_way": NO_ONE_WAY, "direction_note": direction_note(route),
        "neighbor": neighbor,
        "by_date": {"title": by_date_title(route, direction_n), "empty": BY_DATE_EMPTY,
                    "blocks": [{"summary": by_date_heading(b), "open": b["input"],
                                "rows": [direction_cells(row, route) for row in b["rows"]]} for b in views["by_date"]]},
        "no_total": [f"{yen(r['price_jpy'])} "
                     f"{flights_text(r) if r.get('hub_parts') else r['carriers'] + ' ' + (r['flight_nos'] or '')} {route_mark(r, route)} "
                     f"{r['depart_date']}{' ~ ' + r['return_date'] if r['return_date'] else ''}{hub_date_note(r)} — "
                     f"{'; '.join(json.loads(r['warnings'] or '[]'))}" for r in no_total],
        "pruned": [f"[{r['label']}] {r['airline']} {r['dates']}: 달력 하한 {r['lower_text']} ≥ 기준 {yen(r['best_total_jpy'])}"
                   + (f" — {'; '.join(r['notes'])}" if r["notes"] else "") for r in pruned_rows],
        "missing": [f"조사 실패: {f['target']} — {f['reason']}" for f in failures]
                   + [f"저장 거절({k}): {ref} — {why}" for k, ref, why in rejected],
        "hub": hub_lines,
    }


def build_from_log(conn: sqlite3.Connection, cfg: Config, route, log_dir: Path, current: list[dict],
                   failures: list[dict], rejected: list, now: datetime,
                   log_root: Path | None = None, pruned: list[dict] | None = None,
                   calendar: list[dict] | None = None,
                   hub_legs: list[dict] | None = None) -> tuple[str, float | None, str]:
    """この実行で見つけた運賃だけでレポートを作る(過去の運賃は混ぜない)。

    hub_legs(区間航空券、無い旧形式は None)があれば直接乗り継ぎの合成片道を作り、既存の片道と同じ計算に入れる
    (市場間の価格差は元の運賃 current だけで比べる)。"""
    rep = cfg.settings["report"]
    fares_only = current
    hub_rows, hub_info = hub.combine(hub_legs, route) if hub_legs is not None else ([], None)
    current = current + hub_rows
    today = now.date().isoformat()
    L: list[str] = [f"# {route.name} 항공권 리포트 ({today})", ""]
    dates = f"출발 {route.depart_start}" + (f"~{route.depart_end}" if route.depart_end != route.depart_start else "")
    if route.trip == "round":
        dates += f", 체류 {route.stay_min_nights}~{route.stay_max_nights}박"
    L.append(f"조건: {'/'.join(route.origin)} → {'/'.join(route.destination)} (노선키 {route.key}), "
             f"{'왕복' if route.trip == 'round' else '편도'}, 성인 {route.adults}명, {dates}(±{route.flex_days}일), "
             f"경유 최대 {route.max_stops}회" + (f" (허용 경유지 {', '.join(route.allowed_via)})" if route.max_stops and route.allowed_via else "")
             + f", 수하물 {route.baggage_kg}kg 기준. 금액은 모두 엔화 환산"
             + (f"·성인 {route.adults}명 합계(1인 금액은 합계÷{route.adults})." if route.adults > 1 else "."))
    title, conditions = L[0][2:], L[-1]  # HTML 用(見出しと条件文)
    L.append("")
    L.append(f"> 이 리포트는 이번 실행({log_dir.name})에서 새로 검색한 결과만 사용합니다. "
             "가격은 확인 시점의 값이므로 예약 전에 반드시 출처 링크(항공사 공식)에서 다시 확인하세요.")
    L.append("")

    no_total = sorted([r for r in current if r["total_jpy"] is None],
                      key=lambda r: (r["price_jpy"] is None, r["price_jpy"] or 0))
    cands = build_candidates([r for r in current if r["total_jpy"] is not None], route)
    passing = rank(current, route)
    top = passing[: rep["top_n"]]
    unknown = sorted([c for c in cands if c.status == tf.UNKNOWN], key=sort_key)[: rep["top_n"]]
    n_fail = sum(1 for c in cands if c.status == tf.FAIL)
    active = [f"{tf.LABEL[k]} {getattr(route, key)[0]}~{getattr(route, key)[1]}"
              for k, key in tf.WINDOW_KEYS.items() if tf.is_active(getattr(route, key))]

    # 目標価格
    best_now = top[0].total if top else None
    if route.target_price_jpy and best_now is not None and best_now <= route.target_price_jpy:
        L.append(f"## 🎯 목표가({yen(route.target_price_jpy)}) 이하 발견: {yen(best_now)}")
        L.append("")

    # 同じ条件で過去に検索した結果との比較(search_log の summary.json)
    prev = previous_best(log_root or log_dir.parent, log_dir, route)
    direction_n = direction_top_n(rep)
    views = vw.build(passing, current, calendar or [], route, log_dir, rep["top_n"], direction_n, cands)
    neighbor = _neighbor_table(views, route, rep["top_n"])
    L.append("시간 조건: " + (", ".join(active) if active else "없음(모든 시간)")
             + (f" — 조건 밖 {n_fail}건 제외" if n_fail else ""))
    L.append("")
    if top:
        best = top[0].total
        if prev is None:
            headline = f"검색 범위 전체 최저 총액 {yen(best)} (같은 조건의 이전 검색 없음)"
        elif best < prev[0]:
            headline = f"**이전 검색보다 저렴** {yen(best)} (이전 최저 {yen(prev[0])}, {prev[1]} 검색)"
        else:
            headline = f"검색 범위 전체 최저 총액 {yen(best)} / 같은 조건 이전 최저 {yen(prev[0])} ({prev[1]} 검색)"
    else:
        headline = "이번 검색에서 조건을 만족하고 총액 계산이 가능한 일정이 없습니다."
    L.append(headline)
    L.append("")
    L.extend(_md_combo(views, route, rep["top_n"]))
    for name in ("out", "back"):
        if views[name] is not None:  # 片道旅程は③なし
            L.extend(_md_direction(views[name], name, route, direction_n))
    L.extend(_md_neighbor(neighbor))
    L.extend(_md_by_date(views, route, direction_n))

    if unknown:
        L.append("## 시각 미확인 (시간 조건 충족 여부를 알 수 없음)")
        L.append("")
        L.append(CAND_HEADER)
        L.extend(_cand_line(i + 1, c, route) for i, c in enumerate(unknown))
        L.append("")


    if no_total:
        L.append("## 수하물 요금 미확인 등 (총액 비교 불가)")
        L.append("")
        L.append(FARE_HEADER)
        L.extend(_fare_line(r, route) for r in no_total[: rep["top_n"]])
        L.append("")

    # 韓国空港での直接乗り継ぎ(区間航空券の組み合わせ)。時刻不明で組み合わせられなかった航空券を黙って落とさない
    hub_lines = hub.info_lines(hub_info, route, flights_text) if hub_info is not None else None
    if hub_lines is not None:
        L.append("## 직접 환승 구간 항공권 (한국 공항)")
        L.append("")
        L.extend(f"- {x}" for x in hub_lines)
        L.append("")

    # 販売国別の価格差(同一便のみ。区間航空券・直接乗り継ぎの組み合わせは比較しない)
    groups = defaultdict(list)
    for r in fares_only:
        if r["itinerary_key"] and r["price_jpy"] is not None:
            groups[r["itinerary_key"]].append(r)
    compared, diffs = 0, []
    for key, rows in groups.items():
        by_market = {}
        for r in rows:
            if r["market"] not in by_market or r["price_jpy"] < by_market[r["market"]]["price_jpy"]:
                by_market[r["market"]] = r
        if len(by_market) < 2:
            continue
        compared += 1
        lo = min(by_market.values(), key=lambda r: r["price_jpy"])
        hi = max(by_market.values(), key=lambda r: r["price_jpy"])
        pct = (hi["price_jpy"] - lo["price_jpy"]) / lo["price_jpy"] * 100
        if pct >= rep["market_diff_min_pct"]:
            diffs.append((pct, lo, hi))
    L.append("## 일본/한국 사이트 가격차")
    L.append("")
    if not compared:
        L.append("같은 항공편을 두 나라 사이트에서 모두 확인한 건이 없어 비교하지 못했습니다.")
    elif not diffs:
        L.append(f"비교 {compared}건 모두 차이 {rep['market_diff_min_pct']}% 미만 → 차이 없음.")
    else:
        L.append("| 항공편·날짜 | 싼 쪽 | 비싼 쪽 | 차이 |")
        L.append("|---|---|---|---|")
        for pct, lo, hi in sorted(diffs, key=lambda x: -x[0]):
            L.append(f"| {lo['flight_nos']} {lo['depart_date']} | {MARKET_LABEL[lo['market']]} {yen(lo['price_jpy'])} | "
                     f"{MARKET_LABEL[hi['market']]} {yen(hi['price_jpy'])} | {pct:.1f}% |")
    L.append("")

    # セール
    sales = conn.execute("SELECT * FROM sales WHERE route_id IN (?, '*') ORDER BY COALESCE(sale_end, '9999')",
                         (route.key,)).fetchall()
    live = [s for s in sales if s["status"] in ("active", "upcoming")]
    L.append("## 진행 중·예정 특가")
    L.append("")
    if live:
        L.append("| 항공사 | 특가 | 판매 기간 | 탑승 기간 | 이 노선 | 최저가 | 출처 |")
        L.append("|---|---|---|---|---|---|---|")
        for s in live:
            covers = {1: "포함", 0: "미포함", None: "미확인"}[s["covers_route"]]
            label = s["name"] + (" (예정)" if s["status"] == "upcoming" else "")
            L.append(f"| {s['airline']} | {label} | {s['sale_start'] or '?'} ~ {s['sale_end'] or '미상'} | "
                     f"{s['travel_start'] or '?'} ~ {s['travel_end'] or '?'} | {covers} | {yen(s['from_price_jpy'])} | "
                     f"[{'공식' if s['official'] else '기타'}]({s['source_url']}) |")
    else:
        L.append("확인된 진행 중 특가가 없습니다.")
    L.append("")

    ended = [s for s in sales if s["status"] == "ended"]
    L.append("## 항공사별 과거 특가 시기")
    L.append("")
    if ended:
        by_airline = defaultdict(list)
        for s in ended:
            by_airline[s["airline"]].append(s)
        for airline, rows in sorted(by_airline.items()):
            months = sorted({(s["sale_start"] or s["sale_end"])[:7] for s in rows})
            L.append(f"- {airline}: {', '.join(months)} ({len(rows)}건)")
    else:
        L.append("기록된 과거 특가가 없습니다.")
    L.append("")

    # 下限による省略(調査失敗とは分けて表示する)
    # 片道省略の再計算に使う反対方向の確定片道最安: 入力日程の日付で時間帯条件を満たす確定片道だけ
    # (①の基準と同じ範囲。preview の out_top/back_top のうち kind 상세・notes なしの行に当たる)
    opposite = {}
    for name in ("out", "back"):
        win = vw.input_window(route, views["input"], name)
        legs = [x for x in vw.confirmed_one_way(current, route, name) if win and win[0] <= x["date"] <= win[1]]
        opposite[name] = min((x["total"] for x in legs), default=None)
    hub_best = ({k: v["min_jpy"] for k, v in hub.leg_best(hub_legs, route, views["input"], vw.input_window).items()}
                if hub_legs is not None else {})
    pruned_rows = _pruned_rows(pruned or [], views["top"], rep["top_n"], route.adults, opposite, hub_best, route.trip)
    if pruned_rows:
        L.append("## 달력 최저가가 비싸 상세 검색을 생략한 것")
        L.append("")
        L.append("달력 최저가(수하물·세금 제외일 수 있음)는 그 항공사·날짜에서 낼 수 있는 가장 싼 가격이므로, "
                 f"이 값(편도는 반대 방향 확정 편도 총액을 더한 값)이 이미 찾은 추천 조합 TOP {rep['top_n']}의 {rep['top_n']}위 총액 이상이면 "
                 "상세 검색해도 목록에 들 수 없습니다."
                 + (f" 달력은 1인 가격이므로 1인 하한 × 성인 {route.adults}명으로 비교합니다." if route.adults > 1 else "")
                 + (" 직접 환승 구간은 같은 방향 다른 구간의 확정 최저"
                    + (" + 반대 방향 확정 편도 최저" if route.trip == "round" else "")
                    + "를 더해 비교합니다(이번 실행 값으로 다시 계산)."
                    if any(r.get("category") in hub.OTHER_LEG for r in pruned_rows) else ""))
        L.append("")
        L.append("| 구분 | 항공사 | 날짜 | 하한(달력 최저가, 편도는 반대 방향 확정 금액 포함) | 생략 당시 기준 총액 | 출처 | 비고 |")
        L.append("|---|---|---|---|---|---|---|")
        for r in pruned_rows:
            L.append(f"| {r['label']} | {r['airline']} | {r['dates']} | {r['lower_text']} | {yen(r['best_total_jpy'])} | "
                     f"[링크]({r['source_url']}) | {'; '.join(r['notes'])} |")
        L.append("")

    # この実行の失敗・拒否(黙って欠落させない)
    L.append("## 이번 실행에서 확인 못 한 것")
    L.append("")
    if not failures and not rejected:
        L.append("없음.")
    for f in failures:
        L.append(f"- 조사 실패: {f['target']} — {f['reason']}")
    for kind, ref, reason in rejected:
        L.append(f"- 저장 거절({kind}): {ref} — {reason}")
    L.append("")
    html = html_report.render(_html_data(title, conditions, route, views, neighbor, rep["top_n"], direction_n, pruned_rows,
                                         failures, rejected, no_total, headline, active, n_fail, hub_lines))
    return "\n".join(L), (top[0].total if top else None), html
