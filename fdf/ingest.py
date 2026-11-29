"""search_log/<実行フォルダ> の results.json を検証・円換算し、運賃は同じフォルダに保存する。

運賃は DB に蓄積しない(毎回最新を検索する方針)。DB にはセール・セールページ URL・為替レートだけを残す。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from . import expire, fx, report
from .config import Config, make_route
from .validate import ValidationError, iso_jst, parse_dt, validate_fare, validate_sale


class IngestError(Exception):
    pass


def _read_json(path: Path) -> dict:
    if not path.exists():
        raise IngestError(f"파일이 없습니다: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def load_route(cfg: Config, log_dir: Path):
    params = _read_json(log_dir / "params.json")
    params.pop("return_date_base", None)
    return make_route(cfg, params)


def ingest(conn: sqlite3.Connection, cfg: Config, log_dir: Path, now: datetime,
           fx_fetcher: fx.Fetcher | None = None, log_root: Path | None = None) -> dict:
    log_dir = Path(log_dir)
    if (log_dir / "summary.json").exists():
        raise IngestError(f"이미 반영된 실행입니다: {log_dir.name} (중복 반영 방지)")
    route = load_route(cfg, log_dir)
    payload = _read_json(log_dir / "results.json")
    ret = cfg.settings["retention"]
    today = now.date()
    rejected: list[tuple[str, str, str]] = []

    def reject(kind: str, ref: str, reason: str) -> None:
        rejected.append((kind, ref, reason))

    fx_cfg = cfg.settings["fx"]
    rates, fx_notes = fx.get_rates(conn, fx_cfg["api_url"], fx_cfg["currencies"], ret["fx_max_age_days"], today, fx_fetcher)

    def to_jpy(amount, currency):
        if amount is None:
            return None, None
        r = rates.get(currency)
        return (round(amount * r[0]), r[1]) if r else (None, None)

    # セール(DB に蓄積: 特価時期の履歴として使う)
    n_sales = 0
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
            (s["sale_id"], route.key, s["airline"], s["name"], s["market"], s["sale_start"], s["sale_end"],
             s["travel_start"], s["travel_end"], s["covers_route"], s["from_price"], s["currency"],
             s["from_price_jpy"], s["source_url"], s["official"], s["status"], first_seen, s["verified_at"]))
        n_sales += 1

    # 既存セールの再確認結果
    n_rechecks = 0
    for rc in payload.get("sale_rechecks", []):
        sid = rc.get("sale_id")
        if not conn.execute("SELECT 1 FROM sales WHERE sale_id=?", (sid,)).fetchone():
            reject("recheck", str(sid), "DB 에 없는 sale_id")
            continue
        try:
            checked = parse_dt(rc.get("checked_at"), "checked_at")
        except ValidationError as e:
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

    # 運賃(この実行フォルダにだけ保存)
    fares: list[dict] = []
    seen: set[tuple] = set()
    duplicates = 0
    for i, raw in enumerate(payload.get("fares", [])):
        ref = f"#{i + 1} {raw.get('site', '?')} {raw.get('depart_date', '')}"
        try:
            f = validate_fare(raw, route, now, ret["snippet_max_age_days"])
        except ValidationError as e:
            reject("fare", ref, str(e))
            continue
        warnings = f.pop("warnings")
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
        key = (f["market"], f["site"], f["trip"], f["direction"], f["depart_date"], f["return_date"],
               f["flight_nos"], f["price"], f["currency"])
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        f["segments_json"] = json.dumps(f.pop("segments"), ensure_ascii=False)
        f["total_jpy"] = total
        f["warnings"] = json.dumps(warnings, ensure_ascii=False)
        f["id"] = len(fares)
        fares.append(f)
    conn.commit()

    failures = [{"target": str(x.get("target", "?")), "reason": str(x.get("reason", "?"))}
                for x in payload.get("failures", [])]
    expired = expire.run(conn, ret, today, now)

    (log_dir / "fares.json").write_text(json.dumps(fares, ensure_ascii=False, indent=2), encoding="utf-8")
    text, best = report.build_from_log(conn, cfg, route, log_dir, fares, failures, rejected, now, log_root)
    (log_dir / "report.md").write_text(text, encoding="utf-8")
    summary = {
        "log_dir": log_dir.name, "key": route.key, "ingested_at": iso_jst(now),
        "depart_start": route.depart_start, "depart_end": route.depart_end, "trip": route.trip,
        "stay_nights": [route.stay_min_nights, route.stay_max_nights],
        "fares": len(fares), "duplicates": duplicates, "sales": n_sales, "rechecks": n_rechecks,
        "rejected": rejected, "failures": len(failures), "fx_notes": fx_notes, "expire": expired,
        "best_total_jpy": best,
    }
    (log_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary
