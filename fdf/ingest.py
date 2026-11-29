"""search_log/<実行フォルダ> の results.json を検証・円換算し、運賃は同じフォルダに保存する。

運賃は DB に蓄積しない(毎回最新を検索する方針)。DB にはセール・セールページ URL・為替レートだけを残す。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from . import expire, fx, report, sales
from .config import Config, make_route
from .validate import ValidationError, iso_jst, validate_fare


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


def normalize_fares(payload: dict, route, now: datetime, snippet_max_age_days: int, to_jpy,
                    reject) -> tuple[list[dict], int]:
    """運賃を検証・円換算・総額計算して並べる(DB にもファイルにも書かない)。(運賃リスト, 重複数) を返す。"""
    fares: list[dict] = []
    seen: set[tuple] = set()
    duplicates = 0
    for i, raw in enumerate(payload.get("fares", [])):
        ref = f"#{i + 1} {raw.get('site', '?')} {raw.get('depart_date', '')}"
        try:
            f = validate_fare(raw, route, now, snippet_max_age_days)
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
               f["flight_nos"], f["price"], f["currency"], f["fare_brand"])
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        f["segments_json"] = json.dumps(f.pop("segments"), ensure_ascii=False)
        f["total_jpy"] = total
        f["warnings"] = json.dumps(warnings, ensure_ascii=False)
        f["id"] = len(fares)
        fares.append(f)
    return fares, duplicates


def preview(conn: sqlite3.Connection, cfg: Config, log_dir: Path, now: datetime,
            fx_fetcher: fx.Fetcher | None = None) -> dict:
    """results.json を検証して仮の TOP N と最終確認対象を返す。DB のセール・ファイルは変更しない(為替キャッシュのみ)。"""
    log_dir = Path(log_dir)
    route = load_route(cfg, log_dir)
    payload = _read_json(log_dir / "results.json")
    rejected: list[tuple[str, str, str]] = []
    to_jpy, fx_notes = sales.make_converter(conn, cfg, now.date(), fx_fetcher)
    fares, duplicates = normalize_fares(payload, route, now, cfg.settings["retention"]["snippet_max_age_days"],
                                        to_jpy, lambda k, r, why: rejected.append((k, r, why)))
    rep = cfg.settings["report"]
    top = report.rank(fares, route)[: rep["top_n"]]
    targets = [c for c in top if not c.final][: rep["verify_top_n"]]
    return {
        "top": [report.describe(i + 1, c, route) for i, c in enumerate(top)],
        "verify_targets": [report.describe(top.index(c) + 1, c, route) for c in targets],
        "rejected": rejected, "duplicates": duplicates, "fx_notes": fx_notes,
    }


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

    to_jpy, fx_notes = sales.make_converter(conn, cfg, today, fx_fetcher)
    # セール(DB に蓄積: 特価時期の履歴として使う)・再確認・セールページ URL
    n_sales, n_rechecks = sales.apply_sales(conn, payload, route.key, now, to_jpy, reject)
    # 運賃(この実行フォルダにだけ保存)
    fares, duplicates = normalize_fares(payload, route, now, ret["snippet_max_age_days"], to_jpy, reject)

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
