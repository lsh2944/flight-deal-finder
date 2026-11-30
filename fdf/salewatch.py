"""特価確認モード: 登録航空会社全体の進行中・予定セールと、過去履歴に基づく時期予想をまとめる。

運賃は扱わない。結果は sale_log/<日時>/ に results.json・report.md・report.html・summary.json として残す。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path

from . import expire, sales
from .config import ROOT, Config
from .html_report import CSS
from .report import yen
from .validate import failures_of, iso_jst

SALE_LOG_ROOT = ROOT / "sale_log"


class SaleWatchError(Exception):
    pass


def _airline_index(cfg: Config) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for a in cfg.airlines:
        out.setdefault(a["code"], a)
    return out


def prepare(conn: sqlite3.Connection, cfg: Config, now: datetime, log_root: Path | None = None) -> dict:
    log_root = log_root or SALE_LOG_ROOT
    ret = cfg.settings["retention"]
    today = now.date()
    expire.run(conn, ret, today, now)  # 終了日を過ぎたセールを先に整理してから計画を出す
    recheck_cut = iso_jst(now - timedelta(days=ret["sale_recheck_days"]))
    soon = (today + timedelta(days=2)).isoformat()
    known = [dict(r) for r in conn.execute(
        "SELECT sale_id, route_id, airline, name, market, sale_start, sale_end, source_url, verified_at, status "
        "FROM sales WHERE status != 'ended' ORDER BY sale_end")]
    for s in known:
        s["needs_recheck"] = s["verified_at"] < recheck_cut or (s["sale_end"] is not None and s["sale_end"] <= soon)
    airlines = list(_airline_index(cfg).values())
    log_dir = log_root / now.strftime("%Y%m%d-%H%M%S")
    log_dir.mkdir(parents=True, exist_ok=False)
    return {
        "mode": "sales",
        "airlines": [{k: a.get(k) for k in ("code", "name", "type", "routes", "browser_access", "note") if a.get(k)}
                     for a in airlines],
        "browser_allowed": [a["code"] for a in airlines if a.get("browser_access") == "allowed"],
        "known_sales": known,
        "known_sources": [dict(r) for r in conn.execute("SELECT url, airline, market, kind, last_ok_at FROM sources")],
        "past_sales": [dict(r) for r in conn.execute(
            "SELECT airline, name, sale_start, sale_end, route_id FROM sales WHERE status='ended' ORDER BY airline, sale_start")],
        "log_dir": str(log_dir),
        "results_file": str(log_dir / "results.json"),
        "now": iso_jst(now),
    }


def _anniversary(d: date, year: int) -> date:
    try:
        return d.replace(year=year)
    except ValueError:  # 2/29
        return d.replace(year=year, day=28)


def predictions(conn: sqlite3.Connection, today: date, horizon_days: int) -> list[dict]:
    """過去の(終了済み)セールが例年どおりなら horizon_days 以内に始まる/開催中になる航空会社。

    実際の発表ではなく履歴からの推定。進行中・予定のセールがある航空会社は除く(実情報を優先)。
    """
    live = {r["airline"] for r in conn.execute("SELECT DISTINCT airline FROM sales WHERE status != 'ended'")}
    end_h = today + timedelta(days=horizon_days)
    found: dict[str, dict] = {}
    for r in conn.execute("SELECT * FROM sales WHERE status='ended'"):
        if r["airline"] in live:
            continue
        start = date.fromisoformat(r["sale_start"] or r["sale_end"])
        end = date.fromisoformat(r["sale_end"] or r["sale_start"])
        for year in (today.year - 1, today.year, today.year + 1):
            a_start = _anniversary(start, year)
            a_end = a_start + (end - start)
            if a_end >= today and a_start <= end_h and a_start.year >= today.year - 1:
                item = found.setdefault(r["airline"], {"airline": r["airline"], "windows": [], "basis": []})
                item["windows"].append((a_start, a_end))
                item["basis"].append(dict(r))
                break
    out = []
    for item in found.values():
        first = min(w[0] for w in item["windows"])
        item["expected_from"] = first
        item["in_progress_season"] = first <= today
        out.append(item)
    return sorted(out, key=lambda x: x["expected_from"])


def report_data(conn: sqlite3.Connection, cfg: Config, log_dir: Path, failures: list[dict], rejected: list,
                now: datetime) -> dict:
    """リポートの中身(表示形式に依存しない)。report.md と report.html はこれを同じ順序で描く。

    DB は読むだけ。金額・日付は生の値のまま持ち、書式は各レンダラーが決める。"""
    today = now.date()
    sc = cfg.settings["sales"]
    names = {code: a.get("name", code) for code, a in _airline_index(cfg).items()}
    label = lambda code: f"{names.get(code, code)}({code})"  # noqa: E731
    route_label = lambda r: "전체" if r == sales.ALL_ROUTES else r  # noqa: E731
    covers = {1: "포함", 0: "미포함", None: "미확인"}

    rows = conn.execute("SELECT * FROM sales WHERE status != 'ended' ORDER BY COALESCE(sale_end, '9999')").fetchall()
    active = []
    for r in rows:
        if r["status"] != "active":
            continue
        left = (date.fromisoformat(r["sale_end"]) - today).days if r["sale_end"] else None
        active.append({
            "airline": label(r["airline"]), "name": r["name"], "sale_end": r["sale_end"], "days_left": left,
            "soon_end": left is not None and left <= sc["soon_end_days"],
            "travel_start": r["travel_start"], "travel_end": r["travel_end"], "route": route_label(r["route_id"]),
            "covers": covers[r["covers_route"]], "price_jpy": r["from_price_jpy"], "official": bool(r["official"]),
            "source_url": r["source_url"]})
    upcoming = []
    for r in sorted([r for r in rows if r["status"] == "upcoming"], key=lambda r: r["sale_start"] or "9999"):
        until = (date.fromisoformat(r["sale_start"]) - today).days
        upcoming.append({
            "airline": label(r["airline"]), "name": r["name"], "sale_start": r["sale_start"], "days_until": until,
            "soon_start": until <= sc["soon_start_days"], "sale_end": r["sale_end"],
            "travel_start": r["travel_start"], "travel_end": r["travel_end"], "route": route_label(r["route_id"]),
            "official": bool(r["official"]), "source_url": r["source_url"]})

    preds = [{"airline": label(p["airline"]), "in_progress_season": p["in_progress_season"],
              "expected_from": p["expected_from"].isoformat(),
              "basis": [{"name": b["name"], "sale_start": b["sale_start"], "sale_end": b["sale_end"],
                         "source_url": b["source_url"]} for b in p["basis"]]}
             for p in predictions(conn, today, sc["soon_start_days"])]

    by: dict[str, set] = {}
    for r in conn.execute("SELECT airline, sale_start, sale_end FROM sales WHERE status='ended'").fetchall():
        by.setdefault(r["airline"], set()).add((r["sale_start"] or r["sale_end"])[:7])
    history = [{"airline": label(code), "months": sorted(by[code])} for code in sorted(by)]

    return {
        "today": today.isoformat(), "generated_at": iso_jst(now), "log_dir": log_dir.name, "n_airlines": len(names),
        "soon_start_days": sc["soon_start_days"], "active": active, "upcoming": upcoming, "predictions": preds,
        "history": history,
        "missing": [f"조사 실패: {f['target']} — {f['reason']}" for f in failures]
                   + [f"저장 거절({kind}): {ref} — {reason}" for kind, ref, reason in rejected],
    }


def _intro(d: dict) -> str:
    return (f"대상: 등록 항공사 {d['n_airlines']}곳. 이번 실행({d['log_dir']})에서 확인·재확인한 특가와 누적 이력입니다. "
            "특가 조건·좌석은 수시로 바뀌므로 예약 전에 반드시 출처(항공사 공식)에서 다시 확인하세요.")


def _pred_title(d: dict) -> str:
    return f"{d['soon_start_days']}일 이내 특가 가능성 (과거 이력 기반 예상 · 발표 아님)"


def _when(p: dict) -> str:
    return "예년 기준 지금이 특가 시기" if p["in_progress_season"] else f"{p['expected_from']} 전후"


def _travel(r: dict) -> str:
    return f"{r['travel_start'] or '?'} ~ {r['travel_end'] or '?'}"


def _basis_text(b: dict) -> str:
    return f"{b['name']} {b['sale_start'] or '?'}~{b['sale_end'] or '?'}"


NO_ACTIVE = "확인된 진행 중 특가가 없습니다."
NO_UPCOMING = "발표된 예정 특가가 없습니다."
NO_PRED = "과거 이력상 가까운 시기에 특가가 있던 항공사가 없습니다(이력이 쌓일수록 정확해집니다)."
NO_HISTORY = "기록된 과거 특가가 없습니다."


def render_md(d: dict) -> str:
    L = [f"# 항공사 특가 현황 ({d['today']})", "", f"> {_intro(d)}", ""]

    L += ["## 진행 중 특가", ""]
    if d["active"]:
        L.append("| 항공사 | 특가 | 판매 종료 | 탑승 기간 | 노선(이번 노선 포함 여부) | 최저가 | 출처 |")
        L.append("|---|---|---|---|---|---|---|")
        for r in d["active"]:
            end = (f"{r['sale_end']} (D-{r['days_left']})" + (" ⚠️ 곧 종료" if r["soon_end"] else "")
                   if r["sale_end"] else "미상")
            L.append(f"| {r['airline']} | {r['name']} | {end} | {_travel(r)} | {r['route']} ({r['covers']}) | "
                     f"{yen(r['price_jpy'])} | [{'공식' if r['official'] else '기타'}]({r['source_url']}) |")
    else:
        L.append(NO_ACTIVE)
    L.append("")

    L += ["## 예정 특가 (발표됨)", ""]
    if d["upcoming"]:
        L.append("| 항공사 | 특가 | 판매 시작 | 판매 종료 | 탑승 기간 | 노선 | 출처 |")
        L.append("|---|---|---|---|---|---|---|")
        for r in d["upcoming"]:
            start = f"{r['sale_start']} (D-{r['days_until']})" + (" 🔔 곧 시작" if r["soon_start"] else "")
            L.append(f"| {r['airline']} | {r['name']} | {start} | {r['sale_end'] or '미상'} | {_travel(r)} | "
                     f"{r['route']} | [{'공식' if r['official'] else '기타'}]({r['source_url']}) |")
    else:
        L.append(NO_UPCOMING)
    L.append("")

    L += [f"## {_pred_title(d)}", ""]
    if d["predictions"]:
        L.append("| 항공사 | 예상 | 근거(과거 특가) |")
        L.append("|---|---|---|")
        for p in d["predictions"]:
            basis = "; ".join(f"[{_basis_text(b)}]({b['source_url']})" for b in p["basis"])
            L.append(f"| {p['airline']} | {_when(p)} | {basis} |")
    else:
        L.append(NO_PRED)
    L.append("")

    L += ["## 항공사별 과거 특가 시기", ""]
    L += [f"- {h['airline']}: {', '.join(h['months'])}" for h in d["history"]] or [NO_HISTORY]
    L.append("")

    L += ["## 이번 실행에서 확인 못 한 것", ""]
    L += [f"- {x}" for x in d["missing"]] or ["없음."]
    L.append("")
    return "\n".join(L)


def _link(text: str, url) -> str:
    """http(s) の URL だけをリンクにする。それ以外(javascript: など)は文字列として見せる。
    判定は保存時の検証(validate._check_url)と同じ前方一致にする。urlsplit は括弧の崩れた URL で
    ValueError を出し、レポート全体(md も)が失敗するため使わない。"""
    if isinstance(url, str) and url.startswith(("http://", "https://")):
        return f'<a href="{escape(url)}" target="_blank" rel="noopener">{escape(text)}</a>'
    return f'{escape(text)} <span class="muted small">({escape(str(url))})</span>'


_WRAP = ' style="white-space:normal;text-align:left;min-width:180px"'  # 特価名など長い文字列のセル


def _table(head: list[str], rows: list[str]) -> str:
    th = "".join(f"<th>{escape(h)}</th>" for h in head)
    return f'<div class="scroll"><table><tr>{th}</tr>{"".join(rows)}</table></div>'


def render_html(d: dict) -> str:
    out = []
    out.append("<h2>진행 중 특가</h2>")
    if d["active"]:
        rows = []
        for r in d["active"]:
            if r["sale_end"]:
                end = f"{escape(r['sale_end'])} (D-{r['days_left']})"
                if r["soon_end"]:
                    end += '<br><span class="chip snippet">⚠️ 곧 종료</span>'
            else:
                end = "미상"
            rows.append(f"<tr><td>{escape(r['airline'])}</td><td{_WRAP}>{escape(r['name'])}</td><td>{end}</td>"
                        f"<td>{escape(_travel(r))}</td><td>{escape(r['route'])} ({escape(r['covers'])})</td>"
                        f"<td>{yen(r['price_jpy'])}</td>"
                        f"<td>{_link('공식' if r['official'] else '기타', r['source_url'])}</td></tr>")
        out.append(_table(["항공사", "특가", "판매 종료", "탑승 기간", "노선(이번 노선 포함 여부)", "최저가", "출처"], rows))
    else:
        out.append(f'<div class="empty">{NO_ACTIVE}</div>')

    out.append("<h2>예정 특가 (발표됨)</h2>")
    if d["upcoming"]:
        rows = []
        for r in d["upcoming"]:
            start = f"{escape(r['sale_start'])} (D-{r['days_until']})"
            if r["soon_start"]:
                start += '<br><span class="chip page">🔔 곧 시작</span>'
            rows.append(f"<tr><td>{escape(r['airline'])}</td><td{_WRAP}>{escape(r['name'])}</td><td>{start}</td>"
                        f"<td>{escape(r['sale_end'] or '미상')}</td><td>{escape(_travel(r))}</td>"
                        f"<td>{escape(r['route'])}</td>"
                        f"<td>{_link('공식' if r['official'] else '기타', r['source_url'])}</td></tr>")
        out.append(_table(["항공사", "특가", "판매 시작", "판매 종료", "탑승 기간", "노선", "출처"], rows))
    else:
        out.append(f'<div class="empty">{NO_UPCOMING}</div>')

    out.append(f"<h2>{escape(_pred_title(d))}</h2>")
    out.append('<div class="notice warn">항공사 발표가 아니라 과거 특가 시기를 올해·내년 같은 날짜로 옮긴 예상입니다. '
               "실제 특가 여부는 항공사 공식에서 확인하세요.</div>")
    if d["predictions"]:
        rows = []
        for p in d["predictions"]:
            basis = "<br>".join(_link(_basis_text(b), b["source_url"]) for b in p["basis"])
            rows.append(f"<tr><td>{escape(p['airline'])}</td>"
                        f'<td><span class="chip muted">예상(발표 아님)</span><br>{escape(_when(p))}</td>'
                        f"<td{_WRAP}>{basis}</td></tr>")
        out.append(_table(["항공사", "예상", "근거(과거 특가)"], rows))
    else:
        out.append(f'<div class="empty">{NO_PRED}</div>')

    out.append("<h2>항공사별 과거 특가 시기</h2>")
    if d["history"]:
        out.append('<ul class="list">' + "".join(
            f"<li>{escape(h['airline'])}: {escape(', '.join(h['months']))}</li>" for h in d["history"]) + "</ul>")
    else:
        out.append(f'<div class="empty">{NO_HISTORY}</div>')

    out.append("<h2>이번 실행에서 확인 못 한 것</h2>")
    out.append('<ul class="list">' + ("".join(f"<li>{escape(x)}</li>" for x in d["missing"]) or "<li>없음.</li>")
               + "</ul>")

    title = f"항공사 특가 현황 ({d['today']})"
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)}</title><style>{CSS}</style></head>
<body><main>
<h1>{escape(title)}</h1>
<div class="notice">{escape(_intro(d))}<br><span class="muted small">리포트 작성: {escape(d['generated_at'])}</span></div>
{"".join(out)}
</main></body></html>
"""


