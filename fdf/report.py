"""Markdown レポートの生成。"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta

from .config import Config
from .validate import iso_jst

MARKET_LABEL = {"JP": "일본 사이트", "KR": "한국 사이트", "TH": "태국 사이트", "OTHER": "기타"}


def yen(v) -> str:
    return "-" if v is None else f"¥{int(round(v)):,}"


def _fare_line(r: sqlite3.Row) -> str:
    warns = json.loads(r["warnings"] or "[]")
    route_desc = "직항" if r["stops"] == 0 else f"경유({r['via']})"
    dates = r["depart_date"] + (f" ~ {r['return_date']}" if r["return_date"] else "")
    if r["trip"] == "one-way":
        dates += " (편도·" + ("가는 편" if r["direction"] == "out" else "오는 편") + ")"
    conf = "요약" if r["confidence"] == "snippet" else "페이지"
    orig = "" if r["currency"] == "JPY" else f" ({r['price']:,.0f} {r['currency']})"
    return (f"| {yen(r['total_jpy'])} | {yen(r['price_jpy'])}{orig} | {r['carriers']} {r['flight_nos'] or ''} | "
            f"{route_desc} | {dates} | {MARKET_LABEL.get(r['market'], r['market'])} · [{r['site']}]({r['source_url']}) | "
            f"{conf} | {'; '.join(warns)} |")


FARE_HEADER = ("| 총액(수하물 포함) | 운임 | 항공편 | 경로 | 날짜 | 출처 | 근거 | 주의 |\n"
               "|---|---|---|---|---|---|---|---|")


def build(conn: sqlite3.Connection, cfg: Config, route_id: str, now: datetime) -> str:
    route = cfg.route(route_id)
    ret, rep = cfg.settings["retention"], cfg.settings["report"]
    today = now.date().isoformat()
    cur_cut = iso_jst(now - timedelta(hours=ret["fare_current_hours"]))
    L: list[str] = [f"# {route.name} 항공권 리포트 ({today})", ""]
    L.append(f"조건: {'/'.join(route.origin)} → {'/'.join(route.destination)}, "
             f"{'왕복' if route.trip == 'round' else '편도'}, 출발 {route.depart_start}~{route.depart_end}, "
             f"경유 최대 {route.max_stops}회" + (f" (허용 경유지 {', '.join(route.allowed_via)})" if route.max_stops and route.allowed_via else "")
             + f", 수하물 {route.baggage_kg}kg 기준. 금액은 모두 엔화 환산.")
    L.append("")
    L.append("> 가격은 웹검색으로 확인한 시점의 값입니다. 예약 전에 반드시 출처 링크(항공사 공식)에서 다시 확인하세요.")
    L.append("")

    current = conn.execute(
        "SELECT * FROM fares WHERE route_id=? AND observed_at >= ? AND depart_date >= ?",
        (route_id, cur_cut, today)).fetchall()
    priced = [r for r in current if r["total_jpy"] is not None]
    no_total = sorted([r for r in current if r["total_jpy"] is None],
                      key=lambda r: (r["price_jpy"] is None, r["price_jpy"] or 0))
    # 往復設定では片道1区間を往復総額と同列に並べない(片道は往路最安+復路最安の組み合わせとして比較)
    combo = None
    one_way = [r for r in priced if r["trip"] == "one-way"]
    if route.trip == "round":
        outs = sorted([r for r in one_way if r["direction"] == "out"], key=lambda r: r["total_jpy"])
        backs = sorted([r for r in one_way if r["direction"] == "back"], key=lambda r: r["total_jpy"])
        if outs and backs:
            combo = (outs[0], backs[0], outs[0]["total_jpy"] + backs[0]["total_jpy"])
        with_total = sorted([r for r in priced if r["trip"] == "round"], key=lambda r: r["total_jpy"])
    else:
        with_total = sorted(priced, key=lambda r: r["total_jpy"])

    # 目標価格(往復総額と片道組み合わせの安い方)
    best_now = min([x for x in [with_total[0]["total_jpy"] if with_total else None, combo[2] if combo else None]
                    if x is not None], default=None)
    if route.target_price_jpy and best_now is not None and best_now <= route.target_price_jpy:
        L.append(f"## 🎯 목표가({yen(route.target_price_jpy)}) 이하 발견: {yen(best_now)}")
        L.append("")

    # 歴代最安との比較(今回より前の記録)
    best_prev = conn.execute(
        "SELECT MIN(total_jpy) AS m FROM fares WHERE route_id=? AND observed_at < ? AND total_jpy IS NOT NULL AND trip=?",
        (route_id, cur_cut, route.trip)).fetchone()["m"]
    L.append("## 현재 최저가 후보")
    L.append("")
    if with_total:
        best = with_total[0]["total_jpy"]
        if best_prev is None:
            L.append(f"이번 최저 총액 {yen(best)} (비교할 이전 기록 없음)")
        elif best < best_prev:
            L.append(f"**신저가** {yen(best)} (이전 최저 {yen(best_prev)})")
        else:
            L.append(f"이번 최저 총액 {yen(best)} / 이전 최저 {yen(best_prev)}")
        L.append("")
        L.append(FARE_HEADER)
        L.extend(_fare_line(r) for r in with_total[: rep["top_n"]])
    else:
        L.append(f"최근 {ret['fare_current_hours']}시간 안에 확인한, 총액 계산이 가능한 가격이 없습니다.")
    L.append("")

    if route.trip == "round" and one_way:
        L.append("## 편도 2장 조합")
        L.append("")
        if combo:
            o, b, total = combo
            L.append(f"가는 편 최저 {yen(o['total_jpy'])} ({o['carriers']} {o['depart_date']}) + "
                     f"오는 편 최저 {yen(b['total_jpy'])} ({b['carriers']} {b['depart_date']}) = **{yen(total)}** (수하물 포함)")
        else:
            L.append("가는 편·오는 편 중 한쪽만 확인되어 조합을 계산하지 못했습니다.")
        L.append("")
        L.append(FARE_HEADER)
        L.extend(_fare_line(r) for r in sorted(one_way, key=lambda r: (r["direction"], r["total_jpy"]))[: rep["top_n"]])
        L.append("")

    # 直行 vs 韓国経由
    if route.max_stops > 0 and with_total:
        d = [r for r in with_total if r["stops"] == 0]
        v = [r for r in with_total if r["stops"] > 0]
        L.append("## 직항 vs 경유")
        L.append("")
        L.append(f"- 직항 최저: {yen(d[0]['total_jpy']) if d else '없음'}")
        L.append(f"- 경유 최저: {yen(v[0]['total_jpy']) if v else '없음'}"
                 + (f" ({v[0]['via']}, 직항 대비 {yen(d[0]['total_jpy'] - v[0]['total_jpy'])} 저렴)"
                    if d and v and v[0]["total_jpy"] < d[0]["total_jpy"] else ""))
        L.append("")

    if no_total:
        L.append("## 수하물 요금 미확인 등 (총액 비교 불가)")
        L.append("")
        L.append(FARE_HEADER)
        L.extend(_fare_line(r) for r in no_total[: rep["top_n"]])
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
    sales = conn.execute("SELECT * FROM sales WHERE route_id=? ORDER BY COALESCE(sale_end, '9999')", (route_id,)).fetchall()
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

    # 直近実行の失敗・拒否
    last = conn.execute("SELECT run_id FROM runs WHERE route_id=? ORDER BY ingested_at DESC LIMIT 1", (route_id,)).fetchone()
    if last:
        fails = conn.execute("SELECT target, reason FROM failures WHERE run_id=?", (last["run_id"],)).fetchall()
        rejs = conn.execute("SELECT kind, ref, reason FROM rejections WHERE run_id=?", (last["run_id"],)).fetchall()
        L.append(f"## 이번 실행에서 확인 못 한 것 ({last['run_id']})")
        L.append("")
        if not fails and not rejs:
            L.append("없음.")
        for f in fails:
            L.append(f"- 조사 실패: {f['target']} — {f['reason']}")
        for r in rejs:
            L.append(f"- 저장 거절({r['kind']}): {r['ref']} — {r['reason']}")
        L.append("")
    return "\n".join(L)
