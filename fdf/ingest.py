"""結果 JSON を検証・円換算して DB に取り込む。"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from . import expire, fx
from .config import Config
from .validate import ValidationError, iso_jst, parse_dt, validate_fare, validate_sale


class IngestError(Exception):
    pass


def ingest(conn: sqlite3.Connection, cfg: Config, payload: dict, file_name: str, now: datetime,
           fx_fetcher: fx.Fetcher | None = None) -> dict:
    route_id = payload.get("route")
    if not route_id:
        raise IngestError("결과 JSON 에 route 가 없습니다")
    route = cfg.route(route_id)
    run_id = payload.get("run_id") or f"{route_id}-{now.strftime('%Y%m%d%H%M%S')}"
    if conn.execute("SELECT 1 FROM runs WHERE run_id=?", (run_id,)).fetchone():
        raise IngestError(f"이미 반영된 run_id 입니다: {run_id} (중복 반영 방지)")

    ret = cfg.settings["retention"]
    today = now.date()
    summary = {"run_id": run_id, "fares": 0, "duplicates": 0, "sales": 0, "rechecks": 0,
               "rejected": [], "failures": 0, "fx_notes": []}

    def reject(kind: str, ref: str, reason: str) -> None:
        summary["rejected"].append((kind, ref, reason))
        conn.execute("INSERT INTO rejections(run_id, kind, ref, reason) VALUES (?,?,?,?)", (run_id, kind, ref, reason))

    # 為替レート(必要通貨のみ)
    fx_cfg = cfg.settings["fx"]
    rates, notes = fx.get_rates(conn, fx_cfg["api_url"], fx_cfg["currencies"], ret["fx_max_age_days"], today, fx_fetcher)
    summary["fx_notes"] = notes

    def to_jpy(amount, currency):
        if amount is None:
            return None, None
        r = rates.get(currency)
        if not r:
            return None, None
        return round(amount * r[0]), r[1]

    # セール(運賃が sale_id を参照するので先に処理)
    for raw in payload.get("sales", []):
        ref = str(raw.get("sale_id") or raw.get("name") or "?")
        try:
            s = validate_sale(raw, today)
        except ValidationError as e:
            reject("sale", ref, str(e))
            continue
        s["from_price_jpy"], _ = to_jpy(s["from_price"], s["currency"])
        existing = conn.execute("SELECT first_seen FROM sales WHERE sale_id=?", (s["sale_id"],)).fetchone()
        first_seen = existing["first_seen"] if existing else iso_jst(now)
        conn.execute(
            """INSERT OR REPLACE INTO sales(sale_id, route_id, airline, name, market, sale_start, sale_end,
               travel_start, travel_end, covers_route, from_price, currency, from_price_jpy, source_url, official,
               status, first_seen, verified_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (s["sale_id"], route_id, s["airline"], s["name"], s["market"], s["sale_start"], s["sale_end"],
             s["travel_start"], s["travel_end"], s["covers_route"], s["from_price"], s["currency"],
             s["from_price_jpy"], s["source_url"], s["official"], s["status"], first_seen, s["verified_at"]))
        summary["sales"] += 1

    # 既存セールの再確認結果
    for rc in payload.get("sale_rechecks", []):
        sid = rc.get("sale_id")
        result = rc.get("result")
        row = conn.execute("SELECT sale_end FROM sales WHERE sale_id=?", (sid,)).fetchone()
        if not row:
            reject("recheck", str(sid), "DB 에 없는 sale_id")
            continue
        try:
            checked = parse_dt(rc.get("checked_at"), "checked_at")
        except ValidationError as e:
            reject("recheck", str(sid), str(e))
            continue
        if result == "confirmed":
            conn.execute("UPDATE sales SET verified_at=? WHERE sale_id=?", (iso_jst(checked), sid))
        elif result == "ended":
            conn.execute("UPDATE sales SET status='ended', sale_end=COALESCE(sale_end, ?), verified_at=? WHERE sale_id=?",
                         (checked.date().isoformat(), iso_jst(checked), sid))
        elif result == "not_found":
            # 出典で確認できないセールは誤情報として残さない
            expire.delete_sales(conn, [sid])
        else:
            reject("recheck", str(sid), f"result 값 오류: {result!r}")
            continue
        summary["rechecks"] += 1

    # セールページ URL の生存記録
    for src in payload.get("sources", []):
        url = src.get("url")
        if not (isinstance(url, str) and url.startswith(("http://", "https://")) and src.get("airline")):
            reject("source", str(url), "url 또는 airline 누락")
            continue
        if src.get("ok", True):
            conn.execute(
                """INSERT INTO sources(url, airline, market, kind, last_ok_at, fail_count) VALUES (?,?,?,?,?,0)
                   ON CONFLICT(url) DO UPDATE SET last_ok_at=excluded.last_ok_at, fail_count=0,
                   airline=excluded.airline, market=excluded.market, kind=excluded.kind""",
                (url, src["airline"], src.get("market", "OTHER"), src.get("kind", "sale_page"), iso_jst(now)))
        else:
            conn.execute("UPDATE sources SET fail_count = fail_count + 1 WHERE url=?", (url,))

    # 運賃
    for i, raw in enumerate(payload.get("fares", [])):
        ref = f"#{i + 1} {raw.get('site', '?')} {raw.get('depart_date', '')}"
        try:
            f = validate_fare(raw, route, now, ret["snippet_max_age_days"])
        except ValidationError as e:
            reject("fare", ref, str(e))
            continue
        warnings = f["warnings"]
        f["price_jpy"], f["fx_date"] = to_jpy(f["price"], f["currency"])
        f["baggage_fee_jpy"], _ = to_jpy(f["baggage_fee"], f["currency"])
        if f["price_jpy"] is None:
            warnings.append(f"{f['currency']} 환율 없음 → 엔화 환산 불가")
            total = None
        elif route.baggage_kg <= 0 or f["baggage_included"] == 1:
            total = f["price_jpy"]
        elif f["baggage_fee_jpy"] is not None:
            total = f["price_jpy"] + f["baggage_fee_jpy"]
        else:
            warnings.append("수하물 요금 미확인")
            total = None
        if f["sale_id"] and not conn.execute("SELECT 1 FROM sales WHERE sale_id=?", (f["sale_id"],)).fetchone():
            warnings.append(f"알 수 없는 sale_id {f['sale_id']} 연결 해제")
            f["sale_id"] = None

        dup = conn.execute(
            """SELECT 1 FROM fares WHERE route_id=? AND market=? AND site=? AND trip=? AND direction=?
               AND depart_date=? AND COALESCE(return_date,'')=? AND COALESCE(flight_nos,'')=? AND price=? AND currency=?
               AND substr(observed_at,1,10)=?""",
            (route_id, f["market"], f["site"], f["trip"], f["direction"], f["depart_date"], f["return_date"] or "",
             f["flight_nos"] or "", f["price"], f["currency"], f["observed_at"][:10])).fetchone()
        if dup:
            summary["duplicates"] += 1
            continue
        conn.execute(
            """INSERT INTO fares(run_id, route_id, market, site, site_type, source_url, source_date, observed_at,
               confidence, trip, direction, depart_date, return_date, itinerary_key, carriers, flight_nos, stops, via,
               self_transfer, segments_json, price, currency, price_jpy, baggage_included, baggage_fee,
               baggage_fee_jpy, total_jpy, fx_date, sale_id, warnings)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, route_id, f["market"], f["site"], f["site_type"], f["source_url"], f["source_date"],
             f["observed_at"], f["confidence"], f["trip"], f["direction"], f["depart_date"], f["return_date"],
             f["itinerary_key"], f["carriers"], f["flight_nos"], f["stops"], f["via"], f["self_transfer"],
             json.dumps(f["segments"], ensure_ascii=False), f["price"], f["currency"], f["price_jpy"],
             f["baggage_included"], f["baggage_fee"], f["baggage_fee_jpy"], total, f["fx_date"], f["sale_id"],
             json.dumps(warnings, ensure_ascii=False)))
        summary["fares"] += 1

    # 調査できなかった対象(黙って欠落させない)
    for fl in payload.get("failures", []):
        conn.execute("INSERT INTO failures(run_id, target, reason) VALUES (?,?,?)",
                     (run_id, str(fl.get("target", "?")), str(fl.get("reason", "?"))))
        summary["failures"] += 1

    conn.execute(
        "INSERT INTO runs(run_id, route_id, started_at, ingested_at, file, accepted_fares, accepted_sales, rejected) VALUES (?,?,?,?,?,?,?,?)",
        (run_id, route_id, payload.get("run_started_at"), iso_jst(now), file_name, summary["fares"], summary["sales"],
         len(summary["rejected"])))
    conn.commit()
    summary["expire"] = expire.run(conn, ret, today, now)
    return summary
