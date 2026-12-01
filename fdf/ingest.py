"""search_log/<実行フォルダ> の results.json を検証・円換算し、運賃は同じフォルダに保存する。

運賃は DB に蓄積しない(毎回最新を検索する方針)。DB にはセール・セールページ URL・為替レートだけを残す。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from . import expire, fx, hub, report, sales
from . import views as vw
from .config import KEY_RE, Config, make_route
from .validate import (CONFIDENCE_ORDER, HUB_LEGS, ValidationError, as_items, failures_of, iso_jst, validate_calendar, validate_fare,
                       validate_hub_leg, validate_pruned)


class IngestError(Exception):
    pass


def _read_json(path: Path) -> dict:
    if not path.exists():
        raise IngestError(f"파일이 없습니다: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _read_results(log_dir: Path) -> dict:
    """results.json を読む。最上位がオブジェクトでなければ summary を作る前に止める(直して再実行できる)。"""
    payload = _read_json(log_dir / "results.json")
    if not isinstance(payload, dict):
        raise IngestError(f"results.json 최상위가 객체가 아님: {type(payload).__name__}")
    return payload


def load_route(cfg: Config, log_dir: Path):
    params = _read_json(log_dir / "params.json")
    params.pop("return_date_base", None)
    return make_route(cfg, params)


def normalize_fares(payload: dict, route, now: datetime, snippet_max_age_days: int, to_jpy,
                    reject, key: str = "fares", validator=validate_fare, kind: str = "fare") -> tuple[list[dict], int]:
    """運賃を検証・円換算・総額計算して並べる(DB にもファイルにも書かない)。(運賃リスト, 重複数) を返す。

    区間航空券(key="hub_legs", validator=validate_hub_leg)も同じ規則(為替・重複・手荷物総額)で正規化する。"""
    fares: list[dict] = []
    seen: dict[tuple, int] = {}
    duplicates = 0
    for i, raw in enumerate(as_items(payload, key, reject)):
        ref = f"#{i + 1} {raw.get('site', '?')} {raw.get('depart_date', '')}" if isinstance(raw, dict) else f"#{i + 1}"
        try:
            f = validator(raw, route, now, snippet_max_age_days)
        except ValidationError as e:
            reject(kind, ref, str(e))
            continue
        except (TypeError, AttributeError, KeyError, ValueError) as e:
            # 想定外の形でも1件の拒否にとどめ、実行全体を止めない
            reject(kind, ref, f"형식 오류({type(e).__name__}): {e}")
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
        dup_key = (f["market"], f["site"], f["trip"], f["direction"], f["depart_date"], f["return_date"],
               f["flight_nos"], f["price"], f["currency"], f["fare_brand"], f.get("leg"))
        f["segments_json"] = json.dumps(f.pop("segments"), ensure_ascii=False)
        f["total_jpy"] = total
        f["warnings"] = json.dumps(warnings, ensure_ascii=False)
        if dup_key in seen:
            # 同じ便・価格の重複: 先着ではなく確認段階が高い記録(同じなら後の観測)を残す
            duplicates += 1
            idx = seen[dup_key]
            kept = fares[idx]
            better = _observation_rank(f) > _observation_rank(kept)
            winner, loser = (f, kept) if better else (kept, f)
            if winner.get("baggage_allowance") != loser.get("baggage_allowance"):
                w = json.loads(winner["warnings"])
                note = "같은 편·가격의 다른 기록과 수하물 허용량이 다름"
                if note not in w:
                    w.append(note)
                winner["warnings"] = json.dumps(w, ensure_ascii=False)
            winner["id"] = idx
            fares[idx] = winner
            continue
        seen[dup_key] = len(fares)
        f["id"] = len(fares)
        fares.append(f)
    return fares, duplicates




def _observation_rank(f: dict) -> tuple:
    return (CONFIDENCE_ORDER.get(f["confidence"], -1), f["observed_at"])


def normalize_calendar(payload: dict, to_jpy, reject) -> list[dict]:
    """運賃カレンダーの日別最安を検証・円換算する(周辺日程の比較用)。不正な項目だけ拒否する。"""
    out = []
    for raw in as_items(payload, "calendar", reject):
        ref = f"{raw.get('airline', '?')} {raw.get('date', '')}" if isinstance(raw, dict) else "?"
        try:
            e = validate_calendar(raw)
        except (ValidationError, TypeError, AttributeError, KeyError, ValueError) as ex:
            reject("달력", ref, str(ex))
            continue
        e["price_jpy"], _ = to_jpy(e["price"], e["currency"])
        out.append(e)
    return out


def carrier_check_of(payload: dict, reject) -> list[str] | None:
    """運航航空会社の確認記録。確認した(checked: true)なら出典 URL 一覧、していなければ None。"""
    cc = payload.get("carrier_check")
    if cc is None:
        return None
    if not isinstance(cc, dict) or not isinstance(cc.get("checked"), bool):
        reject("carrier_check", "?", f"carrier_check 형식 오류(checked 는 true/false): {cc!r}")
        return None
    if not cc["checked"]:
        return None
    urls = cc.get("source_urls") or []
    if not isinstance(urls, list) or not all(isinstance(u, str) and u.startswith(("http://", "https://")) for u in urls):
        reject("carrier_check", "?", f"source_urls 는 URL 배열이어야 합니다: {urls!r}")
        return None
    if not urls:
        reject("carrier_check", "?", "운항 항공사 확인 출처(source_urls)가 없음 → 확인한 것으로 기록하지 않음")
        return None
    return urls


def normalize_hub_legs(payload: dict, route, now: datetime, snippet_max_age_days: int, to_jpy,
                       reject) -> tuple[list[dict] | None, int]:
    """区間航空券(hub_legs)を運賃と同じ規則で正規化する。(区間航空券, 重複数) を返す。
    results.json に hub_legs が無ければ (None, 0)(旧形式と同じ出力)。"""
    if not isinstance(payload, dict) or "hub_legs" not in payload:
        return None, 0
    return normalize_fares(payload, route, now, snippet_max_age_days, to_jpy, reject,
                           key="hub_legs", validator=validate_hub_leg, kind="구간 항공권")


def hub_carrier_check_of(payload: dict, route, reject) -> dict[str, list[str]] | None:
    """区間の路線キー(例 TYO-SEL)ごとの運航航空会社確認記録 {key: 出典 URL 一覧}。無ければ None。

    次回の prepare が区間の路線キーでも carrier_recheck_days の再利用判定に使う(本路線の carrier_check と同じ考え方)。"""
    if not isinstance(payload, dict) or payload.get("hub_carrier_check") is None:
        return None
    allowed = {h["key"] for h in hub.hub_keys(route)}
    out: dict[str, list[str]] = {}
    for x in as_items(payload, "hub_carrier_check", reject):
        key = x.get("key") if isinstance(x, dict) else None
        urls = x.get("source_urls") if isinstance(x, dict) else None
        if not isinstance(key, str) or not KEY_RE.match(key) or key not in allowed:
            reject("hub_carrier_check", str(key), f"구간 노선키가 이번 실행의 구간 노선키 {sorted(allowed)} 가 아님: {x!r}")
            continue
        if (not isinstance(urls, list) or not urls
                or not all(isinstance(u, str) and u.startswith(("http://", "https://")) for u in urls)):
            reject("hub_carrier_check", key, f"source_urls 는 URL 1개 이상의 배열이어야 합니다: {urls!r}")
            continue
        out[key] = urls
    return out


def normalize_pruned(payload: dict, to_jpy, reject, adults: int = 1, trip: str = "round") -> list[dict]:
    """下限による省略記録を検証・円換算する。不正な項目だけ拒否し、実行は止めない。

    lower_bound はカレンダーの大人 1 人分なので、総額(大人 N 人分)と比べる lower_jpy は ×N で保存する。
    片道の省略(out/back)は反対方向の確定片道総額 pair_total_jpy(大人 N 人分・円)も足す。
    区間航空券の省略(out1/out2/back1/back2)は同じ方向のもう一方の区間 + 反対方向の確定片道(大人 N 人分)を足す(×N しない)。"""
    out = []
    for raw in as_items(payload, "pruned", reject):
        ref = str(raw.get("airline", "?")) if isinstance(raw, dict) else "?"
        try:
            p = validate_pruned(raw)
            if trip == "one-way" and p["category"] in ("back1", "back2"):
                raise ValidationError(f"편도 노선에는 오는 편 구간({p['category']})이 없음")
            if trip == "one-way" and p["pair_total_jpy"] is not None and p["category"] not in HUB_LEGS:
                # 片道旅程は反対方向と組み合わせないので、反対方向の金額を足した下限は記録の取り違え
                # (区間航空券は同じ方向のもう一方の区間の金額を足すので可)
                raise ValidationError("편도 노선의 생략 기록에는 pair_total_jpy 를 넣지 않음")
        except (ValidationError, TypeError, AttributeError, KeyError, ValueError) as e:
            reject("생략 기록", ref, str(e))
            continue
        per_person, _ = to_jpy(p["lower_bound"], p["currency"])
        p["lower_jpy"] = None if per_person is None else per_person * adults + (p["pair_total_jpy"] or 0)
        out.append(p)
    return out


def preview(conn: sqlite3.Connection, cfg: Config, log_dir: Path, now: datetime,
            fx_fetcher: fx.Fetcher | None = None) -> dict:
    """results.json を検証して仮の推奨組み合わせ TOP N・方向別 TOP・最終確認対象を返す。DB のセール・ファイルは変更しない(為替キャッシュのみ)。"""
    log_dir = Path(log_dir)
    route = load_route(cfg, log_dir)
    payload = _read_results(log_dir)
    rejected: list[tuple[str, str, str]] = []
    to_jpy, fx_notes = sales.make_converter(conn, cfg, now.date(), fx_fetcher)
    fares, duplicates = normalize_fares(payload, route, now, cfg.settings["retention"]["snippet_max_age_days"],
                                        to_jpy, lambda k, r, why: rejected.append((k, r, why)))
    hub_legs, hub_dups = normalize_hub_legs(payload, route, now, cfg.settings["retention"]["snippet_max_age_days"],
                                            to_jpy, lambda k, r, why: rejected.append((k, r, why)))
    duplicates += hub_dups  # 区間航空券の重複も数える(hub_legs が無ければ 0 で従来と同じ)
    calendar = normalize_calendar(payload, to_jpy, lambda k, r, why: rejected.append((k, r, why)))
    rep = cfg.settings["report"]
    # 区間航空券の直接乗り継ぎ組み合わせ(合成片道)を既存の片道と同じ計算に入れる(レポートと同じ)
    hub_rows, hub_info = hub.combine(hub_legs, route) if hub_legs is not None else ([], None)
    fares = fares + hub_rows
    passing = report.rank(fares, route)
    all_cands = report.build_candidates([r for r in fares if r["total_jpy"] is not None], route)
    views = vw.build(passing, fares, calendar, route, log_dir, rep["top_n"], report.direction_top_n(rep), all_cands)
    combo = views["top"]
    targets = [c for c in combo if not c.final][: rep["verify_top_n"]]
    out = {
        # ①推奨組み合わせ TOP N(入力日程・確定価格のみ)。N 位の総額 = カレンダー下限で詳細検索を省略する基準(N 件未満なら null = 省略しない)
        "combo_top": [report.describe(i + 1, c, route) for i, c in enumerate(combo)],
        "combo_threshold_jpy": combo[-1].total if len(combo) >= rep["top_n"] else None,
        "out_top": [report.describe_row(i + 1, row, route) for i, row in enumerate(views["out"]["rows"])],
        "back_top": ([] if views["back"] is None
                     else [report.describe_row(i + 1, row, route) for i, row in enumerate(views["back"]["rows"])]),
        "verify_targets": [report.describe(combo.index(c) + 1, c, route) for c in targets],
        "rejected": rejected, "duplicates": duplicates, "fx_notes": fx_notes,
    }
    if hub_legs is not None:
        # 区間ごとの確定最安(入力日程、2 番目の区間は翌日を含む)= 区間の省略下限の相手金額(pair)。組み合わせ不可も件数で出す
        out["hub"] = {
            "leg_best": hub.leg_best(hub_legs, route, views["input"], vw.input_window),
            "combined": hub_info["combined"], "out_of_rule_pairs": hub_info["out_of_rule"],
            "no_time": len(hub_info["no_time"]), "same_flight_dropped": hub_info["same_flight"],
            "no_time_legs": [f"{x['leg']} {report.flights_text(x)} {x['depart_date']} ({why})"
                             for x, why in hub_info["no_time"]],
        }
    return out


def ingest(conn: sqlite3.Connection, cfg: Config, log_dir: Path, now: datetime,
           fx_fetcher: fx.Fetcher | None = None, log_root: Path | None = None) -> dict:
    log_dir = Path(log_dir)
    if (log_dir / "summary.json").exists():
        raise IngestError(f"이미 반영된 실행입니다: {log_dir.name} (중복 반영 방지)")
    route = load_route(cfg, log_dir)
    payload = _read_results(log_dir)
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
    # 区間航空券(直接乗り継ぎ用、fares.json とは別に保存。hub_legs が無い旧形式は何も書かない)
    hub_legs, hub_dups = normalize_hub_legs(payload, route, now, ret["snippet_max_age_days"], to_jpy, reject)
    duplicates += hub_dups  # 区間航空券の重複も数える(hub_legs が無ければ 0 で従来と同じ)

    pruned = normalize_pruned(payload, to_jpy, reject, route.adults, route.trip)
    calendar = normalize_calendar(payload, to_jpy, reject)
    carrier_sources = carrier_check_of(payload, reject)
    hub_carriers = hub_carrier_check_of(payload, route, reject)

    failures = failures_of(payload, reject)
    expired = expire.run(conn, ret, today, now)

    (log_dir / "fares.json").write_text(json.dumps(fares, ensure_ascii=False, indent=2), encoding="utf-8")
    if hub_legs is not None:
        (log_dir / "hub_legs.json").write_text(json.dumps(hub_legs, ensure_ascii=False, indent=2), encoding="utf-8")
    text, best, html = report.build_from_log(conn, cfg, route, log_dir, fares, failures, rejected, now, log_root,
                                             pruned, calendar, hub_legs)
    (log_dir / "report.md").write_text(text, encoding="utf-8")
    (log_dir / "report.html").write_text(html, encoding="utf-8")
    summary = {
        "log_dir": log_dir.name, "key": route.key, "ingested_at": iso_jst(now),
        "depart_start": route.depart_start, "depart_end": route.depart_end, "trip": route.trip,
        "stay_nights": [route.stay_min_nights, route.stay_max_nights],
        "adults": route.adults,  # 金額はすべてこの人数の合計(前回比較は同じ人数どうしだけ)
        "fares": len(fares), "duplicates": duplicates, "sales": n_sales, "rechecks": n_rechecks,
        "rejected": rejected, "failures": len(failures), "pruned": pruned, "calendar": calendar, "fx_notes": fx_notes, "expire": expired,
        "best_total_jpy": best,
        # 運航航空会社をこの実行でウェブ検索確認したか(次回 prepare が再利用期限の判定に使う)
        "carriers_checked_at": iso_jst(now) if carrier_sources is not None else None,
        "carrier_check_sources": carrier_sources or [],
    }
    if hub_legs is not None:
        summary["hub_legs"] = len(hub_legs)
    if hub_carriers is not None:
        # 区間の路線キーごとの運航航空会社確認(prepare の hub_routes[].carrier_check が再利用判定に使う)
        summary["hub_carriers_checked"] = {k: {"at": iso_jst(now), "sources": v} for k, v in hub_carriers.items()}
    (log_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary
