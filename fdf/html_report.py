"""見やすい HTML レポート(1ファイル完結、外部読み込みなし)。データは report.py が組み立てて渡す。"""
from __future__ import annotations

from html import escape


def _yen(v) -> str:
    return "-" if v is None else f"¥{int(round(v)):,}"


CSS = """
:root{--bg:#f6f7f9;--card:#fff;--text:#1d2330;--muted:#667085;--line:#e4e7ec;--accent:#2563eb;
--good:#0f9f6e;--warn:#b45309;--chip:#eef2ff}
@media (prefers-color-scheme:dark){:root{--bg:#0f1218;--card:#181c25;--text:#e6e8ee;--muted:#98a2b3;
--line:#2a3140;--accent:#7aa2ff;--good:#34d399;--warn:#fbbf24;--chip:#1f2740}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","Hiragino Sans","Apple SD Gothic Neo",sans-serif}
main{max-width:1100px;margin:0 auto;padding:24px 16px 48px}
h1{font-size:22px;margin:0 0 6px}h2{font-size:19px;margin:36px 0 10px;padding-bottom:6px;border-bottom:2px solid var(--line)}
h3{font-size:16px;margin:22px 0 8px}.muted{color:var(--muted)}.small{font-size:13px}
.notice{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px;margin:12px 0}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px}
.card .top{display:flex;justify-content:space-between;align-items:baseline;gap:8px}
.rank{font-weight:700;color:var(--muted)}.price{font-size:24px;font-weight:800}
.chip{display:inline-block;background:var(--chip);border-radius:999px;padding:1px 10px;font-size:13px;margin:2px 4px 2px 0}
.chip.final{color:var(--good)}.chip.page{color:var(--accent)}.chip.snippet{color:var(--warn)}
.card ul{margin:8px 0 10px;padding-left:18px}.card li{margin:2px 0}
.warn{color:var(--warn);font-size:13px}
a.btn{display:inline-block;background:var(--accent);color:#fff;text-decoration:none;border-radius:8px;
padding:6px 12px;font-size:14px;margin:4px 6px 0 0}
table{border-collapse:collapse;width:100%;background:var(--card);border-radius:10px;overflow:hidden}
th,td{border:1px solid var(--line);padding:6px 8px;text-align:center;font-size:13px;white-space:nowrap}
th{background:var(--chip)}td.cal,tr.cal td{font-style:italic}td.best{outline:2px solid var(--good);outline-offset:-2px}
td.wrap{white-space:normal;min-width:160px;text-align:left}
details{margin:6px 0}summary{cursor:pointer;font-weight:600;padding:4px 0}
.scroll{overflow-x:auto}.list li{margin:3px 0}
.empty{background:var(--card);border:1px dashed var(--line);border-radius:12px;padding:14px;color:var(--muted)}
"""


def _card(c: dict) -> str:
    links = "".join(f'<a class="btn" href="{escape(u)}" target="_blank" rel="noopener">{escape(s)} 예약 →</a>'
                    for s, u in c["links"])
    details = "".join(f"<li>{escape(x)}</li>" for x in c["details"])
    warns = "".join(f'<div class="warn">⚠ {escape(w)}</div>' for w in c["warnings"])
    # 大人 2 人以上は総額の下に 1 人あたりを小さく出す
    pp = f'<div class="muted small" style="text-align:right">{escape(c["per_person"])}</div>' if c.get("per_person") else ""
    return (f'<div class="card"><div class="top"><span class="rank">{c["rank"]}위</span>'
            f'<span class="price">{_yen(c["total"])}</span></div>{pp}'
            f'<div><span class="chip">{escape(c["mark"])}</span>'
            f'<span class="chip {c["conf_class"]}">{escape(c["confidence"])}</span>'
            f'<span class="chip">{escape(c["kind"])}</span></div>'
            f'<div style="margin-top:6px;font-weight:600">{escape(c["flights"])}</div>'
            f'<ul>{details}</ul>{warns}<div>{links}</div></div>')


def _link(label: str, url: str, cls: str = "btn") -> str:
    return f'<a class="{cls}" href="{escape(url)}" target="_blank" rel="noopener">{escape(label)}</a>'


def _combo(combo: dict) -> str:
    """①推奨組み合わせ TOP N(カード)。"""
    out = [f'<h2>{escape(combo["title"])}</h2>',
           f'<p class="muted">입력 날짜: <b>{escape(combo["input_label"])}</b></p>',
           f'<p class="muted small">{escape(combo["desc"])}</p>']
    if combo["cards"]:
        out.append('<div class="cards">' + "".join(_card(c) for c in combo["cards"]) + "</div>")
    else:
        out.append(f'<div class="empty">{escape(combo["empty"])}</div>')
    return "".join(out)


