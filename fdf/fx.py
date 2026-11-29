"""無料為替 API (Frankfurter v2) から円換算レートを取得する。"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta
from typing import Callable
from urllib.request import Request, urlopen

Fetcher = Callable[[str, list[str]], tuple[str, dict[str, float]]]


def fetch_frankfurter(api_url: str, currencies: list[str], timeout: int = 15) -> tuple[str, dict[str, float]]:
    """base=JPY で取得し、1外貨あたりの円 (1/rate) を返す。"""
    quotes = ",".join(c for c in currencies if c != "JPY")
    req = Request(f"{api_url}?base=JPY&quotes={quotes}", headers={"User-Agent": "flight-deal-finder"})
    with urlopen(req, timeout=timeout) as resp:
        data = json.load(resp)
    rates: dict[str, float] = {}
    rate_date = ""
    for row in data:
        if row.get("rate"):
            rates[row["quote"]] = 1.0 / float(row["rate"])
            rate_date = row.get("date", rate_date)
    if not rates:
        raise ValueError("환율 API 응답에 rate 가 없습니다")
    return rate_date, rates


def get_rates(
    conn: sqlite3.Connection,
    api_url: str,
    currencies: list[str],
    max_age_days: int,
    today: date,
    fetcher: Fetcher | None = None,
) -> tuple[dict[str, tuple[float, str]], list[str]]:
    """{通貨: (円/単位, レート日付)} と注意メッセージを返す。JPY は常に 1。

    API 失敗時は max_age_days 以内の保存レートで代替し、それも無ければ欠落させる(推定値は入れない)。
    """
    notes: list[str] = []
    fetcher = fetcher or (lambda url, cur: fetch_frankfurter(url, cur))
    result: dict[str, tuple[float, str]] = {"JPY": (1.0, today.isoformat())}
    try:
        rate_date, rates = fetcher(api_url, currencies)
        for cur, v in rates.items():
            conn.execute(
                "INSERT OR REPLACE INTO fx_rates(date, currency, jpy_per_unit) VALUES (?,?,?)",
                (rate_date, cur, v),
            )
            result[cur] = (v, rate_date)
        conn.commit()
    except Exception as e:  # ネットワーク失敗は保存レートで代替し、理由を残す
        notes.append(f"환율 API 실패: {e}")
    cutoff = (today - timedelta(days=max_age_days)).isoformat()
    for cur in currencies:
        if cur in result:
            continue
        row = conn.execute(
            "SELECT date, jpy_per_unit FROM fx_rates WHERE currency=? AND date>=? ORDER BY date DESC LIMIT 1",
            (cur, cutoff),
        ).fetchone()
        if row:
            result[cur] = (row["jpy_per_unit"], row["date"])
            notes.append(f"{cur}: 저장된 {row['date']} 환율로 대체")
        else:
            notes.append(f"{cur}: 사용할 수 있는 환율 없음 → 엔화 환산 불가")
    return result, notes
