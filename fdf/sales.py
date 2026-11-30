"""セール(特価)・セールページ URL の取り込みと為替換算。運賃検索モードと特価確認モードで共用する。"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime
from typing import Callable

from . import expire, fx
from .config import KEY_RE, Config
from .validate import ValidationError, as_items, iso_jst, parse_dt, validate_sale

ALL_ROUTES = "*"  # 路線に依らない(航空会社全体の)セール

Reject = Callable[[str, str, str], None]


def make_converter(conn: sqlite3.Connection, cfg: Config, today: date, fx_fetcher: fx.Fetcher | None = None):
    """(金額, 通貨) → (円, レート日付) の変換関数と為替の注意メッセージを返す。"""
    ret, fx_cfg = cfg.settings["retention"], cfg.settings["fx"]
    rates, notes = fx.get_rates(conn, fx_cfg["api_url"], fx_cfg["currencies"], ret["fx_max_age_days"], today, fx_fetcher)

    def to_jpy(amount, currency):
        if amount is None:
            return None, None
        r = rates.get(currency)
        return (round(amount * r[0]), r[1]) if r else (None, None)

    return to_jpy, notes


def apply_sales(conn: sqlite3.Connection, payload: dict, default_route: str, now: datetime,
                to_jpy, reject: Reject) -> tuple[int, int]:
    """sales / sale_rechecks / sources を DB に反映し、(保存したセール数, 再確認数) を返す。"""
    today = now.date()
    n_sales = 0
    for raw in as_items(payload, "sales", reject):
        if not isinstance(raw, dict):
            reject("sale", "?", f"특가 항목이 객체가 아님: {raw!r}")
            continue
        ref = str(raw.get("sale_id") or raw.get("name") or "?")
        route_key = raw.get("route_key") or default_route
        if route_key != ALL_ROUTES and not KEY_RE.match(str(route_key)):
            reject("sale", ref, f"route_key 는 '*' 또는 'TYO-BKK' 형식이어야 합니다: {route_key!r}")
            continue
        try:
            s = validate_sale(raw, today)
        except ValidationError as e:
            reject("sale", ref, str(e))
            continue
        except (TypeError, AttributeError, KeyError, ValueError) as e:
            reject("sale", ref, f"형식 오류({type(e).__name__}): {e}")
            continue
        if not all(isinstance(s[k], str) for k in ("sale_id", "airline", "name")):
            reject("sale", ref, "sale_id·airline·name 은 문자열이어야 합니다")
            continue
        s["from_price_jpy"], _ = to_jpy(s["from_price"], s["currency"])
        existing = conn.execute("SELECT first_seen FROM sales WHERE sale_id=?", (s["sale_id"],)).fetchone()
        first_seen = existing["first_seen"] if existing else iso_jst(now)
        conn.execute(
            """INSERT OR REPLACE INTO sales(sale_id, route_id, airline, name, market, sale_start, sale_end,
               travel_start, travel_end, covers_route, from_price, currency, from_price_jpy, source_url, official,
               status, first_seen, verified_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (s["sale_id"], route_key, s["airline"], s["name"], s["market"], s["sale_start"], s["sale_end"],
             s["travel_start"], s["travel_end"], s["covers_route"], s["from_price"], s["currency"],
             s["from_price_jpy"], s["source_url"], s["official"], s["status"], first_seen, s["verified_at"]))
        n_sales += 1

    n_rechecks = 0
    for rc in as_items(payload, "sale_rechecks", reject):
        if not isinstance(rc, dict) or not isinstance(rc.get("sale_id"), str):
            reject("recheck", "?", f"재확인 항목 형식 오류: {rc!r}")
            continue
        sid = rc.get("sale_id")
        if not conn.execute("SELECT 1 FROM sales WHERE sale_id=?", (sid,)).fetchone():
            reject("recheck", str(sid), "DB 에 없는 sale_id")
            continue
        try:
            checked = parse_dt(rc.get("checked_at"), "checked_at")
        except (ValidationError, TypeError, ValueError) as e:
            reject("recheck", str(sid), str(e))
            continue
        result = rc.get("result")
        if result == "confirmed":
            conn.execute("UPDATE sales SET verified_at=? WHERE sale_id=?", (iso_jst(checked), sid))
        elif result == "ended":
            conn.execute("UPDATE sales SET status='ended', sale_end=COALESCE(sale_end, ?), verified_at=? WHERE sale_id=?",
                         (checked.date().isoformat(), iso_jst(checked), sid))
        elif result == "not_found":
            expire.delete_sales(conn, [sid])  # 出典で確認できないセールは誤情報として残さない
        else:
            reject("recheck", str(sid), f"result 값 오류: {result!r}")
            continue
        n_rechecks += 1

    for src in as_items(payload, "sources", reject):
        if not isinstance(src, dict):
            reject("source", "?", f"출처 항목이 객체가 아님: {src!r}")
            continue
        url = src.get("url")
        if not (isinstance(url, str) and url.startswith(("http://", "https://")) and isinstance(src.get("airline"), str)
                and src.get("airline")):
            reject("source", str(url), "url 또는 airline 누락")
            continue
        if src.get("ok", True):
            conn.execute(
                """INSERT INTO sources(url, airline, market, kind, last_ok_at, fail_count) VALUES (?,?,?,?,?,0)
                   ON CONFLICT(url) DO UPDATE SET last_ok_at=excluded.last_ok_at, fail_count=0,
                   airline=excluded.airline, market=excluded.market, kind=excluded.kind""",
                (url, src["airline"], str(src.get("market", "OTHER")), str(src.get("kind", "sale_page")), iso_jst(now)))
        else:
            conn.execute("UPDATE sources SET fail_count = fail_count + 1 WHERE url=?", (url,))
    conn.commit()
    return n_sales, n_rechecks
