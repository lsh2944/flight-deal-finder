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
th{background:var(--chip)}td.cal{font-style:italic}td.best{outline:2px solid var(--good);outline-offset:-2px}
.scroll{overflow-x:auto}.list li{margin:3px 0}
.empty{background:var(--card);border:1px dashed var(--line);border-radius:12px;padding:14px;color:var(--muted)}
"""


def _heat(total: float, lo: float, hi: float) -> str:
    """安いほど緑、高いほど赤みの背景(半透明でライト/ダーク両対応)。"""
    t = 0.0 if hi <= lo else (total - lo) / (hi - lo)
    hue = 140 - 140 * t
    return f"background:hsla({hue:.0f},70%,45%,0.18)"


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


def _matrix(m: dict, calendar_note: str = "") -> str:
    if not m["cells"] or not m["rets"]:
        return ""  # 片道は帰国日がないので表を出さない(出発日別最安で足りる)
    vals = [v["total"] for v in m["cells"].values()]
    lo, hi = min(vals), max(vals)
    head = "".join(f"<th>{escape(r[5:])} 귀국</th>" for r in m["rets"])
    rows = []
    for d in m["deps"]:
        tds = []
        for r in m["rets"]:
            cell = m["cells"].get((d, r))
            if cell is None:
                tds.append("<td class=\"muted\">–</td>")
                continue
            cls = ("cal " if cell["kind"] == "달력" else "") + ("best" if cell["total"] == lo else "")
            mark = "≈" if cell["kind"] == "달력" else ""
            tds.append(f'<td class="{cls.strip()}" style="{_heat(cell["total"], lo, hi)}">'
                       f'{mark}{_yen(cell["total"])}<br><span class="muted">{escape(cell["airline"])}</span></td>')
        rows.append(f"<tr><th>{escape(d[5:])} 출발</th>{''.join(tds)}</tr>")
    return (f'<div class="scroll"><table><tr><th>출발 \\ 귀국</th>{head}</tr>{"".join(rows)}</table></div>'
            '<p class="muted small">진한 초록 = 가장 쌈 · 일반 글씨 = 상세 확인한 총액(수하물 포함) · '
            f'기울임 ≈ = 달력 최저가 합(같은 항공사, 수하물 별도일 수 있음){escape(calendar_note)}</p>')


def _category(cat: dict, top_n: int, flex_days: int, calendar_note: str = "") -> str:
    out = [f'<h2>{escape(cat["label"])}</h2>',
           f'<p class="muted">입력 날짜: <b>{escape(cat["input_label"])}</b></p>',
           f'<h3>입력 날짜 최저가 TOP {top_n}</h3>']
    if cat["cards"]:
        out.append('<div class="cards">' + "".join(_card(c) for c in cat["cards"]) + "</div>")
    else:
        out.append('<div class="empty">입력 날짜에 총액 확인된 일정이 없습니다. 아래 주변 날짜를 참고하세요.</div>')
    out.append(f"<h3>주변 날짜(±{flex_days}일) — 언제 출발·귀국하면 싼가</h3>")
    if not cat["matrix"]["cells"]:
        out.append('<div class="empty">주변 날짜 가격 정보가 없습니다.</div>')
        return "".join(out)
    chips = "".join(f'<span class="chip">{escape(x)}</span>' for x in cat["cheapest"])
    out.append(f"<p><b>가장 싼 조합</b><br>{chips}</p>")
    out.append('<ul class="list">')
    out.append("<li><b>출발일별 최저</b>: " + escape(" · ".join(cat["by_depart"])) + "</li>")
    if cat["by_return"]:
        out.append("<li><b>귀국일별 최저</b>: " + escape(" · ".join(cat["by_return"])) + "</li>")
    out.append("</ul>")
    table = _matrix(cat["matrix"], calendar_note)
    if not table:
        # 片道は組み合わせ表(とその注記)がないので、≈ の意味と人数倍の注記を一覧の下に出す
        out.append('<p class="muted small">≈ = 달력 최저가(같은 항공사, 수하물 별도일 수 있음)'
                   f"{escape(calendar_note)}</p>")
    out.append(table)
    return "".join(out)


def render(data: dict) -> str:
    cats = "".join(_category(c, data["top_n"], data["flex_days"], data.get("calendar_note", ""))
                   for c in data["categories"])
    extra = []
    if data["no_total"]:
        extra.append("<h3>수하물 요금 미확인 등 (총액 비교 불가)</h3><ul class=\"list\">"
                     + "".join(f"<li>{escape(x)}</li>" for x in data["no_total"]) + "</ul>")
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
{cats}
<h2>기타</h2>
{"".join(extra)}
</main></body></html>
"""