def build_reports(conn: sqlite3.Connection, cfg: Config, log_dir: Path, failures: list[dict], rejected: list,
                  now: datetime) -> tuple[str, str]:
    """(report.md の本文, report.html の本文)。同じデータから描く。"""
    d = report_data(conn, cfg, log_dir, failures, rejected, now)
    return render_md(d), render_html(d)


def build_report(conn: sqlite3.Connection, cfg: Config, log_dir: Path, failures: list[dict], rejected: list,
                 now: datetime) -> str:
    """report.md の本文だけ(従来の呼び出し互換)。"""
    return render_md(report_data(conn, cfg, log_dir, failures, rejected, now))


def write_reports(log_dir: Path, md: str, html: str) -> list[Path]:
    paths = [log_dir / "report.md", log_dir / "report.html"]
    paths[0].write_text(md, encoding="utf-8")
    paths[1].write_text(html, encoding="utf-8")
    return paths


def ingest(conn: sqlite3.Connection, cfg: Config, log_dir: Path, now: datetime, fx_fetcher=None) -> dict:
    log_dir = Path(log_dir)
    if (log_dir / "summary.json").exists():
        raise SaleWatchError(f"이미 반영된 실행입니다: {log_dir.name} (중복 반영 방지)")
    rp = log_dir / "results.json"
    if not rp.exists():
        raise SaleWatchError(f"파일이 없습니다: {rp}")
    payload = json.loads(rp.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise SaleWatchError(f"results.json 최상위가 객체가 아님: {type(payload).__name__}")
    if payload.get("fares"):
        raise SaleWatchError("특가 확인 모드의 results.json 에는 fares 를 넣지 않습니다")
    rejected: list[tuple[str, str, str]] = []
    to_jpy, fx_notes = sales.make_converter(conn, cfg, now.date(), fx_fetcher)
    n_sales, n_rechecks = sales.apply_sales(conn, payload, sales.ALL_ROUTES, now, to_jpy,
                                            lambda k, r, why: rejected.append((k, r, why)))
    expired = expire.run(conn, cfg.settings["retention"], now.date(), now)
    failures = failures_of(payload, lambda k, r, why: rejected.append((k, r, why)))
    write_reports(log_dir, *build_reports(conn, cfg, log_dir, failures, rejected, now))
    summary = {"log_dir": log_dir.name, "mode": "sales", "ingested_at": iso_jst(now), "sales": n_sales,
               "rechecks": n_rechecks, "rejected": rejected, "failures": len(failures), "fx_notes": fx_notes,
               "expire": expired}
    (log_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary
