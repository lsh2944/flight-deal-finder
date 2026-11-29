"""期限切れ・未検証データの整理。ゴミデータや誤情報を残さないためのルールを一か所にまとめる。"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta

from .validate import iso_jst


def run(conn: sqlite3.Connection, retention: dict, today: date, now: datetime) -> dict[str, int]:
    counts: dict[str, int] = {}

    def exe(key: str, sql: str, params: tuple = ()) -> None:
        counts[key] = counts.get(key, 0) + conn.execute(sql, params).rowcount

    t = today.isoformat()
    # 終了日を過ぎたセールは「終了」にし、進行中一覧から外す(検証済みの履歴としては残す)
    exe("sales_ended", "UPDATE sales SET status='ended' WHERE sale_end IS NOT NULL AND sale_end < ? AND status != 'ended'", (t,))
    exe("sales_started", "UPDATE sales SET status='active' WHERE status='upcoming' AND sale_start IS NOT NULL AND sale_start <= ?", (t,))

    # 終了日不明で一定期間再確認できなかったセールは削除
    ttl_cut = iso_jst(now - timedelta(days=retention["sale_unknown_end_ttl_days"]))
    stale = [r["sale_id"] for r in conn.execute(
        "SELECT sale_id FROM sales WHERE sale_end IS NULL AND status != 'ended' AND verified_at < ?", (ttl_cut,))]
    counts["sales_deleted_unverified"] = delete_sales(conn, stale)

    # 古すぎる終了済みセール履歴
    hist_cut = (today - timedelta(days=365 * retention["sale_history_years"])).isoformat()
    old = [r["sale_id"] for r in conn.execute(
        "SELECT sale_id FROM sales WHERE status='ended' AND COALESCE(sale_end, sale_start) < ?", (hist_cut,))]
    counts["sales_deleted_old"] = delete_sales(conn, old)

    # 運賃履歴の保存期限
    fare_cut = iso_jst(now - timedelta(days=retention["fare_history_days"]))
    exe("fares_deleted_old", "DELETE FROM fares WHERE observed_at < ?", (fare_cut,))
    old_runs = [r["run_id"] for r in conn.execute("SELECT run_id FROM runs WHERE ingested_at < ?", (fare_cut,))]
    for rid in old_runs:
        conn.execute("DELETE FROM rejections WHERE run_id=?", (rid,))
        conn.execute("DELETE FROM failures WHERE run_id=?", (rid,))
        conn.execute("DELETE FROM runs WHERE run_id=?", (rid,))

    # 連続で失敗したセールページ URL
    exe("sources_deleted", "DELETE FROM sources WHERE fail_count >= ?", (retention["source_max_failures"],))
    conn.commit()
    return counts


def delete_sales(conn: sqlite3.Connection, sale_ids: list[str]) -> int:
    for sid in sale_ids:
        conn.execute("UPDATE fares SET sale_id=NULL WHERE sale_id=?", (sid,))
        conn.execute("DELETE FROM sales WHERE sale_id=?", (sid,))
    return len(sale_ids)
