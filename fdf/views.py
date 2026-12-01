"""レポート表示用のデータ: 上段(入力日程)①推奨組み合わせ・②出国・③帰国の片道 TOP、下段(周辺日程を含む)④最安組み合わせ・⑤日付別の片道 TOP。

表示形式(Markdown/HTML)に依存しない計算だけをここに置く。
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

from . import timefilter as tf

DETAIL, CALENDAR = "확인", "달력"
# カレンダーの運賃基準: 片道運賃のカレンダー(他社と組み合わせ可) / 往復検索の中の方向別金額(単独購入不可、同じ航空会社どうしだけ)
ONE_WAY, ROUND_SPLIT = "one-way", "round-split"


def tickets_mark(n: int) -> str:
    """航空券が n 枚に分かれる組み合わせの注意(変更・払戻・手荷物が別々)。"""
    return f"⚠ 항공권 {n}장(변경·환불·수하물 따로)"


TWO_TICKETS = tickets_mark(2)


def fare_basis(e: dict) -> str:
    """カレンダー項目の運賃基準。記録のない旧データは往復内訳とみなす(購入できない価格を混ぜないため)。"""
    return e.get("fare_basis") or ROUND_SPLIT


def input_dates(log_dir: Path, route) -> dict:
    """利用者が入力した日程(柔軟日を含まない)。帰国日の入力があれば滞在泊数を固定する。"""
    try:
        params = json.loads((Path(log_dir) / "params.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        params = {}
    return input_from(route, params.get("return_date_base") if isinstance(params, dict) else None)


def input_from(route, rb) -> dict:
    """入力日程(input_dates と同じ形)。prepare は params.json を書く前にこれで同じ計算をする。"""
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


def _nights(d: str, r: str) -> int:
    return (date.fromisoformat(r) - date.fromisoformat(d)).days


def _shift(d: str, days: int) -> str:
    return (date.fromisoformat(d) + timedelta(days=days)).isoformat()


def is_input_dates(d: str, r: str | None, inp: dict, route) -> bool:
    if not inp["depart_start"] <= d <= inp["depart_end"]:
        return False
    if route.trip != "round":
        return True
    if r is None:
        return False
    if inp["return_base"]:
        return r == inp["return_base"]  # 帰国日を入力していればその日に戻る日程
    return route.stay_min_nights <= _nights(d, r) <= route.stay_max_nights


def is_input(c, inp: dict, route) -> bool:
    return is_input_dates(*cand_dates(c), inp, route)


def link_of(r) -> str:
    """予約リンク: 日付入りの予約 URL があればそれ、なければ出典 URL。"""
    return r.get("booking_url") or r["source_url"]


def direction_window(route, inp: dict, direction: str) -> tuple[str, str] | None:
    """方向ごとの対象日(入力日 ± flex_days)。往路は出発日範囲、復路は入力帰国日(なければ出発日範囲+滞在泊数)。片道旅程の復路は None。"""
    flex = route.flex_days
    if direction == "out":
        return _shift(route.depart_start, -flex), _shift(route.depart_end, flex)
    if route.trip != "round":
        return None
    if inp["return_base"]:
        return _shift(inp["return_base"], -flex), _shift(inp["return_base"], flex)
    return (_shift(route.depart_start, route.stay_min_nights - flex),
            _shift(route.depart_end, route.stay_max_nights + flex))


def calendar_legs(calendar: list[dict], route, inp: dict) -> list[dict]:
    """カレンダーの日別最安を方向・航空会社・運賃基準・経由数ごとにまとめる。対象日の外は混ぜない。

    カレンダーは大人 1 人分の価格なので、詳細確認の総額(大人 N 人分)と比べられるよう ×N した total を持つ。"""
    best: dict[tuple, dict] = {}
    for e in calendar:
        if e.get("price_jpy") is None:
            continue
        win = direction_window(route, inp, e["direction"])
        if win is None or not win[0] <= e["date"] <= win[1]:
            continue
        key = (e["direction"], e["airline"], fare_basis(e), e.get("stops", 0), e["date"])
        if key in best and e["price_jpy"] >= best[key]["per_person"]:
            continue
        best[key] = {"kind": CALENDAR, "direction": e["direction"], "airline": e["airline"], "basis": fare_basis(e),
                     "stops": e.get("stops", 0), "date": e["date"], "per_person": e["price_jpy"],
                     "total": e["price_jpy"] * route.adults, "link": link_of(e),
                     "taxes_included": e.get("taxes_included"), "bag_included": e.get("bag_included")}
    return list(best.values())


def confirmed_one_way(fares: list[dict], route, direction: str) -> list[dict]:
    """カレンダー推定の相手にできる、時間帯条件を満たす確定済み片道運賃(総額あり)。"""
    out = []
    for r in fares:
        if r["trip"] != "one-way" or r["direction"] != direction or r["total_jpy"] is None:
            continue
        if tf.fare_status(r, route)[0] != tf.PASS:
            continue
        out.append({"kind": DETAIL, "direction": direction, "airline": r["carriers"], "basis": ONE_WAY,
                    "date": r["depart_date"], "total": r["total_jpy"], "link": link_of(r), "fare": r})
    return out


def _pairable(o: dict, b: dict) -> bool:
    if o["kind"] == DETAIL and b["kind"] == DETAIL:
        return False  # 確定どうしは購入単位の候補(passing)として出る。推定には作らない
    if o["basis"] == ONE_WAY and b["basis"] == ONE_WAY:
        return True  # 片道運賃どうしは航空会社をまたいで組み合わせられる(航空券2枚)
    # 往復検索の方向別金額は同じ航空会社の往復内訳どうしだけ
    return o["basis"] == b["basis"] == ROUND_SPLIT and o["airline"] == b["airline"]


def _in(win: tuple[str, str] | None, d: str) -> bool:
    return win is not None and win[0] <= d <= win[1]


def _composition(parts: list[dict]) -> tuple:
    """組み合わせの構成(往復1枚 = 航空会社 / 片道ごとの航空会社)。同じ日程・同じ構成なら確定を推定より優先する。

    確定運賃(fares の行)は trip、カレンダー・確定片道の脚は basis で判別する。往復内訳カレンダーの往路+復路は往復1枚扱い。"""
    def airline(p):
        return p.get("carriers") or p["airline"]
    if all(p.get("basis") == ROUND_SPLIT for p in parts) or (len(parts) == 1 and parts[0].get("trip") == "round"):
        return ("round", airline(parts[0]))
    return ("ow",) + tuple(airline(p) for p in parts)


def estimates(calendar: list[dict], fares: list[dict], route, inp: dict, exclude: set | None = None) -> list[dict]:
    """カレンダー最安から作った推定(≈)。日程(±flex_days、入力日程を含む)と構成ごとに最安 1 件、安い順。

    exclude の (日程, 構成) は確定候補があるので推定を出さない(確定を優先)。
    片道運賃カレンダーの脚は、同じ方向・航空会社・日付の片道詳細が記録されていれば使わない(②③⑤と同じ扱い。
    詳細が時間帯条件の外でも、その日の実際の便が分かっているので推定で補わない)。"""
    exclude = exclude or set()
    # 直接乗り継ぎの合成片道(hub_parts)は別の商品なので、同じ航空会社の片道カレンダーを消す根拠にしない
    recorded = {(r["direction"], carrier, r["depart_date"]) for r in fares if r["trip"] == "one-way"
                and not r.get("hub_parts") for carrier in r["carriers"].split(",")}
    legs = [x for x in calendar_legs(calendar, route, inp)
            if not (x["basis"] == ONE_WAY and (x["direction"], x["airline"], x["date"]) in recorded)]
    win_out, win_back = direction_window(route, inp, "out"), direction_window(route, inp, "back")
    outs = [x for x in legs if x["direction"] == "out"]
    best: dict[tuple, dict] = {}
    pairs = []
    if route.trip != "round":
        pairs = [((o["date"], None), [o]) for o in outs if o["basis"] == ONE_WAY]
    else:
        outs += [x for x in confirmed_one_way(fares, route, "out") if _in(win_out, x["date"])]
        backs = ([x for x in legs if x["direction"] == "back"]
                 + [x for x in confirmed_one_way(fares, route, "back") if _in(win_back, x["date"])])
        for o in outs:
            for b in backs:
                if _pairable(o, b) and route.stay_min_nights <= _nights(o["date"], b["date"]) <= route.stay_max_nights:
                    pairs.append(((o["date"], b["date"]), [o, b]))
    for dates, parts in pairs:
        key = (dates, _composition(parts))
        total = sum(p["total"] for p in parts)
        if key in exclude or (key in best and total >= best[key]["total"]):
            continue
        # 航空券の枚数(確定の直接乗り継ぎ片道は区間航空券 2 枚)
        n = sum(len(p["fare"].get("hub_parts") or [1]) if p["kind"] == DETAIL else 1 for p in parts)
        best[key] = {"kind": CALENDAR, "depart": dates[0], "ret": dates[1], "total": total, "parts": parts,
                     "two_tickets": n >= 2 and all(p["basis"] == ONE_WAY for p in parts), "tickets": n}
    return sorted(best.values(), key=lambda e: (e["total"], e["depart"], e["ret"] or ""))


def neighbor_top(passing: list, calendar: list[dict], fares: list[dict], route, inp: dict, n: int,
                 all_cands: list | None = None) -> list[dict]:
    """④周辺日程を含む最安組み合わせ TOP n。確定候補(●)とカレンダー推定(≈)を総額順に混ぜる
    (同額は確定が先、確定どうしは最終確認が先)。

    - ● は時間帯条件を満たす候補(passing)のうち、表示する ± flex の日付範囲(≈ 推定・⑤と同じ)の中だけ。
      日程・構成ごとに最安 1 件。
    - ≈ は、同じ日程・同じ構成の確定候補(all_cands = 総額のある全候補、時間帯条件の外も含む)があれば出さない。
    - 上位 n 件が推定だけになったら、最後の 1 件を範囲内で最安の確定候補に置き換える(なければそのまま)。
      置き換える確定は上位 n 件のどれよりも高いので、総額の昇順は保たれる。"""
    win_out, win_back = direction_window(route, inp, "out"), direction_window(route, inp, "back")
    confirmed: dict[tuple, dict] = {}
    for c in passing:  # passing は総額順(同額は最終確認が先)なので最初の 1 件が最安
        d, r = cand_dates(c)
        if not _in(win_out, d) or (route.trip == "round" and (r is None or not _in(win_back, r))):
            continue
        key = ((d, r), _composition(c.parts))
        if key not in confirmed:
            confirmed[key] = {"kind": DETAIL, "depart": d, "ret": r, "total": c.total, "cand": c}
    exclude = {(cand_dates(c), _composition(c.parts)) for c in (passing if all_cands is None else all_cands)}
    rows = list(confirmed.values()) + estimates(calendar, fares, route, inp, exclude)
    for e in rows:
        e["input"] = is_input_dates(e["depart"], e["ret"], inp, route)
    rows.sort(key=lambda e: (e["total"], e["kind"] != DETAIL, e["kind"] == DETAIL and not e["cand"].final,
                             e["depart"], e["ret"] or ""))
    top = rows[:n]
    if top and not any(e["kind"] == DETAIL for e in top):
        cheapest = next((e for e in rows if e["kind"] == DETAIL), None)
        if cheapest is not None:
            top[-1] = cheapest
    return top


def input_window(route, inp: dict, direction: str) -> tuple[str, str] | None:
    """②③の対象日(入力日程だけ、± flex なし)。復路は入力帰国日、入力がなければ direction_window の範囲。"""
    if direction == "out":
        return route.depart_start, route.depart_end
    if route.trip != "round":
        return None
    if inp["return_base"]:
        return inp["return_base"], inp["return_base"]
    return direction_window(route, inp, "back")


def direction_rows(fares: list[dict], calendar: list[dict], route, inp: dict, direction: str,
                   n: int, win: tuple[str, str] | None) -> list[dict] | None:
    """片道の方向別 TOP n(対象日 win の中)。片道の詳細運賃と片道運賃カレンダー(≈)を総額順に並べる。
    往復運賃・往復内訳カレンダーは入れない。時間帯条件の外の運賃は除き、時刻不明は印を付けて残す。
    同じ航空会社・日付の片道詳細があればカレンダー行は出さない。対象日がない(片道旅程の復路)なら None。"""
    if win is None:
        return None
    rows, searched = [], set()
    for r in fares:
        if r["trip"] != "one-way" or r["direction"] != direction or not _in(win, r["depart_date"]):
            continue
        if not r.get("hub_parts"):  # 直接乗り継ぎの合成片道は同じ航空会社の片道カレンダー行を消さない
            for carrier in r["carriers"].split(","):
                searched.add((carrier, r["depart_date"]))
        if r["total_jpy"] is None:
            continue  # 総額比較不可は別の節に出る
        status, notes = tf.fare_status(r, route)
        if status == tf.FAIL:
            continue
        rows.append({"kind": DETAIL, "date": r["depart_date"], "total": r["total_jpy"], "fare": r,
                     "notes": notes, "final": r["confidence"] == "final"})
    windows_active = any(tf.is_active(getattr(route, key)) for (leg, _), key in tf.WINDOW_KEYS.items()
                         if leg == direction)
    for leg in calendar_legs(calendar, route, inp):
        if (leg["direction"] != direction or leg["basis"] != ONE_WAY or not _in(win, leg["date"])
                or (leg["airline"], leg["date"]) in searched):
            continue
        rows.append({"kind": CALENDAR, "date": leg["date"], "total": leg["total"], "cal": leg,
                     "notes": ["시간 조건 충족 여부 미확인"] if windows_active else [], "final": False})
    rows.sort(key=lambda x: (x["total"], not x["final"], x["kind"] != DETAIL, x["date"]))
    return rows[:n]


def days_between(start: str, end: str) -> list[str]:
    """start~end(両端含む)の日付一覧(ISO 文字列)。"""
    s, e = date.fromisoformat(start), date.fromisoformat(end)
    return [(s + timedelta(days=i)).isoformat() for i in range((e - s).days + 1)]


def _days(win: tuple[str, str]) -> list[str]:
    return days_between(*win)


def build(passing: list, fares: list[dict], calendar: list[dict], route, log_dir: Path, top_n: int,
          direction_n: int, all_cands: list | None = None) -> dict:
    """レポートの表示データ。上段 = 入力日程だけ(①推奨組み合わせ・②出国・③帰国の片道)、
    下段 = 周辺日程を含む(④最安組み合わせ・⑤日付別の片道)。passing は総額順に並んだ条件内の候補(確定価格のみ)。"""
    inp = input_dates(log_dir, route)
    by_date = []
    for name in ("out", "back"):
        win, own = direction_window(route, inp, name), input_window(route, inp, name)
        if win is None:
            continue  # 片道旅程は帰国なし
        for d in _days(win):
            by_date.append({"direction": name, "date": d, "input": _in(own, d),
                            "rows": direction_rows(fares, calendar, route, inp, name, direction_n, (d, d))})
    sections = {}
    for name in ("out", "back"):
        win = input_window(route, inp, name)
        sections[name] = None if win is None else {
            "window": win, "rows": direction_rows(fares, calendar, route, inp, name, direction_n, win)}
    return {
        "input": inp,
        "top": [c for c in passing if is_input(c, inp, route)][:top_n],
        "out": sections["out"], "back": sections["back"],
        "neighbor": neighbor_top(passing, calendar, fares, route, inp, top_n, all_cands),
        "flex_windows": {name: direction_window(route, inp, name) for name in ("out", "back")},
        "by_date": by_date,
    }
