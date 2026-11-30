"""Markdown レポートの生成。"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from . import html_report
from . import timefilter as tf
from . import views as vw
from .config import Config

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


def conditions_text(r) -> str:
    """確認段階・運賃種別・手荷物許容量・変更/払戻条件を1つにまとめる。"""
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


def _wait(arrive: str | None, depart: str | None) -> str:
    """同じ空港での乗り継ぎ待ち時間(両方とも現地時刻)。分からなければ「미확인」。"""
    try:
        minutes = int((datetime.fromisoformat(depart) - datetime.fromisoformat(arrive)).total_seconds() // 60)
    except (TypeError, ValueError):
        return "미확인"
    if minutes < 0:
        return "미확인"
    h, m = divmod(minutes, 60)
    return (f"{h}시간" if h else "") + (f"{m}분" if m or not h else "")


def _segment_text(s) -> str:
    if not s.get("depart") and not s.get("arrive"):
        return f"{s['from']}→{s['to']} 시각 미확인"
    return f"{s['from']} {_hm(s.get('depart'))}→{s['to']} {_hm(s.get('arrive'))}"


def _fare_line(r, route) -> str:
    warns = json.loads(r["warnings"] or "[]")
    route_desc = route_mark(r, route)
    dates = r["depart_date"] + (f" ~ {r['return_date']}" if r["return_date"] else "")
    if r["trip"] == "one-way":
        dates += " (편도·" + ("가는 편" if r["direction"] == "out" else "오는 편") + ")"
    orig = "" if r["currency"] == "JPY" else f" ({r['price']:,.0f} {r['currency']})"
    return (f"| {yen(r['total_jpy'])} | {yen(r['price_jpy'])}{orig} | {r['carriers']} {r['flight_nos'] or ''} | "
            f"{route_desc} | {dates} | {MARKET_LABEL.get(r['market'], r['market'])} · [{r['site']}]({r['source_url']}) | "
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
    def direct(self) -> bool:
        return all(p["stops"] == 0 for p in self.parts)

    @property
    def final(self) -> bool:
        return all(p["confidence"] == "final" for p in self.parts)


def sort_key(c: Candidate):
    # 同額なら最終確認済みを上に
    return (c.total, not c.final)


def rank(fares: list[dict], route) -> list[Candidate]:
    """時間帯条件を満たす購入単位の候補を総額順に並べる(preview とレポートで同じ計算)。"""
    cands = build_candidates([r for r in fares if r["total_jpy"] is not None], route)
    return sorted([c for c in cands if c.status == tf.PASS], key=sort_key)


def describe(rank_no: int, c: Candidate, route) -> dict:
    return {
        "rank": rank_no, "total_jpy": c.total, "kind": c.kind, "final": c.final,
        "flights": " + ".join(f"{p['carriers']} {p['flight_nos'] or ''}".strip() for p in c.parts),
        "path": " + ".join(route_mark(p, route) for p in c.parts),
        "schedule": " / ".join(_schedule(p, route) for p in c.parts),
        "conditions": " / ".join(conditions_text(p) for p in c.parts),
        "sources": [p["source_url"] for p in c.parts],
    }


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
    out = []
    dates = {"out": r["depart_date"], "back": r["return_date"] if r["trip"] == "round" else r["depart_date"]}
    for name, leg in _legs(r, route).items():
        label = "가는 편" if name == "out" else "오는 편"
        if len(leg) == 1:
            dep, arr = tf.leg_times(leg)
            out.append(f"{label} {dates[name][5:]} {_hm(dep)}→{_hm(arr)}")
            continue
        parts = [_segment_text(leg[0])]
        for a, b in zip(leg, leg[1:]):
            parts.append(f"{a['to']} 대기 {_wait(a.get('arrive'), b.get('depart'))}")
            parts.append(_segment_text(b))
        out.append(f"{label} {dates[name][5:]} " + " · ".join(parts))
    return " / ".join(out)


def _cand_line(rank: int, c: Candidate, route) -> str:
    flights = " + ".join(f"{p['carriers']} {p['flight_nos'] or ''}".strip() for p in c.parts)
    paths = " + ".join(route_mark(p, route) for p in c.parts)
    sched = " / ".join(_schedule(p, route) for p in c.parts)
    links = " + ".join(f"[{p['site']}]({vw.link_of(p)})" for p in c.parts)
    warns: list[str] = []
    for p in c.parts:
        for w in json.loads(p["warnings"] or "[]") + ([] if p["currency"] == "JPY" else [f"{p['price']:,.0f} {p['currency']} 표시"]):
            if w not in warns:
                warns.append(w)
    warns += [n for n in c.notes if n not in warns]
    cond = " / ".join(conditions_text(p) for p in c.parts)
    return f"| {rank} | {yen(c.total)}{per_person(c.total, route.adults)} | {c.kind} | {flights} | {paths} | {sched} | {cond} | {links} | {'; '.join(warns)} |"


def previous_best(log_root: Path, current_dir: Path, route) -> tuple[float, str] | None:
    """同じ条件(路線キー・出発日・旅程種別・滞在泊数・大人の人数)で過去に検索した実行の最安総額。

    総額は人数分の合計なので人数が違う実行とは比べない(人数の無い旧 summary は 1 人)。"""
    best = None
    if not log_root.exists():
        return None
    for d in log_root.iterdir():
        sp = d / "summary.json"
        if d == current_dir or not sp.exists():
            continue
        s = json.loads(sp.read_text(encoding="utf-8"))
        same = (s.get("key") == route.key and s.get("depart_start") == route.depart_start
                and s.get("depart_end") == route.depart_end and s.get("trip") == route.trip
                and s.get("stay_nights") == [route.stay_min_nights, route.stay_max_nights]
                and s.get("adults", 1) == route.adults)
        if same and s.get("best_total_jpy") is not None and (best is None or s["best_total_jpy"] < best[0]):
            best = (s["best_total_jpy"], d.name[:8])
    return best


def _md_dates(d: str, r: str | None) -> str:
    return f"{d[5:]} 출발" + (f" · {r[5:]} 귀국 ({vw._nights(d, r)}박)" if r else "")


def input_label(inp: dict, route) -> str:
    dep = inp["depart_start"] + (f"~{inp['depart_end']}" if inp["depart_end"] != inp["depart_start"] else "")
    if route.trip != "round":
        return f"{dep} 출발 (편도)"
    if inp["return_base"]:
        return f"{dep} 출발 · {inp['return_base']} 귀국" + (f" ({inp['nights']}박)" if inp["nights"] is not None else "")
    return f"{dep} 출발 · 체류 {route.stay_min_nights}~{route.stay_max_nights}박"


def _md_category(v: dict, route, top_n: int) -> list[str]:
    """区分(直行/韓国経由)ごとの「入力日程 TOP N」「詳細」「周辺日程」を Markdown で出す。"""
    L = [f"## {v['label']} — 입력 날짜 최저가 TOP {top_n}", "", f"입력 날짜: {input_label(v['input'], route)}", ""]
    if v["top"]:
        L.append(CAND_HEADER)
        L.extend(_cand_line(i + 1, c, route) for i, c in enumerate(v["top"]))
        L.append("")
        L.append("### 상세")
        L.append("")
        for i, c in enumerate(v["top"]):
            flights = " + ".join(f"{p['carriers']} {p['flight_nos'] or ''}".strip() for p in c.parts)
            L.append(f"**{i + 1}위 {yen(c.total)}{per_person(c.total, route.adults)} — {flights}** ({' + '.join(route_mark(p, route) for p in c.parts)})")
            L.append(f"- 일정: {' / '.join(_schedule(p, route) for p in c.parts)}")
            for p in c.parts:
                L.append(f"- 운임·수하물: {p['site']} · {conditions_text(p)} · 운임 {yen(p['price_jpy'])}"
                         + ("" if p["baggage_included"] == 1 or p["baggage_fee_jpy"] is None
                            else f" + 수하물 {yen(p['baggage_fee_jpy'])}"))
                L.append(f"- 예약: [{p['site']}]({vw.link_of(p)})")
            L.append("")
    else:
        L.append(f"입력 날짜에 이 구분({v['label']})의 총액 확인된 일정이 없습니다. 아래 주변 날짜와 '총액 비교 불가'를 참고하세요.")
        L.append("")
    L.append(f"### {v['label']} — 주변 날짜(±{route.flex_days}일)")
    L.append("")
    if not v["cells"]:
        L.append("주변 날짜 가격 정보가 없습니다.")
        L.append("")
        return L
    L.append("가장 싼 조합: " + " / ".join(
        f"{_md_dates(d, r)} {'≈' if cell.kind == vw.CALENDAR else ''}{yen(cell.total)} {cell.airline}"
        for (d, r), cell in v["cheapest"]))
    L.append("")
    base = v["top"][0].total if v["top"] else None
    def diff(t):
        return "" if base is None else f" (입력 날짜 대비 {'+' if t >= base else '−'}{yen(abs(t - base))})"
    L.append("- 출발일별 최저: " + ", ".join(
        f"{d[5:]} {'≈' if cell.kind == vw.CALENDAR else ''}{yen(cell.total)}{diff(cell.total)}"
        for d, (cell, _) in v["by_depart"].items()))
    if v["by_return"]:
        L.append("- 귀국일별 최저: " + ", ".join(
            f"{r[5:]} {'≈' if cell.kind == vw.CALENDAR else ''}{yen(cell.total)}{diff(cell.total)}"
            for r, (cell, _) in v["by_return"].items()))
    L.append("")
    if route.trip == "round":
        deps = sorted({d for d, _ in v["cells"]})
        rets = sorted({r for _, r in v["cells"] if r})
        L.append("| 출발 \\ 귀국 | " + " | ".join(r[5:] for r in rets) + " |")
        L.append("|---|" + "---|" * len(rets))
        for d in deps:
            row = []
            for r in rets:
                cell = v["cells"].get((d, r))
                row.append("" if cell is None else f"{'≈' if cell.kind == vw.CALENDAR else '●'}{yen(cell.total)} {cell.airline}")
            L.append(f"| {d[5:]} | " + " | ".join(row) + " |")
        L.append("")
    L.append("● 상세 확인한 총액(수하물 포함) · ≈ 달력 최저가 합(같은 항공사, 수하물 별도일 수 있음)" + calendar_note(route.adults))
    L.append("")
    return L


def calendar_note(adults: int) -> str:
    """カレンダー概算(≈)は 1 人分の価格 × 人数であることの注記。"""
    return f" × 성인 {adults}명" if adults > 1 else ""


def _pruned_rows(pruned: list[dict], views: dict, top_n: int, adults: int = 1) -> list[dict]:
    """省略記録に判定メモを付ける。基準は入力日程の同じ区分の TOP N 最下位。

    lower_jpy は ingest で大人 N 人分(1 人分の下限 × N)に換算済み。lower_bound は 1 人分のまま。"""
    rows = []
    for p in pruned:
        cat = p.get("category")
        v = views.get(cat) if cat else None
        label = v["label"] if v else ("구분 없음(이전 기준: 당시 1위)" if not cat else f"{cat}(이 조건에 해당 구분 없음)")
        notes = [p["note"]] if p.get("note") else []
        lower = p.get("lower_jpy")
        top = v["top"] if v else []
        if lower is None:
            notes.append("⚠ 엔화 환산 불가 — 생략 근거 확인 불가")
        elif lower < p["best_total_jpy"]:
            notes.append("⚠ 하한이 당시 기준보다 낮음 — 생략 근거 부족")
        elif v is None:
            pass  # 旧形式の記録・該当区分なし: 当時の基準との比較だけ示す
        elif len(top) < top_n:
            notes.append(f"⚠ 입력 날짜 TOP {top_n} 후보가 {len(top)}건뿐 — 이 항공사가 목록에 들 수 있었음(다시 검색 필요)")
        elif lower < top[-1].total:
            notes.append(f"⚠ 최종 {top_n}위 {yen(top[-1].total)}보다 낮음 — 다시 검색했어야 함")
        if adults > 1:
            orig = f" (1인 {p['lower_bound']:,.0f} {p['currency']} × {adults}명)"
        else:
            orig = "" if p["currency"] == "JPY" else f" ({p['lower_bound']:,.0f} {p['currency']})"
        rows.append({**p, "label": label, "notes": notes, "lower_text": f"{yen(lower)}{orig}"})
    return rows


_CONF_ORDER = {"snippet": 0, "page": 1, "final": 2}


def _warnings_of(c) -> list[str]:
    warns: list[str] = []
    for p in c.parts:
        for w in json.loads(p["warnings"] or "[]") + ([] if p["currency"] == "JPY" else [f"{p['price']:,.0f} {p['currency']} 표시"]):
            if w not in warns:
                warns.append(w)
    return warns + [n for n in c.notes if n not in warns]


def _html_card(i: int, c, route) -> dict:
    conf = min((p["confidence"] for p in c.parts), key=lambda x: _CONF_ORDER.get(x, -1))
    details = [f"일정: {' / '.join(_schedule(p, route) for p in c.parts)}"]
    for p in c.parts:
        money = f"운임 {yen(p['price_jpy'])}" + ("" if p["baggage_included"] == 1 or p["baggage_fee_jpy"] is None
                                                 else f" + 수하물 {yen(p['baggage_fee_jpy'])}")
        details.append(f"{p['site']}: {conditions_text(p)} · {money}")
    return {"rank": i + 1, "total": c.total, "per_person": per_person(c.total, route.adults).strip(), "mark": " + ".join(route_mark(p, route) for p in c.parts),
            "kind": c.kind, "confidence": CONF_LABEL.get(conf, conf), "conf_class": conf,
            "flights": " + ".join(f"{p['carriers']} {p['flight_nos'] or ''}".strip() for p in c.parts),
            "details": details, "warnings": _warnings_of(c),
            "links": [(p["site"], vw.link_of(p)) for p in c.parts]}


def _html_data(title, conditions, route, views, top_n, pruned_rows, failures, rejected, no_total, headline, active,
               n_fail) -> dict:
    cats = []
    for v in views.values():
        base = v["top"][0].total if v["top"] else None
        def lab(t):
            return "" if base is None else f" (입력 날짜 대비 {'+' if t >= base else '−'}{yen(abs(t - base))})"
        mark = lambda cell: "≈" if cell.kind == vw.CALENDAR else ""
        cats.append({
            "label": v["label"], "input_label": input_label(v["input"], route),
            "cards": [_html_card(i, c, route) for i, c in enumerate(v["top"])],
            "cheapest": [f"{_md_dates(d, r)} {mark(cell)}{yen(cell.total)} {cell.airline}" for (d, r), cell in v["cheapest"]],
            "by_depart": [f"{d[5:]} {mark(cell)}{yen(cell.total)}{lab(cell.total)}" for d, (cell, _) in v["by_depart"].items()],
            "by_return": [f"{r[5:]} {mark(cell)}{yen(cell.total)}{lab(cell.total)}" for r, (cell, _) in v["by_return"].items()],
            "matrix": {"deps": sorted({d for d, _ in v["cells"]}), "rets": sorted({r for _, r in v["cells"] if r}),
                       "cells": {k: {"total": cell.total, "kind": cell.kind, "airline": cell.airline}
                                 for k, cell in v["cells"].items()}},
        })
    return {
        "title": title, "conditions": conditions, "headline": headline.replace("**", ""),
        "time_cond": "시간 조건: " + (", ".join(active) if active else "없음(모든 시간)")
                     + (f" — 조건 밖 {n_fail}건 제외" if n_fail else ""),
        "top_n": top_n, "flex_days": route.flex_days, "calendar_note": calendar_note(route.adults), "categories": cats,
        "no_total": [f"{yen(r['price_jpy'])} {r['carriers']} {r['flight_nos'] or ''} {route_mark(r, route)} "
                     f"{r['depart_date']}{' ~ ' + r['return_date'] if r['return_date'] else ''} — "
                     f"{'; '.join(json.loads(r['warnings'] or '[]'))}" for r in no_total],
        "pruned": [f"[{r['label']}] {r['airline']} {r['dates']}: 달력 하한 {r['lower_text']} ≥ 기준 {yen(r['best_total_jpy'])}"
                   + (f" — {'; '.join(r['notes'])}" if r["notes"] else "") for r in pruned_rows],
        "missing": [f"조사 실패: {f['target']} — {f['reason']}" for f in failures]
                   + [f"저장 거절({k}): {ref} — {why}" for k, ref, why in rejected],
    }


def build_from_log(conn: sqlite3.Connection, cfg: Config, route, log_dir: Path, current: list[dict],
                   failures: list[dict], rejected: list, now: datetime,
                   log_root: Path | None = None, pruned: list[dict] | None = None,
                   calendar: list[dict] | None = None) -> tuple[str, float | None, str]:
    """この実行で見つけた運賃だけでレポートを作る(過去の運賃は混ぜない)。"""
    rep = cfg.settings["report"]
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
    views = vw.build(passing, calendar or [], route, log_dir, rep["top_n"])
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
    for v in views.values():
        L.extend(_md_category(v, route, rep["top_n"]))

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

    # 販売国別の価格差(同一便のみ)
    groups = defaultdict(list)
    for r in current:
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
    pruned_rows = _pruned_rows(pruned or [], views, rep["top_n"], route.adults)
    if pruned_rows:
        L.append("## 달력 최저가가 비싸 상세 검색을 생략한 것")
        L.append("")
        L.append("달력 최저가(수하물·세금 제외일 수 있음)는 그 항공사·날짜에서 낼 수 있는 가장 싼 가격이므로, "
                 f"이 값이 이미 찾은 입력 날짜 TOP {rep['top_n']}의 {rep['top_n']}위 총액 이상이면 상세 검색해도 목록에 들 수 없습니다."
                 + (f" 달력은 1인 가격이므로 1인 하한 × 성인 {route.adults}명으로 비교합니다." if route.adults > 1 else ""))
        L.append("")
        L.append("| 구분 | 항공사 | 날짜 | 달력 최저가(하한) | 생략 당시 기준 총액 | 출처 | 비고 |")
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
    html = html_report.render(_html_data(title, conditions, route, views, rep["top_n"], pruned_rows, failures,
                                         rejected, no_total, headline, active, n_fail))
    return "\n".join(L), (top[0].total if top else None), html
