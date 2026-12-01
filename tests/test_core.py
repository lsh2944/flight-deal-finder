"""検証・取り込み・期限切れ整理・レポートのテスト(ネットワーク不要)。"""
import json
import pathlib
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta

from fdf import config, db, expire, ingest, prepare
from fdf.config import Config, make_route
from fdf.validate import JST, ValidationError, validate_fare, validate_sale

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=JST)

BASE_PARAMS = dict(key="TYO-BKK", name="도쿄-방콕", origin=["NRT", "HND"], destination=["BKK", "DMK"], trip="round",
                   depart_start="2027-02-01", depart_end="2027-02-28", stay_min_nights=3, stay_max_nights=7,
                   flex_days=3, max_stops=1, allowed_via=["ICN", "GMP", "PUS"], allow_self_transfer=True,
                   baggage_kg=20, markets=["JP", "KR"])


def make_cfg(airlines=None) -> Config:
    base = config.load()  # defaults / settings / airlines は実ファイルを使う
    return Config(defaults=base.defaults, airlines=base.airlines if airlines is None else airlines,
                  settings=base.settings)


def route_of(**kw):
    return make_route(make_cfg(), {**BASE_PARAMS, **kw})


def fake_fx(url, currencies):
    return "2026-11-29", {"KRW": 0.12, "THB": 4.7, "USD": 156.0}


def failing_fx(url, currencies):
    raise OSError("network down")


def seg(c, no, a, b, dep=None, arr=None):
    s = {"carrier": c, "flight_no": no, "from": a, "to": b}
    if dep:
        s["depart"] = dep
    if arr:
        s["arrive"] = arr
    return s


def section(text, title):
    """レポートの「## {title}」節(次の ## 見出しまで)。"""
    return text.split("## " + title)[1].split("\n## ")[0]


def combo(text):
    """①推奨組み合わせ節(表と詳細)。"""
    return section(text, "① 추천")


def combo_table(text):
    """①推奨組み合わせの表だけ(### 상세 より前)。"""
    return combo(text).split("### 상세")[0]


def out_top(text):
    """②出国の片道 TOP(入力日程だけ)。"""
    return section(text, "② 출국 편도 TOP")


def back_top(text):
    """③帰国の片道 TOP(入力日程だけ)。"""
    return section(text, "③ 귀국 편도 TOP")


def nearby(text):
    """④周辺日程を含む最安組み合わせ(● 確定 / ≈ 推定)。"""
    return section(text, "④ 주변 날짜 포함")


def nearby_rows(text):
    """④の表を列名で参照できるようにする。"""
    lines = [line.strip("|").split(" | ") for line in nearby(text).splitlines() if line.startswith("| ")]
    if not lines:
        return []
    headers, *rows = lines
    return [dict(zip(map(str.strip, headers), map(str.strip, row), strict=True)) for row in rows]


def by_date(text):
    """⑤日付別の片道 TOP 全体。"""
    return section(text, "⑤ 날짜별")


def date_block(text, heading_start):
    """⑤の「### {heading_start}…」ブロック(次の ### まで)。"""
    return by_date(text).split("### " + heading_start)[1].split("\n### ")[0]


def fare(**kw):
    f = {"market": "JP", "site": "ZIPAIR", "site_type": "airline", "source_url": "https://example.com/a",
         "observed_at": "2026-11-29T11:00:00+09:00", "confidence": "page", "trip": "round",
         "depart_date": "2027-02-10", "return_date": "2027-02-15",
         "segments": [seg("ZG", "ZG51", "NRT", "BKK")], "return_segments": [seg("ZG", "ZG52", "BKK", "NRT")],
         "price": 50000, "currency": "JPY", "price_includes": {"checked_bag": False, "taxes": True},
         "baggage_fee": 8000}
    f.update(kw)
    return f


class LogTestCase(unittest.TestCase):
    """一時 search_log と in-memory DB で prepare → results.json → ingest を回す。"""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.conn = db.connect(":memory:")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_once(self, payload, now=NOW, fetcher=fake_fx, cfg=None, **params):
        cfg = cfg or make_cfg()
        plan = prepare.build_plan(self.conn, cfg, {**BASE_PARAMS, **params}, now, self.tmp)
        log_dir = pathlib.Path(plan["log_dir"])
        (log_dir / "results.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        summary = ingest.ingest(self.conn, cfg, log_dir, now, fetcher, self.tmp)
        return summary, (log_dir / "report.md").read_text(encoding="utf-8"), log_dir


class ValidateFareTest(unittest.TestCase):
    def setUp(self):
        self.route = route_of()

    def v(self, **kw):
        return validate_fare(fare(**kw), self.route, NOW, 14)

    def test_direct_ok(self):
        f = self.v()
        self.assertEqual(f["stops"], 0)
        self.assertEqual(f["itinerary_key"], "round|out|2027-02-10|2027-02-15|ZG51/ZG52")

    def test_myr_currency_ok(self):
        # クアラルンプール発の片道はリンギット表示のみ(2026-12-01 MYR 対応)
        f = self.v(currency="MYR", price=5016)
        self.assertEqual(f["currency"], "MYR")
        self.assertIn("MYR", config.load().settings["fx"]["currencies"])

    def test_korea_via_ok(self):
        f = self.v(segments=[seg("7C", "7C1101", "NRT", "ICN", arr="2027-02-10T12:00"),
                             seg("7C", "7C2201", "ICN", "BKK", dep="2027-02-10T16:00")],
                   return_segments=[seg("7C", "7C2202", "BKK", "ICN"), seg("7C", "7C1102", "ICN", "NRT")])
        self.assertEqual(f["stops"], 1)
        self.assertEqual(f["via"], "ICN,ICN")
        self.assertIn("오는 편: 환승 시간 미확인", f["warnings"])

    def test_disallowed_via_rejected(self):
        with self.assertRaisesRegex(ValidationError, "허용되지 않은 경유지"):
            self.v(segments=[seg("CX", "CX1", "NRT", "HKG"), seg("CX", "CX2", "HKG", "BKK")])

    def test_direct_only_rejects_stops(self):
        route = route_of(max_stops=0)
        with self.assertRaisesRegex(ValidationError, "경유 1회 > 허용 0회"):
            validate_fare(fare(segments=[seg("KE", "KE1", "NRT", "ICN"), seg("KE", "KE2", "ICN", "BKK")]), route, NOW, 14)

    def test_long_layover_rejected(self):
        with self.assertRaisesRegex(ValidationError, "환승 대기"):
            self.v(segments=[seg("KE", "KE1", "NRT", "ICN", arr="2027-02-10T10:00"),
                             seg("KE", "KE2", "ICN", "BKK", dep="2027-02-11T20:00")])

    def test_self_transfer_needs_permission(self):
        route = route_of(allow_self_transfer=False)
        with self.assertRaisesRegex(ValidationError, "직접 환승"):
            validate_fare(fare(self_transfer=True), route, NOW, 14)

    def test_stale_source_rejected(self):
        with self.assertRaisesRegex(ValidationError, "오래됨"):
            self.v(source_date="2026-10-01")

    def test_out_of_range_and_stay(self):
        with self.assertRaisesRegex(ValidationError, "설정 범위"):
            self.v(depart_date="2027-04-01", return_date="2027-04-05")
        with self.assertRaisesRegex(ValidationError, "체류"):
            self.v(return_date="2027-02-25")

    def test_missing_url_rejected(self):
        with self.assertRaisesRegex(ValidationError, "source_url"):
            self.v(source_url="ZIPAIR 홈페이지")

    def test_one_way_return_direction(self):
        f = self.v(trip="one-way", depart_date="2027-02-15", return_date=None,
                   segments=[seg("ZG", "ZG52", "BKK", "NRT")], return_segments=None)
        self.assertEqual(f["direction"], "back")


class ValidateSaleTest(unittest.TestCase):
    def sale(self, **kw):
        s = {"sale_id": "zg-1", "airline": "ZG", "name": "セール", "market": "JP",
             "sale_start": "2026-11-25", "sale_end": "2026-12-02", "source_url": "https://example.com/s",
             "verified_at": "2026-11-29T11:00:00+09:00", "official": True}
        s.update(kw)
        return validate_sale(s, NOW.date())

    def test_status_from_dates(self):
        self.assertEqual(self.sale()["status"], "active")
        self.assertEqual(self.sale(sale_start="2026-01-01", sale_end="2026-01-10")["status"], "ended")
        self.assertEqual(self.sale(sale_start="2026-12-10", sale_end="2026-12-20")["status"], "upcoming")

    def test_no_period_rejected(self):
        with self.assertRaisesRegex(ValidationError, "모두 없음"):
            self.sale(sale_start=None, sale_end=None)


class ParamsTest(unittest.TestCase):
    def test_round_trip_stay_from_dates(self):
        p = prepare.build_params("TYO-BKK", "도쿄-방콕", ["NRT"], ["BKK"], "2027-02-06", None, "2027-02-09", False, 1)
        self.assertEqual((p["trip"], p["stay_min_nights"], p["stay_max_nights"]), ("round", 2, 4))
        self.assertEqual(p["return_date_base"], "2027-02-09")

    def test_one_way_and_overrides(self):
        o = prepare.parse_overrides(['max_stops=0', 'out_depart_window=["08:00","20:00"]'])
        p = prepare.build_params("TYO-SEL", "도쿄-서울", ["NRT"], ["ICN"], "2027-03-01", None, None, True, 1, o)
        self.assertEqual(p["trip"], "one-way")
        self.assertEqual(p["max_stops"], 0)
        self.assertEqual(p["out_depart_window"], ["08:00", "20:00"])

    def test_round_needs_return(self):
        with self.assertRaises(prepare.PrepareError):
            prepare.build_params("TYO-BKK", "x", ["NRT"], ["BKK"], "2027-02-06", None, None, False, 1)

    def test_bad_key_and_airport_rejected(self):
        with self.assertRaisesRegex(ValueError, "노선키"):
            route_of(key="tokyo-bangkok")
        with self.assertRaisesRegex(ValueError, "공항 코드"):
            route_of(origin=["nrt"])

    def test_defaults_cannot_hold_asked_fields(self):
        src = config.ROOT / "config"
        with tempfile.TemporaryDirectory() as d:
            for f in ("airlines.toml", "settings.toml"):
                shutil.copy(src / f, d)
            pathlib.Path(d, "routes.toml").write_text('[defaults]\ndepart_start = "2027-01-01"\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "묻는 항목"):
                config.load(pathlib.Path(d))


class IngestTest(LogTestCase):
    def test_writes_log_files_and_no_fares_in_db(self):
        summary, text, log_dir = self.run_once({"fares": [fare()]})
        for name in ("params.json", "results.json", "fares.json", "report.md", "summary.json"):
            self.assertTrue((log_dir / name).exists(), name)
        self.assertEqual(summary["fares"], 1)
        self.assertEqual(summary["best_total_jpy"], 58000)
        tables = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn("fares", tables)

    def test_krw_converted_and_total(self):
        _, _, log_dir = self.run_once({"fares": [
            fare(market="KR", site="ZIPAIR KR", currency="KRW", price=400000, baggage_fee=60000)]})
        f = json.loads((log_dir / "fares.json").read_text(encoding="utf-8"))[0]
        self.assertEqual((f["price_jpy"], f["total_jpy"]), (48000, 48000 + 7200))

    def test_unknown_baggage_no_total(self):
        _, _, log_dir = self.run_once({"fares": [fare(baggage_fee=None)]})
        f = json.loads((log_dir / "fares.json").read_text(encoding="utf-8"))[0]
        self.assertIsNone(f["total_jpy"])
        self.assertIn("수하물 요금 미확인", f["warnings"])

    def test_rejections_and_failures_in_report_and_double_ingest_blocked(self):
        summary, text, log_dir = self.run_once({"fares": [fare(price=0)], "failures": [{"target": "VZ", "reason": "차단"}]})
        self.assertEqual(len(summary["rejected"]), 1)
        self.assertIn("조사 실패: VZ — 차단", text)
        self.assertIn("저장 거절(fare)", text)
        with self.assertRaises(ingest.IngestError):
            ingest.ingest(self.conn, make_cfg(), log_dir, NOW, fake_fx, self.tmp)

    def test_same_run_duplicate_skipped(self):
        summary, _, _ = self.run_once({"fares": [fare(), fare(observed_at="2026-11-29T11:30:00+09:00")]})
        self.assertEqual((summary["fares"], summary["duplicates"]), (1, 1))

    def test_fx_failure_falls_back_then_flags(self):
        self.run_once({})  # レートを DB に保存
        _, _, log_dir = self.run_once({"fares": [fare(currency="KRW", price=400000, baggage_fee=0)]},
                                      now=NOW + timedelta(seconds=1), fetcher=failing_fx)
        self.assertEqual(json.loads((log_dir / "fares.json").read_text(encoding="utf-8"))[0]["price_jpy"], 48000)
        self.conn = db.connect(":memory:")
        summary, _, log_dir = self.run_once({"fares": [fare(currency="KRW", price=400000)]},
                                            now=NOW + timedelta(seconds=2), fetcher=failing_fx)
        f = json.loads((log_dir / "fares.json").read_text(encoding="utf-8"))[0]
        self.assertIsNone(f["price_jpy"])
        self.assertIn("환율 없음", f["warnings"])
        self.assertTrue(any("환율 API 실패" in n for n in summary["fx_notes"]))

    def test_recheck_not_found_deletes_sale(self):
        sale = {"sale_id": "zg-1", "airline": "ZG", "name": "s", "market": "JP", "sale_start": "2026-11-25",
                "source_url": "https://example.com/s", "verified_at": "2026-11-29T10:00:00+09:00"}
        self.run_once({"sales": [sale]})
        self.run_once({"sale_rechecks": [{"sale_id": "zg-1", "result": "not_found",
                                          "checked_at": "2026-11-29T11:00:00+09:00"}]}, now=NOW + timedelta(seconds=1))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 0)


class ReportTest(LogTestCase):
    def test_only_this_run_is_shown(self):
        # 1回目: 別日程で安い運賃 → 2回目の日程変更後のレポートに混ざらない
        self.run_once({"fares": [fare(price=10000)]})
        _, text, _ = self.run_once({"fares": [fare(depart_date="2027-02-20", return_date="2027-02-24")]},
                                   now=NOW + timedelta(seconds=1), depart_start="2027-02-20", depart_end="2027-02-20",
                                   stay_min_nights=3, stay_max_nights=5)
        top = combo(text)
        self.assertIn("¥58,000", top)
        self.assertNotIn("¥18,000", top)
        self.assertIn("같은 조건의 이전 검색 없음", text)

    def test_previous_best_same_conditions(self):
        self.run_once({"fares": [fare(price=60000)]})
        _, text, _ = self.run_once({"fares": [fare(price=50000)]}, now=NOW + timedelta(seconds=1))
        self.assertIn("**이전 검색보다 저렴** ¥58,000 (이전 최저 ¥68,000", text)

    def test_market_diff_and_via(self):
        fares = [
            fare(),  # JP 50000 + 8000
            fare(market="KR", site="ZIPAIR KR", currency="KRW", price=375000, baggage_fee=66667),  # 45000 + 8000
            fare(site="Jeju Air", segments=[seg("7C", "7C1", "NRT", "ICN"), seg("7C", "7C2", "ICN", "BKK")],
                 return_segments=[seg("7C", "7C3", "BKK", "ICN"), seg("7C", "7C4", "ICN", "NRT")],
                 price=30000, baggage_fee=None, price_includes={"checked_bag": True}),
        ]
        _, text, _ = self.run_once({"fares": fares})
        self.assertIn("한국 사이트 ¥45,000", text)
        top = combo_table(text)                       # 直行/経由を分けず総額順に混ぜる
        self.assertIn("| 1 | ¥30,000 |", top)
        self.assertIn("| 2 | ¥53,000 |", top)

    def test_route_marks_and_connection_schedule(self):
        fares = [
            fare(),  # 直行 58000
            fare(site="Jeju Air",
                 segments=[seg("7C", "7C1", "NRT", "ICN", "2027-02-10T09:00", "2027-02-10T11:30"),
                           seg("7C", "7C2", "ICN", "BKK", "2027-02-10T14:00", "2027-02-10T18:00")],
                 return_segments=[seg("7C", "7C3", "BKK", "ICN"), seg("7C", "7C4", "ICN", "NRT")],
                 price=30000, baggage_fee=5000),
            fare(site="Mix", self_transfer=True, segments=[seg("ZG", "ZG1", "NRT", "ICN"), seg("7C", "7C2", "ICN", "BKK")],
                 price=40000, baggage_fee=5000),
        ]
        _, text, _ = self.run_once({"fares": fares})
        top = combo_table(text)
        self.assertIn("| ✅ 직항 |", top)
        self.assertIn("| 🔁 환승(ICN) |", top)
        self.assertIn("가는 편 02-10 NRT 09:00→ICN 11:30 · ICN 대기 2시간30분 · ICN 14:00→BKK 18:00", top)
        self.assertIn("오는 편 02-15 BKK→ICN 시각 미확인 · ICN 대기 미확인 · ICN→NRT 시각 미확인", top)
        self.assertIn("🔁 환승(가는 편 ICN / 오는 편 직항) ⚠ 별도 발권", top)

    def test_preview_has_route_mark(self):
        cfg = make_cfg()
        plan = prepare.build_plan(self.conn, cfg, dict(BASE_PARAMS), NOW, self.tmp)
        log_dir = pathlib.Path(plan["log_dir"])
        (log_dir / "results.json").write_text(json.dumps({"fares": [fare()]}), encoding="utf-8")
        out = ingest.preview(self.conn, cfg, log_dir, NOW, fake_fx)
        self.assertEqual(out["combo_top"][0]["path"], "✅ 직항")
        self.assertEqual(len(out["combo_top"]), 1)
        self.assertIsNone(out["combo_threshold_jpy"])  # 5件未満は省略しない
        self.assertNotIn("input_top", out)

    def test_wait_text(self):
        from fdf import report
        self.assertEqual(report._wait("2027-02-10T23:30", "2027-02-11T01:00"), "1시간30분")
        self.assertEqual(report._wait("2027-02-10T10:00", "2027-02-10T12:00"), "2시간")
        self.assertEqual(report._wait("2027-02-10T10:00", "2027-02-10T10:45"), "45분")
        self.assertEqual(report._wait("2027-02-10T12:00", "2027-02-10T10:00"), "미확인")
        self.assertEqual(report._wait(None, "2027-02-10T10:00"), "미확인")

    def test_pruned_section(self):
        pruned = [
            {"airline": "Eastar Jet", "dates": "2027-02-10 / 2027-02-15", "lower_bound": 600000, "currency": "KRW",
             "best_total_jpy": 58000, "source_url": "https://example.com/cal", "category": "direct"},  # 72000 ≥ 58000
            {"airline": "Peach", "dates": "2027-02-10", "lower_bound": 50000, "currency": "JPY",
             "best_total_jpy": 58000, "source_url": "https://example.com/p"},            # 下限 < 1位
            {"airline": "Bad", "dates": "2027-02-10", "lower_bound": "abc", "currency": "JPY",
             "best_total_jpy": 58000, "source_url": "https://example.com/b"},            # 形式誤り
        ]
        summary, text, log_dir = self.run_once({"fares": [fare()], "pruned": pruned})
        sec = section(text, "달력 최저가가 비싸")
        self.assertIn("| ✅ 직항 | Eastar Jet | 2027-02-10 / 2027-02-15 | ¥72,000 (600,000 KRW) | ¥58,000 |", sec)
        self.assertIn("⚠ 하한이 당시 기준보다 낮음", sec)
        self.assertNotIn("Bad", sec)
        self.assertIn("저장 거절(생략 기록): Bad — lower_bound 형식 오류", text)
        self.assertEqual(len(summary["pruned"]), 2)
        self.assertNotIn("조사 실패: Eastar", text)
        self.assertIn("| 구분 없음(이전 기준: 당시 1위) | Peach |", sec)   # category の無い旧形式

    def test_pruned_lower_than_final_best_flagged(self):
        pruned = [{"airline": "ZG", "dates": "2027-02-10", "lower_bound": 55000, "currency": "JPY",
                   "best_total_jpy": 50000, "source_url": "https://example.com/z", "category": "direct"}]  # 当時の1位50000, 最終1位58000
        _, text, _ = self.run_once({"fares": [fare()], "pruned": pruned})
        self.assertIn("⚠ 추천 조합 TOP 5 후보가 1건뿐 — 이 항공사가 목록에 들 수 있었음", text)
        # 5件そろっていれば最終5位と比べる
        fares = [fare(price=50000 + i * 1000) for i in range(5)]                     # 総額 58,000〜62,000
        pruned = [{"airline": "VZ", "dates": "2027-02-10", "lower_bound": 61000, "currency": "JPY",
                   "best_total_jpy": 60000, "source_url": "https://example.com/v", "category": "direct"}]
        _, text, _ = self.run_once({"fares": fares, "pruned": pruned}, now=NOW + timedelta(seconds=1))
        self.assertIn("⚠ 최종 5위 ¥62,000보다 낮음 — 다시 검색했어야 함", text)

    def test_one_way_combos_ranked_with_round(self):
        fares = [
            fare(),  # 往復 58000
            fare(trip="one-way", return_date=None, return_segments=None, price=20000, baggage_fee=3000),
            fare(trip="one-way", depart_date="2027-02-14", return_date=None,
                 segments=[seg("ZG", "ZG52", "BKK", "NRT")], return_segments=None, price=25000, baggage_fee=3000),
        ]
        _, text, _ = self.run_once({"fares": fares})
        top = combo_table(text)
        self.assertIn("| 1 | ¥51,000 | 편도+편도 ⚠ 항공권 2장(변경·환불·수하물 따로) |", top)
        self.assertIn("| 2 | ¥58,000 | 왕복 |", top)
        self.assertNotIn("¥23,000", top)                  # 片道1枚だけは①に出ない(②③に出る)
        self.assertIn("[ZIPAIR](https://example.com/a) + [ZIPAIR](https://example.com/a)", top)
        self.assertIn("| ¥23,000 |", out_top(text))
        self.assertIn("| ¥28,000 |", back_top(text))


class TimeFilterTest(LogTestCase):
    def test_window_helpers(self):
        from fdf import timefilter as tf
        self.assertFalse(tf.is_active(["00:00", "23:59"]))
        self.assertTrue(tf.in_window(23 * 60, ["22:00", "06:00"]))   # 日付をまたぐ帯
        self.assertFalse(tf.in_window(12 * 60, ["22:00", "06:00"]))
        with self.assertRaises(ValueError):
            tf.parse_window(["8:00", "24:00"], "x")

    def test_report_filters_by_time_and_separates_unknown(self):
        fares = [
            fare(segments=[seg("ZG", "ZG51", "NRT", "BKK", dep="2027-02-10T10:00", arr="2027-02-10T15:00")],
                 price=60000),   # 条件内
            fare(site="JAL", segments=[seg("JL", "JL707", "NRT", "BKK", dep="2027-02-10T18:15", arr="2027-02-10T23:35")],
                 return_segments=[seg("JL", "JL708", "BKK", "NRT")], price=40000),  # 条件外(最安でも除外)
            fare(site="NoTime", segments=[seg("TG", "TG1", "NRT", "BKK")],
                 return_segments=[seg("TG", "TG2", "BKK", "NRT")], price=45000),  # 時刻不明
        ]
        _, text, _ = self.run_once({"fares": fares}, out_depart_window=["08:00", "12:00"])
        top = combo(text)
        self.assertIn("조건 밖 1건 제외", text.split("## ①")[0])
        self.assertIn("| 1 | ¥68,000 | 왕복 | ZG ZG51/ZG52", top)
        self.assertNotIn("JL707", text.split("## 수하물")[0])
        unknown = text.split("## 시각 미확인")[1].split("##")[0]
        self.assertIn("TG TG1/TG2", unknown)
        self.assertIn("가는 편 출발 시각 미확인", unknown)

    def test_bad_window_rejected(self):
        with self.assertRaisesRegex(ValueError, "HH:MM"):
            route_of(out_depart_window=["25:00", "23:00"])


class InputDatesViewTest(LogTestCase):
    PARAMS = dict(depart_start="2027-02-11", depart_end="2027-02-11", return_date_base="2027-02-14",
                  flex_days=1, stay_min_nights=2, stay_max_nights=4)

    def test_top_is_input_dates_and_nearby_estimates(self):
        fares = [
            fare(depart_date="2027-02-11", return_date="2027-02-14", price=60000,
                 booking_url="https://example.com/book?d=2027-02-11"),                       # 入力日程 68,000
            fare(depart_date="2027-02-10", return_date="2027-02-13", price=50000),             # 周辺 58,000(TOP外)
            fare(site="Jeju Air", depart_date="2027-02-11", return_date="2027-02-14",
                 segments=[seg("7C", "7C1", "NRT", "ICN"), seg("7C", "7C2", "ICN", "BKK")],
                 return_segments=[seg("7C", "7C3", "BKK", "ICN"), seg("7C", "7C4", "ICN", "NRT")],
                 price=40000, baggage_fee=9000),                                               # 経由 49,000
        ]
        calendar = [
            {"airline": "ZG", "direction": "out", "date": "2027-02-12", "price": 70000, "currency": "JPY",
             "source_url": "https://example.com/cal"},
            {"airline": "ZG", "direction": "back", "date": "2027-02-15", "price": 30000, "currency": "JPY",
             "source_url": "https://example.com/cal"},
            {"airline": "ZG", "direction": "sideways", "date": "2027-02-15", "price": 1, "currency": "JPY",
             "source_url": "https://example.com/cal"},                                         # 不正 → 拒否
        ]
        summary, text, log_dir = self.run_once({"fares": fares, "calendar": calendar}, **self.PARAMS)
        top = combo_table(text)
        self.assertIn("입력 날짜: 2027-02-11 출발 · 2027-02-14 귀국 (3박)", top)
        self.assertIn("| 1 | ¥49,000 |", top)                        # 経由も同じ表で総額順
        self.assertIn("| 2 | ¥68,000 |", top)
        self.assertNotIn("¥58,000", top)                              # 入力日程外の確定運賃は①に入らない
        self.assertIn("[ZIPAIR](https://example.com/book?d=2027-02-11)", top)
        # fare_basis のない旧カレンダーは往復内訳扱い → 同じ航空会社どうしだけ合算
        est = next(row for row in nearby_rows(text) if row["총액"] == "≈¥100,000")
        self.assertIn("02-12 · ZG 달력·왕복 내역", est["출국편(현지)"])
        self.assertIn("≈¥70,000", est["출국편(현지)"])
        self.assertIn("02-15 · ZG 달력·왕복 내역", est["귀국편(현지)"])
        self.assertEqual(est["구성"], "3박 · 왕복 내역")
        self.assertEqual(est["입력 날짜 1위 대비"], "+¥51,000")
        self.assertNotIn("≈¥100,000", top)                            # 推定は TOP に混ぜない
        self.assertEqual(len(summary["calendar"]), 2)
        self.assertEqual({e["fare_basis"] for e in summary["calendar"]}, {"round-split"})
        self.assertTrue(any(k == "달력" for k, _, _ in summary["rejected"]))
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        for needle in ("① 추천 조합 TOP 5", "예약 →", "https://example.com/book?d=2027-02-11",
                       "≈¥100,000", "02-12 · ZG 달력·왕복 내역", "② 출국 편도 TOP 10", "③ 귀국 편도 TOP 10", "④ 주변 날짜 포함", "⑤ 날짜별 편도 TOP 10"):
            self.assertIn(needle, html)


class ReviewFixesTest(LogTestCase):
    def test_depart_range_stay_covers_all_departures(self):
        p = prepare.build_params("TYO-BKK", "도쿄-방콕", ["NRT"], ["BKK"], "2027-02-06", "2027-02-08", "2027-02-09",
                                 False, 1)
        self.assertEqual((p["stay_min_nights"], p["stay_max_nights"]), (0, 4))  # 2/8→2/9 は1泊-1, 2/6→2/9 は3泊+1

    def test_depart_range_input_dates_use_return_date(self):
        params = dict(depart_start="2027-02-06", depart_end="2027-02-08", return_date_base="2027-02-09",
                      flex_days=1, stay_min_nights=0, stay_max_nights=4)
        fares = [fare(depart_date="2027-02-06", return_date="2027-02-09", price=60000),   # 入力日程(3泊)
                 fare(depart_date="2027-02-08", return_date="2027-02-09", price=55000),   # 入力日程(1泊)
                 fare(depart_date="2027-02-07", return_date="2027-02-10", price=40000)]   # 帰国日が違う → 周辺
        summary, text, _ = self.run_once({"fares": fares}, **params)
        top = combo_table(text)
        self.assertIn("입력 날짜: 2027-02-06~2027-02-08 출발 · 2027-02-09 귀국", top)
        self.assertIn("| 1 | ¥63,000 |", top)
        self.assertIn("| 2 | ¥68,000 |", top)
        self.assertNotIn("¥48,000", top)
        self.assertEqual(summary["rejected"], [])

    def test_calendar_outside_range_ignored(self):
        cal = [{"airline": "ZG", "direction": "out", "date": "2027-03-20", "price": 1000, "currency": "JPY",
                "source_url": "https://example.com/c"},
               {"airline": "ZG", "direction": "back", "date": "2027-03-24", "price": 1000, "currency": "JPY",
                "source_url": "https://example.com/c"}]
        _, text, _ = self.run_once({"fares": [fare()], "calendar": cal}, depart_start="2027-02-10",
                                   depart_end="2027-02-10", flex_days=1)
        self.assertNotIn("¥2,000", text)

    def test_one_way_html_has_no_return_section_and_bad_booking_url_rejected(self):
        fares = [fare(trip="one-way", return_date=None, return_segments=None),
                 fare(trip="one-way", return_date=None, return_segments=None, price=40000,
                      booking_url="javascript:alert(1)")]
        summary, text, log_dir = self.run_once({"fares": fares}, trip="one-way")
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        self.assertNotIn("출발 \\ 귀국", html)       # 組み合わせ表は廃止
        self.assertNotIn("③ 오는 편", html)             # 片道旅程は③なし
        self.assertIn("① 추천 TOP 5 (편도)", html)
        self.assertNotIn('href="javascript', html)  # 拒否理由の文字列には残るがリンクにはならない
        self.assertIn("booking_url 이 URL 이 아님", " ".join(why for _, _, why in summary["rejected"]))

    def test_regenerate_without_calendar(self):
        from fdf import report
        summary, _, log_dir = self.run_once({"fares": [fare()]})
        cfg = make_cfg()
        route = ingest.load_route(cfg, log_dir)
        fares = json.loads((log_dir / "fares.json").read_text(encoding="utf-8"))
        text, best, html = report.build_from_log(self.conn, cfg, route, log_dir, fares, [], [], NOW)
        self.assertEqual(best, 58000)
        self.assertIn("① 추천 조합 TOP 5", html)


class MalformedInputTest(LogTestCase):
    def test_bad_items_rejected_run_continues(self):
        payload = {
            "fares": [
                fare(),                                                    # 正常
                "not an object",                                           # 項目が文字列
                fare(segments=["NRT-BKK"]),                                # 区間が文字列
                fare(price_includes=["taxes"]),                            # price_includes が配列
                fare(price="inf"),                                         # 無限大
                fare(baggage_allowance={"checked_pieces": 1.5}),           # 個数が小数
            ],
            "sales": ["bad", {"sale_id": "s1", "airline": "ZG", "name": "x", "market": "JP",
                              "source_url": "https://e.com/s", "verified_at": "2026-11-29T10:00:00+09:00",
                              "sale_start": "2026-11-20", "from_price": "abc", "currency": "JPY"}],
            "sale_rechecks": [["x"]],
            "sources": ["bad"],
            "failures": ["bad", {"target": "T", "reason": "R"}],
        }
        summary, text, _ = self.run_once(payload)
        self.assertEqual(summary["fares"], 1)
        reasons = " | ".join(f"{k}:{why}" for k, _, why in summary["rejected"])
        for needle in ("운임 항목이 객체가 아님", "구간이 객체가 아님", "price_includes 는 객체", "유한한 수가 아님",
                       "정수여야", "특가 항목이 객체가 아님", "from_price 형식 오류", "재확인 항목 형식 오류",
                       "출처 항목이 객체가 아님", "조사 실패 항목이 객체가 아님"):
            self.assertIn(needle, reasons)
        self.assertIn("조사 실패: T — R", text)

    def test_fares_not_a_list(self):
        summary, _, _ = self.run_once({"fares": {"a": 1}})
        self.assertEqual(summary["fares"], 0)
        self.assertIn("배열이어야", summary["rejected"][0][2])

    def test_top_level_not_object(self):
        cfg = make_cfg()
        plan = prepare.build_plan(self.conn, cfg, dict(BASE_PARAMS), NOW, self.tmp)
        log_dir = pathlib.Path(plan["log_dir"])
        (log_dir / "results.json").write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(ingest.IngestError, "최상위가 객체가 아님"):
            ingest.ingest(self.conn, cfg, log_dir, NOW, fake_fx, self.tmp)
        self.assertFalse((log_dir / "summary.json").exists())

    def test_duplicate_keeps_higher_confidence(self):
        fares = [fare(confidence="page", baggage_allowance={"checked_kg": 20}),
                 fare(confidence="final", observed_at="2026-11-29T11:30:00+09:00")]
        summary, _, log_dir = self.run_once({"fares": fares})
        saved = json.loads((log_dir / "fares.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["duplicates"], 1)
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["confidence"], "final")
        self.assertIn("수하물 허용량이 다름", saved[0]["warnings"])


class CarrierCheckTest(LogTestCase):
    CHECK = {"carrier_check": {"checked": True, "source_urls": ["https://example.com/routes"]}}

    def plan(self, now):
        return prepare.build_plan(self.conn, make_cfg(), dict(BASE_PARAMS), now, self.tmp)["carrier_check"]

    def test_reuse_within_30_days(self):
        self.assertTrue(self.plan(NOW - timedelta(seconds=5))["needed"])  # 初回は確認が必要
        summary, _, _ = self.run_once({"fares": [fare()], **self.CHECK})
        self.assertIsNotNone(summary["carriers_checked_at"])
        later = self.plan(NOW + timedelta(days=30))
        self.assertFalse(later["needed"])
        self.assertEqual(later["last_checked"], "2026-11-29")
        self.assertTrue(self.plan(NOW + timedelta(days=31))["needed"])  # 31日後は再確認

    def test_run_without_check_does_not_count(self):
        self.run_once({"fares": [fare()]})
        self.assertTrue(self.plan(NOW + timedelta(days=1))["needed"])

    def test_other_route_does_not_count(self):
        self.run_once({"fares": [fare()], **self.CHECK})
        # 実ファイルの airlines.toml に依存しない(未登録の路線 = 空の一覧)
        plan = prepare.build_plan(self.conn, make_cfg([]), {**BASE_PARAMS, "key": "TYO-SEL", "destination": ["ICN"]},
                                  NOW + timedelta(seconds=5), self.tmp)
        self.assertTrue(plan["carrier_check"]["needed"])

    def test_check_without_sources_rejected(self):
        summary, _, _ = self.run_once({"fares": [fare()], "carrier_check": {"checked": True}})
        self.assertIsNone(summary["carriers_checked_at"])
        self.assertTrue(any(k == "carrier_check" for k, _, _ in summary["rejected"]))


class SampleDatesTest(unittest.TestCase):
    def test_bound_and_endpoints(self):
        from datetime import date
        d = date(2027, 2, 1)
        for span, flex in [(9, 0), (30, 0), (30, 3), (2, 0), (60, 1)]:
            days = prepare.sample_dates(d, d + timedelta(days=span), flex)
            self.assertLessEqual(len(days), 6, (span, flex))
            self.assertEqual(days[0], d.isoformat())
            self.assertEqual(days[-1], (d + timedelta(days=span)).isoformat())
        self.assertEqual(len(prepare.sample_dates(d, d + timedelta(days=9), 0)), 6)
        self.assertEqual(prepare.sample_dates(d, d, 3), [d.isoformat()])


class ExpireTest(LogTestCase):
    def test_rules(self):
        sales = [
            {"sale_id": "ending", "airline": "ZG", "name": "a", "market": "JP", "sale_start": "2026-11-20",
             "sale_end": "2026-12-01", "source_url": "https://e.com/1", "verified_at": "2026-11-29T10:00:00+09:00"},
            {"sale_id": "unknown-end", "airline": "XJ", "name": "b", "market": "JP", "sale_start": "2026-11-01",
             "source_url": "https://e.com/2", "verified_at": "2026-11-29T10:00:00+09:00"},
        ]
        self.run_once({"sales": sales, "sources": [{"url": "https://e.com/p", "airline": "ZG", "ok": True}]})
        later = NOW + timedelta(days=20)
        for _ in range(2):
            self.conn.execute("UPDATE sources SET fail_count = fail_count + 1")
        c = expire.run(self.conn, make_cfg().settings["retention"], later.date(), later)
        self.assertEqual((c["sales_ended"], c["sales_deleted_unverified"], c["sources_deleted"]), (1, 1, 1))
        rows = {r["sale_id"]: r["status"] for r in self.conn.execute("SELECT sale_id, status FROM sales")}
        self.assertEqual(rows, {"ending": "ended"})


class PrepareTest(LogTestCase):
    def test_past_dates_rejected(self):
        with self.assertRaises(prepare.PrepareError):
            prepare.build_plan(self.conn, make_cfg(), {**BASE_PARAMS, "depart_start": "2026-01-01",
                                                       "depart_end": "2026-01-02"}, NOW, self.tmp)

    def test_airlines_by_key_and_browser_targets(self):
        airlines = [{"code": "ZG", "name": "ZIPAIR", "routes": ["TYO-BKK"], "role": "direct", "browser_access": "allowed",
                     "terms_checked": "2026-11-29"},
                    {"code": "XJ", "name": "XJ", "routes": ["TYO-BKK"], "role": "direct", "browser_access": "prohibited"},
                    {"code": "7C", "name": "Jeju", "routes": ["TYO-BKK"], "role": "via_kr", "browser_access": "allowed"}]
        plan = prepare.build_plan(self.conn, make_cfg(airlines), {**BASE_PARAMS, "max_stops": 0}, NOW, self.tmp)
        self.assertEqual([a["code"] for a in plan["airlines"]], ["ZG", "XJ"])
        self.assertEqual([(b["code"], b["terms_recheck"]) for b in plan["browser_targets"]], [("ZG", False)])
        self.assertFalse(plan["airlines_missing"])

    def test_new_route_has_no_airlines(self):
        # 実ファイルの airlines.toml に依存しない(未登録の路線 = 空の一覧)
        plan = prepare.build_plan(self.conn, make_cfg([]), {**BASE_PARAMS, "key": "TYO-SEL", "destination": ["ICN"]},
                                  NOW, self.tmp)
        self.assertTrue(plan["airlines_missing"])

    def test_real_airlines_config_browser_targets(self):
        plan = prepare.build_plan(self.conn, make_cfg(), dict(BASE_PARAMS), NOW, self.tmp)
        self.assertEqual(sorted(b["code"] for b in plan["browser_targets"]), ["7C", "JL", "KE", "MM", "NH", "VZ", "ZE", "ZG"])


class AccuracyTest(LogTestCase):
    def test_allowance_sets_baggage_and_warns_below_standard(self):
        route = route_of()
        f = validate_fare(fare(price_includes={"taxes": True}, baggage_fee=None,
                               baggage_allowance={"checked_pieces": 1, "checked_kg": 15, "carry_on_kg": 7}), route, NOW, 14)
        self.assertEqual(f["baggage_included"], 1)
        self.assertIn("위탁 수하물 허용량 15kg < 기준 20kg", f["warnings"])
        f2 = validate_fare(fare(baggage_allowance={"checked_pieces": 0, "carry_on_kg": 7}), route, NOW, 14)
        self.assertEqual(f2["baggage_included"], 0)
        with self.assertRaisesRegex(ValidationError, "알 수 없는 키"):
            validate_fare(fare(baggage_allowance={"kg": 20}), route, NOW, 14)
        with self.assertRaisesRegex(ValidationError, "음수"):
            validate_fare(fare(baggage_allowance={"checked_kg": -1}), route, NOW, 14)

    def test_report_shows_conditions_and_final_first_on_tie(self):
        fares = [
            fare(site="A", price=58000, baggage_fee=None, price_includes={"taxes": True},
                 baggage_allowance={"checked_pieces": 2, "checked_kg": 23}),          # 検索画面 ¥58,000
            fare(site="B", confidence="final", fare_brand="Economy Special", price=58000, baggage_fee=None,
                 segments=[seg("JL", "JL707", "NRT", "BKK")], return_segments=[seg("JL", "JL708", "BKK", "NRT")],
                 baggage_allowance={"checked_pieces": 2, "checked_kg": 23, "carry_on_kg": 10},
                 change_fee=10000, refund="불가"),                                     # 最終確認 ¥58,000
            fare(site="C", segments=[seg("VZ", "VZ831", "NRT", "BKK")], return_segments=[seg("VZ", "VZ830", "BKK", "NRT")],
                 price=50000, baggage_fee=None, baggage_allowance={"checked_pieces": 0, "carry_on_kg": 7}),
        ]
        _, text, _ = self.run_once({"fares": fares})
        top = combo_table(text)
        self.assertIn("| 1 | ¥58,000 | 왕복 | JL JL707/JL708", top)  # 同額なら最終確認が上
        self.assertIn("최종 확인 · Economy Special · 위탁 23kg×2 · 기내 10kg · 변경 ¥10,000 · 환불 불가", top)
        self.assertIn("검색 화면 · 위탁 23kg×2", top)
        no_total = text.split("## 수하물 요금 미확인")[1].split("##")[0]
        self.assertIn("위탁 없음 · 기내 7kg", no_total)

    def test_preview_lists_targets_without_writing(self):
        fares = [
            fare(site="A", price=60000),
            fare(site="B", confidence="final", price=50000,
                 segments=[seg("JL", "JL707", "NRT", "BKK")], return_segments=[seg("JL", "JL708", "BKK", "NRT")]),
            fare(site="C", price=70000, segments=[seg("TG", "TG1", "NRT", "BKK")], return_segments=[seg("TG", "TG2", "BKK", "NRT")]),
            fare(site="D", price=80000, segments=[seg("NH", "NH1", "NRT", "BKK")], return_segments=[seg("NH", "NH2", "BKK", "NRT")]),
            fare(site="E", price=90000, segments=[seg("KE", "KE1", "NRT", "BKK")], return_segments=[seg("KE", "KE2", "BKK", "NRT")]),
        ]
        plan = prepare.build_plan(self.conn, make_cfg(), dict(BASE_PARAMS), NOW, self.tmp)
        log_dir = pathlib.Path(plan["log_dir"])
        (log_dir / "results.json").write_text(json.dumps({"fares": fares, "sales": [
            {"sale_id": "x", "airline": "ZG", "name": "s", "market": "JP", "sale_start": "2026-11-20",
             "source_url": "https://e.com/s", "verified_at": "2026-11-29T10:00:00+09:00"}]}), encoding="utf-8")
        p = ingest.preview(self.conn, make_cfg(), log_dir, NOW, fake_fx)
        self.assertEqual([t["rank"] for t in p["combo_top"]], [1, 2, 3, 4, 5])
        self.assertTrue(p["combo_top"][0]["final"])
        self.assertEqual(p["combo_threshold_jpy"], 98000)                # 5位の総額(90,000 + 手荷物 8,000)
        self.assertEqual((p["out_top"], p["back_top"]), ([], []))
        self.assertEqual([t["rank"] for t in p["verify_targets"]], [2, 3, 4])  # 最終確認済み(1位)を除く上位3件
        self.assertEqual(sorted(x.name for x in log_dir.iterdir()), ["params.json", "results.json"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 0)


class SaleWatchTest(LogTestCase):
    def sale(self, **kw):
        s = {"sale_id": "x", "airline": "ZG", "name": "세일", "market": "JP", "source_url": "https://e.com/s",
             "verified_at": "2026-11-29T10:00:00+09:00", "official": True}
        s.update(kw)
        return s

    def run_sales(self, payload, now=NOW):
        from fdf import salewatch
        plan = salewatch.prepare(self.conn, make_cfg(), now, self.tmp / "sale")
        log_dir = pathlib.Path(plan["log_dir"])
        (log_dir / "results.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        summary = salewatch.ingest(self.conn, make_cfg(), log_dir, now, fake_fx)
        return summary, (log_dir / "report.md").read_text(encoding="utf-8"), log_dir

    def test_report_sections(self):
        payload = {"sales": [
            self.sale(sale_id="zg-now", sale_start="2026-11-20", sale_end="2026-12-02"),            # D-3 → 곧 종료
            self.sale(sale_id="jl-next", airline="JL", name="새해 세일", sale_start="2026-12-09", sale_end="2026-12-20"),
            self.sale(sale_id="7c-past", airline="7C", name="연말 특가", sale_start="2025-12-10", sale_end="2025-12-20"),
            self.sale(sale_id="zg-past", name="작년 세일", sale_start="2025-12-15", sale_end="2025-12-26"),  # ZG는 진행 중 → 예상 제외
            self.sale(sale_id="ke-far", airline="KE", name="봄 특가", sale_start="2026-04-01", sale_end="2026-04-10"),
        ]}
        summary, text, _ = self.run_sales(payload)
        self.assertEqual(summary["sales"], 5)
        active = text.split("## 진행 중 특가")[1].split("##")[0]
        self.assertIn("ZIPAIR(ZG) | 세일 | 2026-12-02 (D-3) ⚠️ 곧 종료", active)
        self.assertIn("전체 (미확인)", active)
        upcoming = text.split("## 예정 특가")[1].split("##")[0]
        self.assertIn("2026-12-09 (D-10) 🔔 곧 시작", upcoming)
        pred = text.split("특가 가능성")[1].split("##")[0]
        self.assertIn("Jeju Air(7C) | 2026-12-10 전후", pred)
        self.assertNotIn("ZIPAIR(ZG)", pred)
        self.assertNotIn("Korean Air(KE)", pred)
        self.assertIn("발표 아님", text)

    def test_global_sale_visible_in_fare_search_plan(self):
        self.run_sales({"sales": [self.sale(sale_id="zg-now", sale_start="2026-11-20", sale_end="2026-12-20")]})
        plan = prepare.build_plan(self.conn, make_cfg(), dict(BASE_PARAMS), NOW, self.tmp)
        self.assertEqual([s["sale_id"] for s in plan["known_sales"]], ["zg-now"])
        self.assertEqual(plan["known_sales"][0]["route_id"], "*")

    def test_rejects_fares_and_bad_route_key_and_double_ingest(self):
        from fdf import salewatch
        with self.assertRaises(salewatch.SaleWatchError):
            self.run_sales({"fares": [fare()]})
        summary, text, log_dir = self.run_sales(
            {"sales": [self.sale(route_key="bangkok", sale_start="2026-11-20", sale_end="2026-12-20")]},
            now=NOW + timedelta(seconds=1))
        self.assertEqual(summary["sales"], 0)
        self.assertIn("route_key", text)
        with self.assertRaises(salewatch.SaleWatchError):
            salewatch.ingest(self.conn, make_cfg(), log_dir, NOW, fake_fx)


class AdultsTest(LogTestCase):
    """大人の人数: price は N 人分の合計、カレンダー・省略下限は 1 人分 × N で比べる。"""

    def test_prepare_adults_validation_and_params(self):
        p = prepare.build_params("TYO-BKK", "도쿄-방콕", ["NRT"], ["BKK"], "2027-02-06", None, "2027-02-09", False, 1,
                                 None, "2")
        self.assertEqual(p["adults"], 2)
        self.assertEqual(prepare.build_params("TYO-BKK", "x", ["NRT"], ["BKK"], "2027-02-06", None, None, True, 1)["adults"], 1)
        for bad in ("0", "-1", "abc", "1.5", "", 0, -2, 1.0, True, None):
            with self.assertRaises(prepare.PrepareError, msg=repr(bad)):
                prepare.build_params("TYO-BKK", "x", ["NRT"], ["BKK"], "2027-02-06", None, None, True, 1, None, bad)
        with self.assertRaises(prepare.PrepareError):  # --set で上書きしても同じ検証
            prepare.build_params("TYO-BKK", "x", ["NRT"], ["BKK"], "2027-02-06", None, None, True, 1,
                                 prepare.parse_overrides(["adults=0"]), 2)
        plan = prepare.build_plan(self.conn, make_cfg(), {**BASE_PARAMS, "adults": 3}, NOW, self.tmp)
        saved = json.loads((pathlib.Path(plan["log_dir"]) / "params.json").read_text(encoding="utf-8"))
        self.assertEqual((saved["adults"], plan["conditions"]["adults"]), (3, 3))

    def test_cli_rejects_bad_adults_before_creating_folder(self):
        import contextlib
        import io
        from unittest import mock
        from fdf import __main__ as cli
        root = self.tmp / "search_log"
        depart = (datetime.now(JST).date() + timedelta(days=60)).isoformat()
        args = ["--db", ":memory:", "prepare", "--key", "TYO-BKK", "--name", "x", "--origin", "NRT",
                "--destination", "BKK", "--depart", depart, "--one-way", "--adults"]
        err = io.StringIO()
        with mock.patch.object(prepare, "LOG_ROOT", root), contextlib.redirect_stderr(err), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = cli.main(args + ["0"])
            self.assertFalse(root.exists())                       # 不正な人数ではフォルダを作らない
            ok = cli.main(args + ["2"])                            # 対照: 正しい人数なら同じ場所に作られる
        self.assertEqual(rc, 1)
        self.assertIn("성인 인원은 1 이상의 정수", err.getvalue())
        self.assertEqual(ok, 0)
        made = list(root.iterdir())
        self.assertEqual(len(made), 1)
        self.assertEqual(json.loads((made[0] / "params.json").read_text(encoding="utf-8"))["adults"], 2)

    def test_adults_in_defaults_rejected_and_old_params_default_to_one(self):
        src = config.ROOT / "config"
        with tempfile.TemporaryDirectory() as d:
            for f in ("airlines.toml", "settings.toml"):
                shutil.copy(src / f, d)
            pathlib.Path(d, "routes.toml").write_text("[defaults]\nadults = 2\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "묻는 항목"):
                config.load(pathlib.Path(d))
        log_dir = self.tmp / "old"
        log_dir.mkdir()
        (log_dir / "params.json").write_text(json.dumps(BASE_PARAMS, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(ingest.load_route(make_cfg(), log_dir).adults, 1)
        with self.assertRaisesRegex(ValueError, "1 이상의 정수"):
            route_of(adults=0)

    def test_fare_adults_match_mismatch_missing(self):
        two = route_of(adults=2)
        self.assertEqual(validate_fare(fare(adults=2), two, NOW, 14)["adults"], 2)
        with self.assertRaisesRegex(ValidationError, "성인 1명 ≠ 이번 실행 성인 2명"):
            validate_fare(fare(adults=1), two, NOW, 14)
        with self.assertRaisesRegex(ValidationError, "adults 누락"):
            validate_fare(fare(), two, NOW, 14)
        for bad in ("2", 2.0, True):
            with self.assertRaisesRegex(ValidationError, "adults 형식 오류"):
                validate_fare(fare(adults=bad), two, NOW, 14)
        one = route_of()
        self.assertEqual(validate_fare(fare(), one, NOW, 14)["adults"], 1)  # 旧形式は 1 人実行だけ受け付ける
        with self.assertRaisesRegex(ValidationError, "성인 2명 ≠ 이번 실행 성인 1명"):
            validate_fare(fare(adults=2), one, NOW, 14)

    def test_report_totals_per_person_and_mismatch_rejected(self):
        fares = [fare(adults=2, price=100000, baggage_fee=16000),        # 2人分 116,000 → 1人 58,000
                 fare(adults=1, site="JAL", price=40000),                 # 人数違い → この1件だけ拒否
                 fare(site="NoAdults", price=30000)]                      # 人数なし(2人実行) → 拒否
        summary, text, log_dir = self.run_once({"fares": fares}, adults=2, target_price_jpy=100000)
        self.assertEqual((summary["fares"], summary["adults"], summary["best_total_jpy"]), (1, 2, 116000))
        reasons = " | ".join(why for _, _, why in summary["rejected"])
        self.assertIn("성인 1명 ≠ 이번 실행 성인 2명", reasons)
        self.assertIn("adults 누락", reasons)
        self.assertIn("왕복, 성인 2명,", text.split("\n## ")[0])
        self.assertIn("| 1 | ¥116,000 (1인 ¥58,000) | 왕복 |", combo(text))
        self.assertIn("**1위 ¥116,000 (1인 ¥58,000) —", combo(text))
        self.assertNotIn("목표가", text)                                     # 目標価格は合計と比べる(1人分ではない)
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        self.assertIn("성인 2명", html)
        self.assertIn("(1인 ¥58,000)", html)

    def test_one_adult_report_has_no_per_person(self):
        _, text, log_dir = self.run_once({"fares": [fare()]})
        self.assertIn("왕복, 성인 1명,", text)
        self.assertIn("| 1 | ¥58,000 | 왕복 |", combo(text))
        self.assertNotIn("1인 ¥", text)
        self.assertIn("성인 1명", (log_dir / "report.html").read_text(encoding="utf-8"))

    def test_calendar_combos_multiplied_by_adults(self):
        params = dict(InputDatesViewTest.PARAMS, adults=2)
        fares = [fare(adults=2, depart_date="2027-02-11", return_date="2027-02-14", price=120000, baggage_fee=16000)]
        calendar = [
            {"airline": "ZG", "direction": "out", "date": "2027-02-12", "price": 70000, "currency": "JPY",
             "source_url": "https://example.com/cal"},
            {"airline": "ZG", "direction": "back", "date": "2027-02-15", "price": 30000, "currency": "JPY",
             "source_url": "https://example.com/cal"},
        ]
        _, text, log_dir = self.run_once({"fares": fares, "calendar": calendar}, **params)
        near = nearby(text)
        self.assertIn("≈¥200,000", near)                          # (70,000 + 30,000) × 2
        self.assertNotIn("≈¥100,000", near)
        self.assertIn("| 1 | ¥136,000 (1인 ¥68,000) |", combo_table(text))   # 詳細確認は合計のまま
        self.assertIn("× 성인 2명", near)
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        self.assertIn("≈¥200,000", html)
        self.assertIn("× 성인 2명", html)

    def test_pruned_lower_bound_multiplied_by_adults(self):
        pruned = [{"airline": "VZ", "dates": "2027-02-10 / 2027-02-15", "lower_bound": 30000, "currency": "JPY",
                   "best_total_jpy": 58000, "source_url": "https://example.com/v", "category": "direct"}]
        summary, text, _ = self.run_once({"fares": [fare(adults=2)], "pruned": pruned}, adults=2)
        self.assertEqual(summary["pruned"][0]["lower_jpy"], 60000)
        sec = section(text, "달력 최저가가 비싸")
        self.assertIn("| ¥60,000 (1인 30,000 JPY × 2명) | ¥58,000 |", sec)
        self.assertNotIn("하한이 당시 기준보다 낮음", sec)            # 1人分 30,000 だけなら低いと誤判定される
        # 1 人実行なら同じ下限は基準より低い
        _, text1, _ = self.run_once({"fares": [fare()], "pruned": pruned}, now=NOW + timedelta(seconds=1))
        self.assertIn("⚠ 하한이 당시 기준보다 낮음", section(text1, "달력 최저가가 비싸"))

    def test_previous_best_only_same_adults(self):
        self.run_once({"fares": [fare(price=60000)]})                                      # 1人 68,000
        _, text, _ = self.run_once({"fares": [fare(adults=2, price=100000)]}, now=NOW + timedelta(seconds=1),
                                   adults=2)                                               # 2人 108,000
        self.assertIn("같은 조건의 이전 검색 없음", text)
        _, text, _ = self.run_once({"fares": [fare(adults=2, price=90000)]}, now=NOW + timedelta(seconds=2),
                                   adults=2)
        self.assertIn("**이전 검색보다 저렴** ¥98,000 (이전 최저 ¥108,000", text)

    def test_previous_best_old_summary_counts_as_one_adult(self):
        _, _, first = self.run_once({"fares": [fare(price=60000)]})
        sp = first / "summary.json"
        s = json.loads(sp.read_text(encoding="utf-8"))
        del s["adults"]                                                                    # 旧形式の summary
        sp.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
        _, text, _ = self.run_once({"fares": [fare(price=50000)]}, now=NOW + timedelta(seconds=1))
        self.assertIn("(이전 최저 ¥68,000", text)
        _, text2, _ = self.run_once({"fares": [fare(adults=2, price=50000)]}, now=NOW + timedelta(seconds=2), adults=2)
        self.assertIn("같은 조건의 이전 검색 없음", text2)

    def test_cli_report_regeneration_does_not_multiply_twice(self):
        """summary の lower_jpy は ×N 済み・カレンダーは 1 人分のまま保存 → 再生成でも ×N は 1 回だけ。"""
        import contextlib
        import io
        from fdf import __main__ as cli
        params = dict(InputDatesViewTest.PARAMS, adults=2)
        fares = [fare(adults=2, depart_date="2027-02-11", return_date="2027-02-14", price=120000, baggage_fee=16000)]
        calendar = [
            {"airline": "ZG", "direction": "out", "date": "2027-02-12", "price": 70000, "currency": "JPY",
             "source_url": "https://example.com/cal"},
            {"airline": "ZG", "direction": "back", "date": "2027-02-15", "price": 30000, "currency": "JPY",
             "source_url": "https://example.com/cal"},
        ]
        pruned = [{"airline": "VZ", "dates": "2027-02-10 / 2027-02-15", "lower_bound": 30000, "currency": "JPY",
                   "best_total_jpy": 58000, "source_url": "https://example.com/v", "category": "direct"}]
        summary, _, log_dir = self.run_once({"fares": fares, "calendar": calendar, "pruned": pruned}, **params)
        self.assertEqual(summary["pruned"][0]["lower_jpy"], 60000)
        (log_dir / "report.md").unlink()
        (log_dir / "report.html").unlink()
        with contextlib.redirect_stdout(io.StringIO()):
            rc = cli.main(["--db", ":memory:", "report", str(log_dir)])
        self.assertEqual(rc, 0)
        text = (log_dir / "report.md").read_text(encoding="utf-8")
        sec = section(text, "달력 최저가가 비싸")
        self.assertIn("| ¥60,000 (1인 30,000 JPY × 2명) | ¥58,000 |", sec)
        self.assertNotIn("¥120,000", sec)                         # 30,000 × 2 × 2 にならない
        self.assertNotIn("하한이 당시 기준보다 낮음", sec)
        near = nearby(text)
        self.assertIn("≈¥200,000", near)                          # (70,000 + 30,000) × 2
        self.assertNotIn("≈¥400,000", near)
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        self.assertIn("달력 하한 ¥60,000 (1인 30,000 JPY × 2명) ≥ 기준 ¥58,000", html)
        self.assertIn("≈¥200,000", html)
        self.assertNotIn("≈¥400,000", html)

    def test_one_way_calendar_multiplied_and_note_in_html(self):
        fares = [fare(adults=2, trip="one-way", return_date=None, return_segments=None, price=50000)]   # 2人 58,000
        calendar = [{"airline": "ZG", "direction": "out", "date": "2027-02-12", "price": 30000, "currency": "JPY",
                     "fare_basis": "one-way", "source_url": "https://example.com/cal"},
                    {"airline": "VZ", "direction": "out", "date": "2027-03-02", "price": 20000, "currency": "JPY",
                     "fare_basis": "one-way", "source_url": "https://example.com/vz"}]   # 入力範囲外(±3日)
        _, text, log_dir = self.run_once({"fares": fares, "calendar": calendar}, trip="one-way", adults=2)
        out = out_top(text)
        self.assertIn("| 02-12 | ZG (달력) | 시각 미확인 | ✅ 직항 | ≈¥60,000 (1인 ¥30,000) |", out)   # 1人 30,000 × 2
        self.assertIn("1인 ¥30,000 × 2명", out)
        self.assertNotIn("≈¥30,000", out)
        row = next(row for row in nearby_rows(text) if row["총액"] == "≈¥40,000 (1인 ¥20,000)")
        self.assertIn("03-02 · VZ 달력", row["출국편(현지)"])       # 入力日程外だけが周辺推定
        self.assertNotIn("귀국편(현지)", row)
        self.assertNotIn("③", text)
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        self.assertIn("≈¥60,000", html)
        self.assertIn("≈ 추정 = 달력 최저가로 만든 추정 × 성인 2명", html)
        # 1 人なら人数注記は付かない
        _, text1, one = self.run_once({"fares": [fare(trip="one-way", return_date=None, return_segments=None)],
                                       "calendar": calendar}, now=NOW + timedelta(seconds=1), trip="one-way")
        self.assertIn("≈¥30,000", out_top(text1))
        self.assertNotIn("× 성인", (one / "report.html").read_text(encoding="utf-8"))

    def test_round_html_notes_per_section(self):
        params = dict(InputDatesViewTest.PARAMS, adults=2)
        fares = [fare(adults=2, depart_date="2027-02-11", return_date="2027-02-14", price=120000, baggage_fee=16000)]
        _, _, log_dir = self.run_once({"fares": fares}, **params)
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        self.assertEqual(html.count("≈ 추정 = 달력 최저가로 만든 추정 × 성인 2명"), 1)   # 推定の注記は④の下に 1 回
        self.assertEqual(html.count("이 방향의 편도 운임 기록이 없습니다"), 2)           # ②③とも片道記録なし

    def test_make_route_rejects_string_adults(self):
        # 文字列を数値にするのは CLI 入口(prepare.parse_adults)だけ。params.json は prepare が int で書くので
        # make_route・validate_fare と同じく文字列 "2" は形式違反として止める(手編集・破損の検出)
        with self.assertRaisesRegex(ValueError, "1 이상의 정수"):
            route_of(adults="2")
        self.assertEqual(route_of(adults=2).adults, 2)


def ow(direction, day, carrier="ZG", price=20000, bag=3000, **kw):
    """片道運賃(往路 NRT→BKK / 復路 BKK→NRT)。"""
    a, b = ("NRT", "BKK") if direction == "out" else ("BKK", "NRT")
    segs = kw.pop("segments", None) or [seg(carrier, f"{carrier}{1 if direction == 'out' else 2}", a, b)]
    return fare(trip="one-way", depart_date=day, return_date=None, segments=segs, return_segments=None,
                price=price, baggage_fee=bag, site=kw.pop("site", carrier), **kw)


def cal(airline, direction, day, price, basis=None, **kw):
    e = {"airline": airline, "direction": direction, "date": day, "price": price, "currency": "JPY",
         "source_url": f"https://example.com/{airline}-{direction}"}
    if basis is not None:
        e["fare_basis"] = basis
    e.update(kw)
    return e


class MixedAirlineTest(LogTestCase):
    """往路・復路で航空会社を混ぜる: ①推奨組み合わせ、≈周辺推定、②③片道 TOP、省略区分。"""
    PARAMS = InputDatesViewTest.PARAMS   # 出発 2/11・帰国 2/14・±1日 → 往路 2/10~2/12・復路 2/13~2/15

    def round_fare(self, price=60000, **kw):
        return fare(depart_date="2027-02-11", return_date="2027-02-14", price=price, **kw)

    def test_cross_airline_one_way_combo_beats_round_fare(self):
        fares = [self.round_fare(),                                                  # 往復 68,000
                 ow("out", "2027-02-11", "JL", 25000),                                # 28,000
                 ow("back", "2027-02-14", "VZ", 30000)]                               # 33,000
        _, text, log_dir = self.run_once({"fares": fares}, **self.PARAMS)
        top = combo_table(text)
        self.assertIn("| 1 | ¥61,000 | 편도+편도 ⚠ 항공권 2장(변경·환불·수하물 따로) | JL JL1 + VZ VZ2 |", top)
        self.assertIn("| 2 | ¥68,000 | 왕복 | ZG ZG51/ZG52 |", top)
        self.assertIn("[JL](https://example.com/a) + [VZ](https://example.com/a)", top)
        self.assertIn("**1위 ¥61,000 — JL JL1 + VZ VZ2** (✅ 직항 + ✅ 직항) ⚠ 항공권 2장", combo(text))
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        self.assertIn("편도+편도 ⚠ 항공권 2장(변경·환불·수하물 따로)", html)
        p = ingest.preview(self.conn, make_cfg(), log_dir, NOW, fake_fx)
        self.assertEqual(p["combo_top"][0]["kind"], "편도+편도 ⚠ 항공권 2장(변경·환불·수하물 따로)")
        self.assertEqual([t["rank"] for t in p["verify_targets"]], [1, 2])    # 最終確認されていない上位

    def test_round_fare_ranks_first_when_cheaper(self):
        fares = [self.round_fare(price=40000),                                       # 48,000
                 ow("out", "2027-02-11", "JL", 25000), ow("back", "2027-02-14", "VZ", 30000)]
        _, text, _ = self.run_once({"fares": fares}, **self.PARAMS)
        top = combo_table(text)
        self.assertIn("| 1 | ¥48,000 | 왕복 |", top)
        self.assertIn("| 2 | ¥61,000 | 편도+편도 ⚠ 항공권 2장", top)

    def test_estimates_separate_and_pairing_rules(self):
        fares = [self.round_fare(), ow("out", "2027-02-11", "JL", 25000,             # 往復 68,000 / JL 片道 28,000
                 segments=[seg("JL", "JL1", "NRT", "BKK", "2027-02-11T13:20", "2027-02-11T18:35")])]
        calendar = [
            cal("ZG", "out", "2027-02-10", 20000, "round-split"),
            cal("JL", "back", "2027-02-13", 10000, "round-split"),   # 他社の往復内訳とは組まない
            cal("ZG", "back", "2027-02-13", 25000, "round-split"),   # ZG+ZG = 45,000
            cal("AK", "out", "2027-02-12", 15000, "one-way"),
            cal("VZ", "back", "2027-02-15", 16000, "one-way"),       # AK+VZ = 31,000(他社の片道どうし)
        ]
        _, text, log_dir = self.run_once({"fares": fares, "calendar": calendar}, **self.PARAMS)
        rows = nearby_rows(text)
        self.assertEqual([row["총액"] for row in rows], ["≈¥31,000", "≈¥44,000", "≈¥45,000", "¥68,000"])
        self.assertEqual(rows[0]["상태"], "≈ 추정")
        self.assertIn("02-12 · AK 달력", rows[0]["출국편(현지)"])
        self.assertIn("02-15 · VZ 달력", rows[0]["귀국편(현지)"])
        self.assertIn("⚠ 항공권 2장", rows[0]["구성"])
        self.assertEqual(rows[0]["입력 날짜 1위 대비"], "−¥37,000")
        # 片道カレンダー + 確定片道(JL 2/11 28,000)
        outbound, inbound = rows[1]["출국편(현지)"], rows[1]["귀국편(현지)"]
        self.assertEqual(outbound, "02-11 · JL1 · ✅ 직항 · NRT 13:20→BKK 18:35 · ¥28,000")
        self.assertEqual(inbound, "02-15 · VZ 달력 · ✅ 직항 · 편명·시각 미확인 · ≈¥16,000")
        self.assertIn("02-10 · ZG 달력·왕복 내역", rows[2]["출국편(현지)"])
        # 入力日程の確定も④に入る(①と重複して見えてよい)
        self.assertTrue(rows[3]["상태"].startswith("● 확정"))
        self.assertEqual(rows[3]["구성"], "3박 · 왕복")
        self.assertEqual(rows[3]["입력 날짜 1위 대비"], "입력 날짜 · 기준")
        near = nearby(text)
        self.assertNotIn("≈¥30,000", near)          # ZG 往路(往復内訳) + JL 復路(往復内訳) は組まない
        self.assertFalse(any(row["출국편(현지)"].startswith("02-12") and row["귀국편(현지)"].startswith("02-13")
                             for row in rows))               # 片道カレンダーと往復内訳も組まない
        top = combo_table(text)
        self.assertNotIn("¥31,000", top)            # 推定は ① に混ぜない
        self.assertIn("| 1 | ¥68,000 | 왕복 |", top)
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        html_nearby = html.split("<h2>④")[1].split("<h2>⑤")[0]
        self.assertIn('<th scope="col">출국편(현지)</th>', html_nearby)
        self.assertIn(f'<td class="wrap">{outbound}</td><td class="wrap">{inbound}</td>', html_nearby)
        self.assertIn("<td>≈¥31,000</td>", html_nearby)

    def test_old_calendar_without_fare_basis_is_round_split(self):
        from fdf import report, views
        self.assertEqual(views.fare_basis({}), "round-split")
        _, _, log_dir = self.run_once({"fares": [self.round_fare()]}, **self.PARAMS)
        cfg = make_cfg()
        route = ingest.load_route(cfg, log_dir)
        fares = json.loads((log_dir / "fares.json").read_text(encoding="utf-8"))
        old = [  # 旧 summary.json の calendar(fare_basis なし)
            {"airline": "ZG", "direction": "out", "date": "2027-02-10", "price": 20000, "currency": "JPY", "stops": 0,
             "price_jpy": 20000, "source_url": "https://example.com/z", "booking_url": None},
            {"airline": "JL", "direction": "back", "date": "2027-02-13", "price": 10000, "currency": "JPY", "stops": 0,
             "price_jpy": 10000, "source_url": "https://example.com/j", "booking_url": None}]
        text, _, _ = report.build_from_log(self.conn, cfg, route, log_dir, fares, [], [], NOW, calendar=old)
        rows = nearby_rows(text)
        self.assertEqual(len(rows), 1)                                # 入力日程の確定だけ(他社の往復内訳は組まない)
        self.assertTrue(rows[0]["상태"].startswith("● 확정"))
        self.assertIn("편도 운임 기록이 없습니다", out_top(text))     # 往復内訳は②③⑤にも出ない
        self.assertIn("편도 운임 기록이 없습니다", back_top(text))
        self.assertNotIn("(달력)", by_date(text))

    def test_invalid_fare_basis_rejected_item_only(self):
        calendar = [cal("AK", "out", "2027-02-12", 15000, "oneway"), cal("AK", "out", "2027-02-10", 15000, 1),
                    cal("AK", "out", "2027-02-11", 18000, "one-way")]
        summary, _, _ = self.run_once({"fares": [self.round_fare()], "calendar": calendar}, **self.PARAMS)
        self.assertEqual([e["date"] for e in summary["calendar"]], ["2027-02-11"])
        reasons = [why for k, _, why in summary["rejected"] if k == "달력"]
        self.assertEqual(len(reasons), 2)
        self.assertTrue(all("fare_basis 는 one-way/round-split" in r for r in reasons))

    def test_direction_top_rows(self):
        params = dict(self.PARAMS, adults=2)
        fares = [self.round_fare(adults=2, price=100000),
                 ow("out", "2027-02-11", "JL", 50000, 6000, adults=2)]                # 2人 56,000
        calendar = [
            cal("JL", "out", "2027-02-11", 20000, "one-way"),       # 同じ航空会社・日付の詳細あり → 行を出さない
            cal("AK", "out", "2027-02-12", 15000, "one-way", stops=1),   # 周辺日 → ②に出ず⑤に出る
            cal("ZG", "out", "2027-02-10", 10000, "round-split"),   # 往復内訳は入れない
            cal("AK", "out", "2027-02-14", 9000, "one-way"),        # 往路の対象日外
            cal("VZ", "back", "2027-02-15", 16000, "one-way", taxes_included=True, bag_included=False),
        ]
        _, text, log_dir = self.run_once({"fares": fares, "calendar": calendar}, **params)
        out = out_top(text)
        rows = [ln for ln in out.splitlines() if ln.startswith("| ") and not ln.startswith("| 순위")]
        self.assertEqual(len(rows), 1)                               # ②は入力出国日(2/11)だけ
        self.assertTrue(rows[0].startswith("| 1 | 02-11 | JL JL1 | 시각 미확인 | ✅ 직항 | ¥56,000 (1인 ¥28,000) | 검색 화면"))
        for absent in ("ZG", "JL (달력)", "AK", "02-12"):
            self.assertNotIn(absent, out)
        self.assertIn("이 방향의 편도 운임 기록이 없습니다", back_top(text))   # ③は入力帰国日(2/14)だけ
        # ⑤日付別: 出国日の昇順 → 帰国日の昇順、対象日外(2/14 出国)はなし
        import re
        heads = re.findall(r"^### (출국|귀국) (\d\d-\d\d)", by_date(text), re.M)
        self.assertEqual(heads, [("출국", "02-10"), ("출국", "02-11"), ("출국", "02-12"),
                                 ("귀국", "02-13"), ("귀국", "02-14"), ("귀국", "02-15")])
        self.assertIn("### 출국 02-11 (입력 날짜) · 최저 ¥56,000", by_date(text))
        self.assertIn("### 출국 02-12 · 최저 ≈¥30,000", by_date(text))
        self.assertIn("| 1 | 02-12 | AK (달력) | 시각 미확인 | 🔁 경유(경유지 미확인) | ≈¥30,000 (1인 ¥15,000) |",
                      date_block(text, "출국 02-12"))
        self.assertIn("이 날짜의 편도 운임 기록이 없습니다", date_block(text, "출국 02-10"))   # 往復内訳だけの日
        self.assertIn("| 1 | 02-15 | VZ (달력) | 시각 미확인 | ✅ 직항 | ≈¥32,000 (1인 ¥16,000) | "
                      "≈ 달력 최저가 · 1인 ¥16,000 × 2명 · 세금 포함 · 수하물 별도 |", date_block(text, "귀국 02-15"))
        p = ingest.preview(self.conn, make_cfg(), log_dir, NOW, fake_fx)
        self.assertEqual([(r["kind"], r["total_jpy"]) for r in p["out_top"]], [("상세", 56000)])
        self.assertEqual(p["back_top"], [])

    def test_direction_top_n_setting(self):
        cfg = make_cfg()
        cfg.settings["report"] = {**cfg.settings["report"], "direction_top_n": 1}
        fares = [ow("out", "2027-02-11", "JL", 25000), ow("out", "2027-02-11", "VZ", 20000),
                 ow("out", "2027-02-12", "AK", 30000), ow("out", "2027-02-12", "TG", 31000)]
        _, text, _ = self.run_once({"fares": fares}, cfg=cfg, **self.PARAMS)
        out = out_top(text)
        self.assertIn("② 출국 편도 TOP 1", text)
        self.assertIn("⑤ 날짜별 편도 TOP 1", text)
        self.assertIn("VZ VZ1", out)
        self.assertNotIn("JL JL1", out)
        block = date_block(text, "출국 02-12")
        self.assertIn("AK AK1", block)
        self.assertNotIn("TG TG1", block)                            # ⑤の各表も direction_top_n 件
        from fdf import report
        self.assertEqual(report.direction_top_n({"top_n": 5}), 10)   # 設定がなければ 10

    def test_direction_rows_follow_time_windows(self):
        fares = [ow("out", "2027-02-11", "JL", segments=[seg("JL", "JL1", "NRT", "BKK", "2027-02-11T18:00", "2027-02-11T23:00")]),
                 ow("out", "2027-02-11", "VZ", 25000, segments=[seg("VZ", "VZ1", "NRT", "BKK", "2027-02-11T10:00", "2027-02-11T15:00")]),
                 ow("out", "2027-02-11", "TG", 30000)]
        calendar = [cal("AK", "out", "2027-02-11", 15000, "one-way")]
        _, text, _ = self.run_once({"fares": fares, "calendar": calendar}, out_depart_window=["08:00", "12:00"],
                                   **self.PARAMS)
        out = out_top(text)
        self.assertNotIn("JL JL1", out)                                  # 条件外は除く
        self.assertIn("| VZ VZ1 | 10:00→15:00 |", out)
        self.assertIn("가는 편 출발 시각 미확인", out)                     # 時刻不明は印付きで残す
        self.assertIn("AK (달력)", out)
        self.assertIn("시간 조건 충족 여부 미확인", out)
        self.assertNotIn("JL JL1", by_date(text))

    def test_pruned_categories_new_and_old(self):
        pruned = [
            {"airline": "MH", "dates": "2027-02-11 / 2027-02-14", "lower_bound": 70000, "currency": "JPY",
             "best_total_jpy": 68000, "source_url": "https://example.com/m", "category": "round"},
            {"airline": "AK", "dates": "2027-02-11", "lower_bound": 40000, "currency": "JPY", "pair_total_jpy": 30000,
             "best_total_jpy": 68000, "source_url": "https://example.com/a", "category": "out"},   # 40,000 + 30,000
            {"airline": "VZ", "dates": "2027-02-14", "lower_bound": 40000, "currency": "JPY",
             "best_total_jpy": 68000, "source_url": "https://example.com/v", "category": "back"},   # 相手なし → ⚠
            {"airline": "JL", "dates": "2027-02-11 / 2027-02-14", "lower_bound": 70000, "currency": "JPY",
             "best_total_jpy": 68000, "source_url": "https://example.com/j", "category": "via"},    # 旧形式
            {"airline": "X", "dates": "2027-02-11", "lower_bound": 70000, "currency": "JPY",
             "best_total_jpy": 68000, "source_url": "https://example.com/x", "category": "direct-ish"},
            {"airline": "Y", "dates": "2027-02-11", "lower_bound": 70000, "currency": "JPY", "pair_total_jpy": "abc",
             "best_total_jpy": 68000, "source_url": "https://example.com/y", "category": "out"},
        ]
        summary, text, _ = self.run_once({"fares": [self.round_fare()], "pruned": pruned}, **self.PARAMS)
        self.assertEqual([p["category"] for p in summary["pruned"]], ["round", "out", "back", "via"])
        self.assertEqual(summary["pruned"][1]["lower_jpy"], 70000)
        sec = section(text, "달력 최저가가 비싸")
        self.assertIn("| 왕복 | MH |", sec)
        self.assertIn("| 편도 가는 편 | AK | 2027-02-11 | ¥70,000 (반대 방향 편도 ¥30,000 포함) | ¥68,000 |", sec)
        self.assertIn("| 편도 오는 편 | VZ | 2027-02-14 | ¥40,000 | ¥68,000 |", sec)
        self.assertIn("⚠ 하한이 당시 기준보다 낮음", sec.split("| VZ |")[1].split("\n")[0])
        self.assertIn("| 🔁 한국 경유 | JL |", sec)
        self.assertIn("⚠ 추천 조합 TOP 5 후보가 1건뿐", sec.split("| MH |")[1].split("\n")[0])
        reasons = " | ".join(why for k, _, why in summary["rejected"] if k == "생략 기록")
        self.assertIn("category 는 round/out/back/direct/via", reasons)
        self.assertIn("pair_total_jpy 형식 오류", reasons)

    def test_pruned_pair_multiplied_once_for_adults(self):
        pruned = [{"airline": "AK", "dates": "2027-02-11", "lower_bound": 20000, "currency": "JPY", "pair_total_jpy": 50000,
                   "best_total_jpy": 80000, "source_url": "https://example.com/a", "category": "out"}]
        summary, text, _ = self.run_once({"fares": [self.round_fare(adults=2)], "pruned": pruned}, adults=2, **self.PARAMS)
        self.assertEqual(summary["pruned"][0]["lower_jpy"], 90000)    # 1人 20,000 × 2 + 相手(2人分) 50,000
        self.assertIn("¥90,000 (1인 20,000 JPY × 2명 · 반대 방향 편도 ¥50,000 포함)", section(text, "달력 최저가가 비싸"))

    def test_neighbor_mixes_confirmed_and_estimates(self):
        fares = [self.round_fare(),                                                     # 入力日程 68,000(①)
                 fare(site="MH", depart_date="2027-02-10", return_date="2027-02-13",
                      segments=[seg("MH", "MH1", "NRT", "BKK", "2027-02-10T20:00", "2027-02-11T01:30")],
                      return_segments=[seg("MH", "MH2", "BKK", "NRT", "2027-02-13T09:30", "2027-02-13T17:00")],
                      price=50000),                                                     # 周辺の往復 58,000
                 ow("out", "2027-02-12", "JL", 25000), ow("back", "2027-02-15", "VZ", 30000)]   # 周辺の片道2枚 61,000
        calendar = [cal("MH", "out", "2027-02-10", 20000, "round-split"),
                    cal("MH", "back", "2027-02-13", 25000, "round-split"),   # 45,000 だが同じ日程・同じ構成(MH 往復)に確定 → 出さない
                    cal("MH", "back", "2027-02-14", 38000, "round-split"),   # 58,000(確定と同額 → 確定が先)
                    cal("ZG", "out", "2027-02-10", 30000, "round-split"),
                    cal("ZG", "back", "2027-02-13", 30000, "round-split"),   # 同じ日程でも構成(ZG)が違えば推定を出す
                    cal("JL", "out", "2027-02-12", 15000, "one-way")]        # JL+VZ 48,000 は確定と同じ日程・構成 → 出さない
        _, text, log_dir = self.run_once({"fares": fares, "calendar": calendar}, **self.PARAMS)
        self.assertIn("검색 범위 전체 최저 총액 ¥58,000", text)
        rows = nearby_rows(text)
        self.assertEqual([row["총액"] for row in rows], ["¥58,000", "≈¥58,000", "≈¥60,000", "¥61,000", "¥68,000"])
        self.assertEqual(rows[0]["상태"], "● 확정 · 검색 화면")
        self.assertEqual(rows[0]["입력 날짜 1위 대비"], "−¥10,000")
        self.assertEqual(rows[0]["출국편(현지)"], "02-10 · MH1 · ✅ 직항 · NRT 20:00→BKK 01:30 · 02-11 도착")
        self.assertEqual(rows[0]["귀국편(현지)"], "02-13 · MH2 · ✅ 직항 · BKK 09:30→NRT 17:00")
        self.assertIn("02-10 · MH 달력·왕복 내역", rows[1]["출국편(현지)"])
        self.assertIn("02-14 · MH 달력·왕복 내역", rows[1]["귀국편(현지)"])
        self.assertIn("02-10 · ZG 달력·왕복 내역", rows[2]["출국편(현지)"])
        self.assertIn("02-13 · ZG 달력·왕복 내역", rows[2]["귀국편(현지)"])
        self.assertIn("편도+편도 ⚠ 항공권 2장", rows[3]["구성"])
        self.assertIn("JL1", rows[3]["출국편(현지)"])
        self.assertIn("VZ2", rows[3]["귀국편(현지)"])
        self.assertEqual(rows[3]["링크"].count("https://"), 2)
        self.assertEqual(rows[4]["입력 날짜 1위 대비"], "입력 날짜 · 기준")
        self.assertNotIn("≈¥45,000", text)
        self.assertNotIn("≈¥48,000", text)
        top = combo_table(text)
        self.assertNotIn("¥58,000", top)                     # 周辺の確定・推定は①に入れない
        self.assertNotIn("¥61,000", top)
        self.assertIn("대상: 출발 2027-02-10~2027-02-12 · 귀국 2027-02-13~2027-02-15 · 체류 2~4박 (입력 날짜 포함)", nearby(text))
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        html_nearby = html.split("<h2>④")[1].split("<h2>⑤")[0]
        for row in rows:                                       # md と html は同じ内容(リンク表記だけ違う)
            self.assertIn(f"<td>{row['총액']}</td>", html_nearby)
            self.assertIn(row["출국편(현지)"], html_nearby)
            self.assertIn(row["귀국편(현지)"], html_nearby)
        self.assertIn("MH 예약", html)

    def test_neighbor_shows_via_airport_per_direction(self):
        # ④の乗り継ぎ便も①と同じく経由空港を表示する(方向ごとに経由地が違ってもよい)
        f = self.round_fare(site="KE", segments=[seg("KE", "KE1", "NRT", "ICN", "2027-02-11T09:00", "2027-02-11T11:30"),
                                      seg("KE", "KE2", "ICN", "BKK", "2027-02-11T14:00", "2027-02-11T18:00")],
                 return_segments=[seg("KE", "KE3", "BKK", "GMP", "2027-02-14T09:00", "2027-02-14T16:30"),
                                  seg("KE", "KE4", "GMP", "HND", "2027-02-14T19:00", "2027-02-14T21:00")])
        _, text, _ = self.run_once({"fares": [f]}, **self.PARAMS)
        row = nearby_rows(text)[0]
        self.assertIn("KE1 + KE2 · 🔁 환승(ICN) · ", row["출국편(현지)"])
        self.assertIn("ICN 대기 2시간30분", row["출국편(현지)"])
        self.assertIn("KE3 + KE4 · 🔁 환승(GMP) · ", row["귀국편(현지)"])

    def test_neighbor_always_has_cheapest_confirmed(self):
        calendar = ([cal("AK", "out", d, 10000, "one-way") for d in ("2027-02-10", "2027-02-11", "2027-02-12")]
                    + [cal("VZ", "back", d, 10000, "one-way") for d in ("2027-02-13", "2027-02-14", "2027-02-15")])
        # 推定(20,000)が 7 件あり確定(68,000)より安い → 5 件目を最安の確定に置き換える
        _, text, log_dir = self.run_once({"fares": [self.round_fare()], "calendar": calendar}, **self.PARAMS)
        rows = nearby_rows(text)
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(row["상태"] == "≈ 추정" for row in rows[:4]))
        self.assertTrue(rows[4]["상태"].startswith("● 확정"))
        self.assertEqual(rows[4]["총액"], "¥68,000")
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        self.assertIn("<td>¥68,000</td>", html.split("<h2>④")[1].split("<h2>⑤")[0])
        # 確定がすでに上位にあれば置き換えない(5 件目は推定のまま、高い確定は出ない)
        cheap = fare(site="MH", depart_date="2027-02-10", return_date="2027-02-13", price=1000,
                     segments=[seg("MH", "MH1", "NRT", "BKK")], return_segments=[seg("MH", "MH2", "BKK", "NRT")])
        _, text2, _ = self.run_once({"fares": [self.round_fare(), cheap], "calendar": calendar},
                                    now=NOW + timedelta(seconds=1), **self.PARAMS)
        rows2 = nearby_rows(text2)
        self.assertEqual(len(rows2), 5)
        self.assertTrue(rows2[0]["상태"].startswith("● 확정"))
        self.assertEqual(rows2[0]["총액"], "¥9,000")
        self.assertTrue(all(row["상태"] == "≈ 추정" for row in rows2[1:]))
        self.assertNotIn("¥68,000", nearby(text2))
        # 確定がなければ推定だけのまま
        _, text3, _ = self.run_once({"fares": [], "calendar": calendar}, now=NOW + timedelta(seconds=2), **self.PARAMS)
        self.assertTrue(all(row["상태"] == "≈ 추정" for row in nearby_rows(text3)))

    def test_neighbor_confirmed_outside_window_hidden(self):
        far = fare(site="MH", depart_date="2027-02-12", return_date="2027-02-16", price=30000,
                   segments=[seg("MH", "MH1", "NRT", "BKK")], return_segments=[seg("MH", "MH2", "BKK", "NRT")])
        _, text, _ = self.run_once({"fares": [self.round_fare(), far]}, **self.PARAMS)   # 帰国 2/16 は範囲(2/13~2/15)外
        self.assertIn("검색 범위 전체 최저 총액 ¥38,000", text)
        self.assertNotIn("02-16", nearby(text))
        row = nearby_rows(text)[0]
        self.assertTrue(row["상태"].startswith("● 확정"))
        self.assertEqual(row["총액"], "¥68,000")
        # 範囲外の確定しかなければ「最安の ● を必ず入れる」も適用しない
        calendar = [cal("AK", "out", "2027-02-11", 10000, "one-way"), cal("VZ", "back", "2027-02-14", 10000, "one-way")]
        _, text2, _ = self.run_once({"fares": [far], "calendar": calendar}, now=NOW + timedelta(seconds=1), **self.PARAMS)
        self.assertTrue(nearby_rows(text2))
        self.assertTrue(all(row["상태"] == "≈ 추정" for row in nearby_rows(text2)))

    def test_neighbor_confirmed_tie_prefers_final(self):
        fares = [fare(site="MH", depart_date="2027-02-10", return_date="2027-02-13", price=50000,
                      segments=[seg("MH", "MH1", "NRT", "BKK")], return_segments=[seg("MH", "MH2", "BKK", "NRT")]),
                 fare(site="JL", depart_date="2027-02-12", return_date="2027-02-15", price=50000, confidence="final",
                      segments=[seg("JL", "JL1", "NRT", "BKK")], return_segments=[seg("JL", "JL2", "BKK", "NRT")])]
        _, text, _ = self.run_once({"fares": fares}, **self.PARAMS)
        rows = nearby_rows(text)
        self.assertIn("JL1", rows[0]["출국편(현지)"])                 # 同額なら最終確認が先
        self.assertIn("MH1", rows[1]["출국편(현지)"])

    def test_estimates_skip_failed_confirmed_and_recorded_detail(self):
        t = ("2027-02-10T18:00", "2027-02-10T23:00")
        fares = [fare(site="MH", depart_date="2027-02-10", return_date="2027-02-13",
                      segments=[seg("MH", "MH1", "NRT", "BKK", *t)], return_segments=[seg("MH", "MH2", "BKK", "NRT")]),
                 ow("out", "2027-02-12", "JL", segments=[seg("JL", "JL1", "NRT", "BKK", "2027-02-12T18:00", "2027-02-12T23:00")])]
        calendar = [cal("MH", "out", "2027-02-10", 10000, "round-split"),
                    cal("MH", "back", "2027-02-13", 10000, "round-split"),   # 同じ日程・構成の確定(時間帯外)あり → ≈ なし
                    cal("JL", "out", "2027-02-12", 9000, "one-way"),         # 同じ航空会社・日付の片道詳細(時間帯外)あり → 使わない
                    cal("AK", "out", "2027-02-11", 12000, "one-way"),
                    cal("VZ", "back", "2027-02-15", 12000, "one-way")]
        _, text, _ = self.run_once({"fares": fares, "calendar": calendar}, out_depart_window=["08:00", "12:00"],
                                   **self.PARAMS)
        near = nearby(text)
        self.assertIn("02-11 · AK 달력", near)                            # 対照: 詳細のない日は推定を出す
        self.assertNotIn("MH 달력", near)
        self.assertNotIn("JL 달력", near)
        self.assertNotIn("MH1", near)                                    # 時間帯外の確定自体も出さない
        self.assertIn("이 날짜의 편도 운임 기록이 없습니다", date_block(text, "출국 02-12"))   # ⑤も時間帯外の詳細が ≈ を隠す
        self.assertNotIn("JL", date_block(text, "출국 02-12"))

    def test_one_way_route_pruned_pair_rejected(self):
        pruned = [{"airline": "AK", "dates": "2027-02-10", "lower_bound": 70000, "currency": "JPY", "pair_total_jpy": 10000,
                   "best_total_jpy": 68000, "source_url": "https://example.com/a", "category": "out"},
                  {"airline": "VZ", "dates": "2027-02-10", "lower_bound": 70000, "currency": "JPY",
                   "best_total_jpy": 68000, "source_url": "https://example.com/v", "category": "out"}]
        summary, _, _ = self.run_once({"fares": [ow("out", "2027-02-10")], "pruned": pruned}, trip="one-way")
        self.assertEqual([p["airline"] for p in summary["pruned"]], ["VZ"])
        self.assertIn("편도 노선의 생략 기록에는 pair_total_jpy 를 넣지 않음",
                      " ".join(why for k, _, why in summary["rejected"] if k == "생략 기록"))

    def test_pruned_recompute_without_stored_pair_and_adults(self):
        for i, adults in enumerate((1, 2)):
            kw = {"adults": adults} if adults > 1 else {}
            fares = [self.round_fare(price=50000 + j * 1000, **kw) for j in range(5)]      # ① 58,000〜62,000
            fares.append(ow("back", "2027-02-14", "VZ", 20000, **kw))                       # 現在の帰国確定片道 23,000
            pruned = [{"airline": "AK", "dates": "2027-02-11", "lower_bound": 40000 // adults, "currency": "JPY",
                       "best_total_jpy": 38000, "source_url": "https://example.com/a", "category": "out"}]   # 保存 pair なし
            summary, text, _ = self.run_once({"fares": fares, "pruned": pruned}, now=NOW + timedelta(seconds=i),
                                             adults=adults, **self.PARAMS)
            self.assertEqual(summary["pruned"][0]["lower_jpy"], 40000)                       # 1人分 × 人数
            ak = section(text, "달력 최저가가 비싸").split("| AK |")[1].split("\n")[0]
            self.assertIn("재계산: 이번 실행 반대 방향 확정 편도 최저 ¥23,000 기준 하한 ¥63,000", ak)   # 40,000 − 0 + 23,000
            self.assertNotIn("⚠", ak)                                                       # 63,000 ≥ 5位 62,000

    def test_previous_best_malformed_current_folder(self):
        from fdf import report
        _, _, log_dir = self.run_once({"fares": [self.round_fare()]}, **self.PARAMS)
        route = ingest.load_route(make_cfg(), log_dir)
        self.assertIsNotNone(report.previous_best(self.tmp, self.tmp / "20991231-000000_TYO-BKK", route))
        self.assertIsNone(report.previous_best(self.tmp, self.tmp / "manual-run", route))   # 前後が分からない

    def test_neighbor_limited_to_top_n(self):
        pairs = [("2027-02-10", "2027-02-13", 50000), ("2027-02-10", "2027-02-14", 51000),
                 ("2027-02-12", "2027-02-15", 52000), ("2027-02-11", "2027-02-13", 53000),
                 ("2027-02-12", "2027-02-14", 54000), ("2027-02-11", "2027-02-15", 55000)]
        fares = [fare(depart_date=d, return_date=r, price=p) for d, r, p in pairs]
        _, text, _ = self.run_once({"fares": fares}, **self.PARAMS)
        self.assertEqual([row["총액"] for row in nearby_rows(text)],
                         ["¥58,000", "¥59,000", "¥60,000", "¥61,000", "¥62,000"])
        self.assertNotIn("¥63,000", nearby(text))

    def test_pruned_one_way_recomputed_with_current_opposite(self):
        fares = [self.round_fare(price=50000 + i * 1000) for i in range(5)]           # ① 58,000〜62,000
        fares.append(ow("back", "2027-02-14", "VZ", 20000))                           # 現在の復路確定片道 23,000
        pruned = [
            {"airline": "AK", "dates": "2027-02-11", "lower_bound": 30000, "currency": "JPY", "pair_total_jpy": 40000,
             "best_total_jpy": 62000, "source_url": "https://example.com/a", "category": "out"},   # 当時 70,000 → 今 53,000
            {"airline": "BB", "dates": "2027-02-14", "lower_bound": 30000, "currency": "JPY", "pair_total_jpy": 40000,
             "best_total_jpy": 62000, "source_url": "https://example.com/b", "category": "back"},  # 往路片道なし → 保存値 70,000
        ]
        summary, text, _ = self.run_once({"fares": fares, "pruned": pruned}, **self.PARAMS)
        self.assertEqual([p["lower_jpy"] for p in summary["pruned"]], [70000, 70000])        # 保存は当時の値
        sec = section(text, "달력 최저가가 비싸")
        ak = sec.split("| AK |")[1].split("\n")[0]
        self.assertIn("¥70,000 (반대 방향 편도 ¥40,000 포함)", ak)                          # 当時の根拠を表示
        self.assertIn("재계산: 이번 실행 반대 방향 확정 편도 최저 ¥23,000 기준 하한 ¥53,000", ak)
        self.assertIn("⚠ 최종 5위 ¥62,000보다 낮음 — 다시 검색했어야 함", ak)
        bb = sec.split("| BB |")[1].split("\n")[0]
        self.assertNotIn("⚠", bb)
        self.assertNotIn("재계산", bb)
        self.assertIn("하한(달력 최저가, 편도는 반대 방향 확정 금액 포함)", sec)

    def test_pair_total_only_for_one_way_categories(self):
        base = {"dates": "2027-02-11", "lower_bound": 70000, "currency": "JPY", "pair_total_jpy": 10000,
                "best_total_jpy": 68000, "source_url": "https://example.com/p"}
        pruned = [{**base, "airline": "R", "category": "round"}, {**base, "airline": "N"},
                  {**base, "airline": "O", "category": "out"}]
        summary, _, _ = self.run_once({"fares": [self.round_fare()], "pruned": pruned}, **self.PARAMS)
        self.assertEqual([p["airline"] for p in summary["pruned"]], ["O"])
        reasons = [(ref, why) for k, ref, why in summary["rejected"] if k == "생략 기록"]
        self.assertEqual([r for r, _ in reasons], ["R", "N"])
        self.assertTrue(all("pair_total_jpy 는 category out/back 에만" in w for _, w in reasons))

    def test_previous_best_ignores_later_runs(self):
        self.run_once({"fares": [self.round_fare(price=40000)]}, now=NOW + timedelta(seconds=10), **self.PARAMS)
        # 後から作られた(ingest された)がフォルダ時刻は前の実行: 後の実行(48,000)を「以前」にしない
        _, text, _ = self.run_once({"fares": [self.round_fare(price=50000)]}, now=NOW, **self.PARAMS)
        self.assertIn("같은 조건의 이전 검색 없음", text)
        _, text, _ = self.run_once({"fares": [self.round_fare(price=60000)]}, now=NOW + timedelta(seconds=20),
                                   **self.PARAMS)
        self.assertIn("같은 조건 이전 최저 ¥48,000", text)
        from fdf import report
        self.assertEqual(report._run_stamp("20261130-145418_TYO-KUL"), "20261130-145418")
        self.assertIsNone(report._run_stamp("old"))

    def test_new_html_sections_escaped(self):
        fares = [self.round_fare(),
                 fare(site="<i>Y</i>", depart_date="2027-02-10", return_date="2027-02-13", price=50000),
                 ow("out", "2027-02-11", "JL", site="<i>X</i>")]
        calendar = [cal("<u>Z</u>", "back", "2027-02-13", 15000, "one-way")]
        _, _, log_dir = self.run_once({"fares": fares, "calendar": calendar}, **self.PARAMS)
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        for raw in ("<i>X</i>", "<i>Y</i>", "<u>Z</u>"):
            self.assertNotIn(raw, html)
        self.assertIn("&lt;i&gt;X&lt;/i&gt;", html)          # ②・⑤の表(リンク表示名)
        self.assertIn("&lt;i&gt;Y&lt;/i&gt; 예약", html)      # ④の確定(●)リンク
        self.assertIn("&lt;u&gt;Z&lt;/u&gt;", html)          # ⑤の表・④の推定
        # ⑤は日付ごとの <details>: 入力日程(出国 2/11・帰国 2/14)だけ最初から開く
        self.assertEqual(html.count("<details open>"), 2)
        self.assertEqual(html.count("<details>"), 4)
        self.assertIn("<details open><summary>출국 02-11 (입력 날짜) · 최저 ¥23,000</summary>", html)
        self.assertIn("<details open><summary>귀국 02-14 (입력 날짜) · 기록 없음</summary>", html)
        self.assertIn("<details><summary>귀국 02-13 · 최저 ≈¥15,000</summary>", html)
        self.assertNotIn("<script", html)

    def test_one_way_trip_report(self):
        fares = [ow("out", "2027-02-10", "ZG", 50000, 8000), ow("out", "2027-02-12", "JL", 40000, 0)]
        _, text, log_dir = self.run_once({"fares": fares}, trip="one-way")
        self.assertIn("## ① 추천 TOP 5 (편도)", text)
        top = combo_table(text)
        self.assertIn("| 1 | ¥40,000 | 편도 | JL JL1 |", top)
        self.assertIn("| 2 | ¥58,000 | 편도 | ZG ZG1 |", top)
        self.assertNotIn("항공권 2장", top)
        self.assertIn("| 1 | 02-12 | JL JL1 |", out_top(text))
        self.assertNotIn("## ③", text)
        self.assertIn("## ④ 주변 날짜 포함 최저 TOP 5 (편도)", text)
        self.assertNotIn("### 귀국", by_date(text))                    # 片道旅程の⑤は出国日だけ
        self.assertIn("### 출국 02-12 (입력 날짜) · 최저 ¥40,000", by_date(text))
        p = ingest.preview(self.conn, make_cfg(), log_dir, NOW, fake_fx)
        self.assertEqual(p["back_top"], [])
        self.assertEqual(len(p["out_top"]), 2)


SALE_AIRLINES = [{"code": "ZG", "name": "ZIPAIR"}, {"code": "JL", "name": "JAL"}, {"code": "7C", "name": "Jeju Air"},
                 {"code": "MM", "name": "Peach"}, {"code": "KE", "name": "Korean Air"}]

SALE_GOLDEN_MD = """# 항공사 특가 현황 (2026-11-29)

> 대상: 등록 항공사 5곳. 이번 실행(20261129-120000)에서 확인·재확인한 특가와 누적 이력입니다. 특가 조건·좌석은 수시로 바뀌므로 예약 전에 반드시 출처(항공사 공식)에서 다시 확인하세요.

## 진행 중 특가

| 항공사 | 특가 | 판매 종료 | 탑승 기간 | 노선(이번 노선 포함 여부) | 최저가 | 출처 |
|---|---|---|---|---|---|---|
| ZIPAIR(ZG) | 세일 | 2026-12-02 (D-3) ⚠️ 곧 종료 | 2027-01-10 ~ 2027-02-28 | TYO-BKK (포함) | ¥30,000 | [공식](https://e.com/s) |
| Jeju Air(7C) | 원화 세일 | 2026-12-31 (D-32) | ? ~ ? | 전체 (미포함) | ¥12,000 | [공식](https://e.com/s) |
| JAL(JL) | 상시 세일 | 미상 | ? ~ ? | 전체 (미확인) | - | [기타](http://e.com/jl) |

## 예정 특가 (발표됨)

| 항공사 | 특가 | 판매 시작 | 판매 종료 | 탑승 기간 | 노선 | 출처 |
|---|---|---|---|---|---|---|
| JAL(JL) | 새해 세일 | 2026-12-09 (D-10) 🔔 곧 시작 | 2026-12-20 | ? ~ ? | 전체 | [공식](https://e.com/s) |
| Korean Air(KE) | 봄 특가 | 2027-03-01 (D-92) | 미상 | 2027-04-01 ~ ? | 전체 | [공식](https://e.com/s) |

## 30일 이내 특가 가능성 (과거 이력 기반 예상 · 발표 아님)

| 항공사 | 예상 | 근거(과거 특가) |
|---|---|---|
| TG(TG) | 예년 기준 지금이 특가 시기 | [미등록 항공사 세일 2025-11-20~2025-12-05](https://e.com/s) |
| Peach(MM) | 2026-12-10 전후 | [연말 특가 2025-12-10~2025-12-20](https://e.com/mm) |

## 항공사별 과거 특가 시기

- Peach(MM): 2025-12
- TG(TG): 2025-11
- ZIPAIR(ZG): 2025-06

## 이번 실행에서 확인 못 한 것

- 조사 실패: Peach — 배너만 확인
- 저장 거절(sale): bad — 특가 필수 항목 누락: source_url, verified_at
"""


class SaleReportFormatsTest(LogTestCase):
    """特価リポート: 同じデータから report.md と report.html を作る。md は分割前の実装と同じ出力に固定する。"""

    def cfg(self):
        base = make_cfg()
        # 件数・閾値が実設定の変更で動かないよう固定する
        return Config(defaults=base.defaults, airlines=SALE_AIRLINES,
                      settings={**base.settings, "sales": {"soon_end_days": 7, "soon_start_days": 30}})

    @staticmethod
    def sale(**kw):
        s = {"sale_id": "x", "airline": "ZG", "name": "세일", "market": "JP", "source_url": "https://e.com/s",
             "verified_at": "2026-11-29T10:00:00+09:00", "official": True}
        s.update(kw)
        return s

    def run_sales(self, payload, now=NOW):
        from fdf import salewatch
        plan = salewatch.prepare(self.conn, self.cfg(), now, self.tmp / "sale")
        log_dir = pathlib.Path(plan["log_dir"])
        (log_dir / "results.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        summary = salewatch.ingest(self.conn, self.cfg(), log_dir, now, fake_fx)
        return (summary, (log_dir / "report.md").read_text(encoding="utf-8"),
                (log_dir / "report.html").read_text(encoding="utf-8"), log_dir)

    def golden_payload(self):
        s = self.sale
        return {"sales": [
            s(sale_id="zg-now", sale_start="2026-11-20", sale_end="2026-12-02", travel_start="2027-01-10",
              travel_end="2027-02-28", from_price=30000, currency="JPY", covers_route=True, route_key="TYO-BKK"),
            s(sale_id="jl-open", airline="JL", name="상시 세일", sale_start="2026-11-01", official=False,
              source_url="http://e.com/jl"),
            s(sale_id="7c-kr", airline="7C", name="원화 세일", market="KR", sale_start="2026-11-25",
              sale_end="2026-12-31", from_price=100000, currency="KRW", covers_route=False),
            s(sale_id="jl-next", airline="JL", name="새해 세일", sale_start="2026-12-09", sale_end="2026-12-20"),
            s(sale_id="ke-far", airline="KE", name="봄 특가", sale_start="2027-03-01", travel_start="2027-04-01"),
            s(sale_id="mm-past", airline="MM", name="연말 특가", sale_start="2025-12-10", sale_end="2025-12-20",
              source_url="https://e.com/mm"),
            s(sale_id="zg-past", name="여름 세일", sale_start="2025-06-01", sale_end="2025-06-05"),
            s(sale_id="tg-past", airline="TG", name="미등록 항공사 세일", sale_start="2025-11-20", sale_end="2025-12-05"),
            {"sale_id": "bad", "airline": "ZG", "name": "출처 없음", "market": "JP"},
        ], "failures": [{"target": "Peach", "reason": "배너만 확인"}]}

    def test_md_output_fixed(self):
        _, md, _, _ = self.run_sales(self.golden_payload())
        self.assertEqual(md, SALE_GOLDEN_MD)

    def test_html_written_with_same_sales_and_markers(self):
        _, md, html, _ = self.run_sales(self.golden_payload())
        self.assertTrue(html.startswith("<!doctype html>"))
        self.assertNotIn("<link", html)
        self.assertNotIn("<script", html)
        for name in ("세일", "원화 세일", "상시 세일", "새해 세일", "봄 특가", "연말 특가", "미등록 항공사 세일",
                     "ZIPAIR(ZG)", "Peach(MM)", "TG(TG)", "배너만 확인", "저장 거절(sale): bad"):
            self.assertIn(name, md)
            self.assertIn(name, html)
        for title in ("진행 중 특가", "예정 특가 (발표됨)", "30일 이내 특가 가능성 (과거 이력 기반 예상 · 발표 아님)",
                      "항공사별 과거 특가 시기", "이번 실행에서 확인 못 한 것"):
            self.assertIn(f"<h2>{title}</h2>", html)
        self.assertEqual(html.count('<span class="chip snippet">⚠️ 곧 종료</span>'), 1)    # ZG D-3 だけ
        self.assertEqual(html.count('<span class="chip page">🔔 곧 시작</span>'), 1)       # JL D-10 だけ
        self.assertEqual(html.count('<span class="chip muted">예상(발표 아님)</span>'), 2)
        self.assertIn('<a href="https://e.com/mm" target="_blank" rel="noopener">연말 특가 2025-12-10~2025-12-20</a>', html)
        self.assertIn('<a href="http://e.com/jl" target="_blank" rel="noopener">기타</a>', html)

    def test_html_escapes_text(self):
        evil = '<script>alert("x")</script>'
        _, md, html, _ = self.run_sales({
            "sales": [self.sale(sale_id="evil", name=evil, sale_start="2026-11-20", sale_end="2026-12-20")],
            "failures": [{"target": "<img src=x onerror=alert(1)>", "reason": "a & b"}]})
        self.assertIn(evil, md)                                    # md は従来どおり生のまま
        self.assertNotIn("<script", html)
        self.assertNotIn("<img", html)
        self.assertIn("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;", html)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt; — a &amp; b", html)

    def test_non_http_link_shown_as_text(self):
        from fdf import salewatch
        # 取り込み時の検証は http(s) 以外を拒否するが、DB に残った旧データでもリンクにしない
        self.conn.execute(
            "INSERT INTO sales (sale_id, route_id, airline, name, market, sale_start, sale_end, source_url, official, "
            "status, first_seen, verified_at) VALUES ('j', '*', 'ZG', '옛 데이터', 'JP', '2026-11-20', '2026-12-20', "
            "'javascript:alert(1)', 1, 'active', '2026-11-01T00:00:00+09:00', '2026-11-29T00:00:00+09:00')")
        self.conn.execute(
            "INSERT INTO sales (sale_id, route_id, airline, name, market, sale_start, sale_end, source_url, official, "
            "status, first_seen, verified_at) VALUES ('m', '*', 'MM', '과거', 'JP', '2025-12-10', '2025-12-20', "
            "'ftp://e.com/x', 1, 'ended', '2025-12-01T00:00:00+09:00', '2025-12-10T00:00:00+09:00')")
        md, html = salewatch.build_reports(self.conn, self.cfg(), self.tmp / "20261129-120000", [], [], NOW)
        self.assertIn("[공식](javascript:alert(1))", md)          # md は従来どおり
        self.assertNotIn('href="javascript', html)
        self.assertNotIn('href="ftp', html)
        self.assertIn('공식 <span class="muted small">(javascript:alert(1))</span>', html)
        self.assertIn('과거 2025-12-10~2025-12-20 <span class="muted small">(ftp://e.com/x)</span>', html)

    def test_broken_bracket_url_does_not_break_report(self):
        # 保存検証(前方一致)は通るが urlsplit が ValueError を出す URL でもレポート全体が失敗しない
        _, md, html, log_dir = self.run_sales({"sales": [
            self.sale(sale_id="br", name="괄호 URL", sale_start="2026-11-20", sale_end="2026-12-20",
                      source_url="https://a]b/x")]})
        self.assertIn("괄호 URL", md)
        self.assertIn('<a href="https://a]b/x"', html)
        self.assertTrue((log_dir / "summary.json").exists())

    def test_href_attribute_quote_escaped(self):
        _, _, html, _ = self.run_sales({"sales": [
            self.sale(sale_id="q", name="따옴표", sale_start="2026-11-20", sale_end="2026-12-20",
                      source_url='https://e.com/" onmouseover="alert(1)')]})
        self.assertIn('href="https://e.com/&quot; onmouseover=&quot;alert(1)"', html)
        self.assertNotIn('" onmouseover="', html)

    def test_empty_db_sections(self):
        from fdf import salewatch
        md, html = salewatch.build_reports(self.conn, self.cfg(), self.tmp / "20261129-120000", [], [], NOW)
        for msg in (salewatch.NO_ACTIVE, salewatch.NO_UPCOMING, salewatch.NO_PRED, salewatch.NO_HISTORY):
            self.assertIn(msg, md)
            self.assertIn(msg, html)
        self.assertIn("없음.", md)
        self.assertIn('<div class="empty">', html)

    def test_cli_sale_ingest_and_sale_report_write_html(self):
        import contextlib
        import io
        from unittest import mock
        from fdf import __main__ as cli, fx, salewatch
        db_path = self.tmp / "t.sqlite"
        root = self.tmp / "sale_log"
        now = datetime.now(JST)
        payload = {"sales": [self.sale(sale_id="zg", name="CLI 세일", sale_start=(now.date() - timedelta(days=1)).isoformat(),
                                       sale_end=(now.date() + timedelta(days=20)).isoformat(),
                                       verified_at=now.isoformat(timespec="seconds"))]}
        out = io.StringIO()
        with mock.patch.object(salewatch, "SALE_LOG_ROOT", root), mock.patch.object(fx, "fetch_frankfurter", fake_fx), \
                contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["--db", str(db_path), "sale-prepare"]), 0)
            log_dir = next(root.iterdir())
            (log_dir / "results.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(cli.main(["--db", str(db_path), "sale-ingest", str(log_dir)]), 0)
        self.assertIn(f"[리포트] {log_dir / 'report.html'}", out.getvalue())
        self.assertIn("CLI 세일", (log_dir / "report.html").read_text(encoding="utf-8"))
        (log_dir / "report.html").unlink()
        md_before = (log_dir / "report.md").read_text(encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["--db", str(db_path), "sale-report", str(log_dir)]), 0)
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        self.assertIn("CLI 세일", html)
        self.assertEqual((log_dir / "report.md").read_text(encoding="utf-8"), md_before)


if __name__ == "__main__":
    unittest.main()