def _dir_table(rows: list[dict]) -> str:
    """片道 TOP の表(②③⑤共通)。"""
    head = "".join(f"<th>{h}</th>" for h in ("순위", "날짜", "항공편", "시각(현지)", "경로", "총액", "조건", "링크", "주의"))
    trs = []
    for i, c in enumerate(rows):
        cls = ' class="cal"' if c["is_calendar"] else ""
        warns = "".join(f'<div class="warn">⚠ {escape(w)}</div>' for w in c["warnings"])
        trs.append(f"<tr{cls}><td>{i + 1}</td><td>{escape(c['date'])}</td><td>{escape(c['flights'])}</td>"
                   f"<td>{escape(c['times'])}</td><td>{escape(c['path'])}</td><td><b>{escape(c['total'])}</b></td>"
                   f'<td class="wrap">{escape(c["conditions"])}</td>'
                   f'<td>{" ".join(_link(lab + " →", u, "small") for lab, u in c.get("links") or [c["link"]])}</td>'
                   f'<td class="wrap">{warns}</td></tr>')
    return f'<div class="scroll"><table><tr>{head}</tr>{"".join(trs)}</table></div>'


def _direction(d: dict, empty: str, note: str) -> str:
    """②出国・③帰国の片道 TOP(入力日程だけ)。"""
    out = [f'<h2>{escape(d["title"])}</h2>', f'<p class="muted">대상 날짜: {escape(d["window"])}</p>']
    if not d["rows"]:
        out.append(f'<div class="empty">{escape(empty)}</div>')
        return "".join(out)
    out.append(_dir_table(d["rows"]) + f'<p class="muted small">{escape(note)}</p>')
    return "".join(out)


def _neighbor(nb: dict) -> str:
    """④周辺日程を含む最安組み合わせ表(● 確定 / ≈ 推定)。"""
    out = [f'<h2>{escape(nb["title"])}</h2>', f'<p class="muted">{escape(nb["range"])}</p>']
    if nb["rows"]:
        columns = nb["headers"]
        head = "".join(f'<th scope="col">{escape(label)}</th>' for label in columns)
        rows = []
        for row in nb["rows"]:
            cls = ' class="cal"' if row["estimated"] else ""
            cells = []
            for column, value in zip(columns[:-1], row["cells"]):
                wrap = ' class="wrap"' if column.endswith("(현지)") or column == "구성" else ""
                cells.append(f'<td{wrap}>{escape(value)}</td>')
            links = " + ".join(_link(label, url, "small") for label, url in row["links"])
            rows.append(f'<tr{cls}>{"".join(cells)}<td class="wrap">{links}</td></tr>')
        out.append(f'<div class="scroll"><table><thead><tr>{head}</tr></thead>'
                   f'<tbody>{"".join(rows)}</tbody></table></div>')
    else:
        out.append(f'<div class="empty">{escape(nb["empty"])}</div>')
    out.append(f'<p class="muted small">{escape(nb["note"])}</p>')
    return "".join(out)


def _by_date(bd: dict, note: str) -> str:
    """⑤日付別の片道 TOP。日付ごとに <details>(JavaScript なし)、入力日程だけ最初から開く。"""
    out = [f'<h2>{escape(bd["title"])}</h2>']
    for b in bd["blocks"]:
        inner = _dir_table(b["rows"]) if b["rows"] else f'<div class="empty">{escape(bd["empty"])}</div>'
        out.append(f'<details{" open" if b["open"] else ""}><summary>{escape(b["summary"])}</summary>{inner}</details>')
    out.append(f'<p class="muted small">{escape(note)}</p>')
    return "".join(out)


def render(data: dict) -> str:
    body = _combo(data["combo"])
    body += "".join(_direction(d, data["no_one_way"], data["direction_note"]) for d in data["directions"])
    body += _neighbor(data["neighbor"]) + _by_date(data["by_date"], data["direction_note"])
    extra = []
    if data["no_total"]:
        extra.append("<h3>수하물 요금 미확인 등 (총액 비교 불가)</h3><ul class=\"list\">"
                     + "".join(f"<li>{escape(x)}</li>" for x in data["no_total"]) + "</ul>")
    if data.get("hub") is not None:
        # 韓国空港での直接乗り継ぎ(区間航空券の組み合わせ)の件数と、時刻不明で組み合わせられなかった航空券
        extra.append("<h3>직접 환승 구간 항공권 (한국 공항)</h3><ul class=\"list\">"
                     + "".join(f"<li>{escape(x)}</li>" for x in data["hub"]) + "</ul>")
    if data["pruned"]:
        extra.append("<h3>달력 최저가가 비싸 상세 검색을 생략한 것</h3><ul class=\"list\">"
                     + "".join(f"<li>{escape(x)}</li>" for x in data["pruned"]) + "</ul>")
    extra.append("<h3>이번 실행에서 확인 못 한 것</h3><ul class=\"list\">"
                 + ("".join(f"<li>{escape(x)}</li>" for x in data["missing"]) or "<li>없음</li>") + "</ul>")
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(data["title"])}</title><style>{CSS}</style></head>
<body><main>
<h1>{escape(data["title"])}</h1>
<p class="muted">{escape(data["conditions"])}</p>
<div class="notice">{escape(data["headline"])}<br><span class="muted small">{escape(data["time_cond"])} ·
가격은 확인 시점 값입니다. 예약 전에 항공사 공식 사이트에서 다시 확인하세요. 특가·시장 가격차 등은 report.md 참고.</span></div>
{body}
<h2>기타</h2>
{"".join(extra)}
</main></body></html>
"""
