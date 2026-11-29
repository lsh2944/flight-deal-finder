"""検証・取り込み・期限切れ整理・レポートのテスト(ネットワーク不要)。"""
import unittest
from datetime import datetime, timedelta

from fdf import config, db, expire, ingest, prepare, report
from fdf.config import Config, Route
from fdf.validate import JST, ValidationError, validate_fare, validate_sale

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=JST)


def make_cfg(**route_kw) -> Config:
    base = config.load()  # settings / airlines は実ファイルを使う
    kw = dict(id="tb", name="도쿄-방콕", origin=["NRT", "HND"], destination=["BKK", "DMK"], trip="round",
              depart_start="2027-02-01", depart_end="2027-02-28", stay_min_nights=3, stay_max_nights=7,
              flex_days=3, max_stops=1, allowed_via=["ICN", "GMP", "PUS"], allow_self_transfer=True,
              baggage_kg=20, markets=["JP", "KR"])
    kw.update(route_kw)
    r = Route(**kw)
    return Config(routes={r.id: r}, airlines=base.airlines, settings=base.settings)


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


def fare(**kw):
    f = {"market": "JP", "site": "ZIPAIR", "site_type": "airline", "source_url": "https://example.com/a",
         "observed_at": "2026-11-29T11:00:00+09:00", "confidence": "page", "trip": "round",
         "depart_date": "2027-02-10", "return_date": "2027-02-15",
         "segments": [seg("ZG", "ZG51", "NRT", "BKK")], "return_segments": [seg("ZG", "ZG52", "BKK", "NRT")],
         "price": 50000, "currency": "JPY", "price_includes": {"checked_bag": False, "taxes": True},
         "baggage_fee": 8000}
    f.update(kw)
    return f


class ValidateFareTest(unittest.TestCase):
    def setUp(self):
        self.route = make_cfg().route("tb")

    def v(self, **kw):
        return validate_fare(fare(**kw), self.route, NOW, 14)

    def test_direct_ok(self):
        f = self.v()
        self.assertEqual(f["stops"], 0)
        self.assertEqual(f["itinerary_key"], "round|out|2027-02-10|2027-02-15|ZG51/ZG52")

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
        route = make_cfg(max_stops=0).route("tb")
        with self.assertRaisesRegex(ValidationError, "경유 1회 > 허용 0회"):
            validate_fare(fare(segments=[seg("KE", "KE1", "NRT", "ICN"), seg("KE", "KE2", "ICN", "BKK")]), route, NOW, 14)

    def test_long_layover_rejected(self):
        with self.assertRaisesRegex(ValidationError, "환승 대기"):
            self.v(segments=[seg("KE", "KE1", "NRT", "ICN", arr="2027-02-10T10:00"),
                             seg("KE", "KE2", "ICN", "BKK", dep="2027-02-11T20:00")])

    def test_self_transfer_needs_permission(self):
        route = make_cfg(allow_self_transfer=False).route("tb")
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


class IngestTest(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()
        self.conn = db.connect(":memory:")

    def run_ingest(self, payload, fetcher=fake_fx, now=NOW):
        payload.setdefault("route", "tb")
        return ingest.ingest(self.conn, self.cfg, payload, "t.json", now, fetcher)

    def test_krw_converted_and_total(self):
        s = self.run_ingest({"run_id": "r1", "fares": [
            fare(market="KR", site="ZIPAIR KR", currency="KRW", price=400000, baggage_fee=60000)]})
        self.assertEqual(s["fares"], 1)
        r = self.conn.execute("SELECT price_jpy, total_jpy FROM fares").fetchone()
        self.assertEqual(r["price_jpy"], 48000)
        self.assertEqual(r["total_jpy"], 48000 + 7200)

    def test_unknown_baggage_no_total(self):
        self.run_ingest({"run_id": "r1", "fares": [fare(baggage_fee=None)]})
        r = self.conn.execute("SELECT total_jpy, warnings FROM fares").fetchone()
        self.assertIsNone(r["total_jpy"])
        self.assertIn("수하물 요금 미확인", r["warnings"])

    def test_rejections_recorded_and_run_duplicate_blocked(self):
        s = self.run_ingest({"run_id": "r1", "fares": [fare(price=0)], "failures": [{"target": "VZ", "reason": "차단"}]})
        self.assertEqual(len(s["rejected"]), 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM failures").fetchone()[0], 1)
        with self.assertRaises(ingest.IngestError):
            self.run_ingest({"run_id": "r1"})

    def test_same_day_duplicate_skipped(self):
        self.run_ingest({"run_id": "r1", "fares": [fare()]})
        s = self.run_ingest({"run_id": "r2", "fares": [fare(observed_at="2026-11-29T11:30:00+09:00")]})
        self.assertEqual(s["duplicates"], 1)

    def test_fx_failure_falls_back_then_flags(self):
        self.run_ingest({"run_id": "r1"})  # レートを保存
        self.run_ingest({"run_id": "r2", "fares": [fare(currency="KRW", price=400000, baggage_fee=0)]}, failing_fx)
        r = self.conn.execute("SELECT price_jpy FROM fares").fetchone()
        self.assertEqual(r["price_jpy"], 48000)
        conn2 = db.connect(":memory:")
        s = ingest.ingest(conn2, self.cfg, {"route": "tb", "run_id": "x",
                                            "fares": [fare(currency="KRW", price=400000)]}, "t", NOW, failing_fx)
        r2 = conn2.execute("SELECT price_jpy, total_jpy, warnings FROM fares").fetchone()
        self.assertIsNone(r2["price_jpy"])
        self.assertIn("환율 없음", r2["warnings"])
        self.assertTrue(any("환율 API 실패" in n for n in s["fx_notes"]))

    def test_recheck_not_found_deletes_sale(self):
        sale = {"sale_id": "zg-1", "airline": "ZG", "name": "s", "market": "JP", "sale_start": "2026-11-25",
                "source_url": "https://example.com/s", "verified_at": "2026-11-29T10:00:00+09:00"}
        self.run_ingest({"run_id": "r1", "sales": [sale], "fares": [fare(sale_id="zg-1")]})
        self.run_ingest({"run_id": "r2", "sale_rechecks": [
            {"sale_id": "zg-1", "result": "not_found", "checked_at": "2026-11-29T11:00:00+09:00"}]})
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 0)
        self.assertIsNone(self.conn.execute("SELECT sale_id FROM fares").fetchone()["sale_id"])


class ExpireTest(unittest.TestCase):
    def test_rules(self):
        cfg = make_cfg()
        conn = db.connect(":memory:")
        sales = [
            {"sale_id": "ending", "airline": "ZG", "name": "a", "market": "JP", "sale_start": "2026-11-20",
             "sale_end": "2026-12-01", "source_url": "https://e.com/1", "verified_at": "2026-11-29T10:00:00+09:00"},
            {"sale_id": "unknown-end", "airline": "XJ", "name": "b", "market": "JP", "sale_start": "2026-11-01",
             "source_url": "https://e.com/2", "verified_at": "2026-11-29T10:00:00+09:00"},
        ]
        ingest.ingest(conn, cfg, {"route": "tb", "run_id": "r1", "sales": sales,
                                  "sources": [{"url": "https://e.com/p", "airline": "ZG", "ok": True}]}, "t", NOW, fake_fx)
        later = NOW + timedelta(days=20)
        for _ in range(2):
            conn.execute("UPDATE sources SET fail_count = fail_count + 1")
        c = expire.run(conn, cfg.settings["retention"], later.date(), later)
        self.assertEqual(c["sales_ended"], 1)
        self.assertEqual(c["sales_deleted_unverified"], 1)
        self.assertEqual(c["sources_deleted"], 1)
        rows = {r["sale_id"]: r["status"] for r in conn.execute("SELECT sale_id, status FROM sales")}
        self.assertEqual(rows, {"ending": "ended"})


class PrepareReportTest(unittest.TestCase):
    def test_prepare_requires_dates(self):
        cfg = make_cfg(depart_start="", depart_end="")
        with self.assertRaises(prepare.PrepareError):
            prepare.build_plan(db.connect(":memory:"), cfg, "tb", NOW)

    def test_prepare_excludes_via_airlines_when_direct_only(self):
        base = make_cfg(max_stops=0)
        r = base.routes["tb"]
        airlines = [{"code": "ZG", "name": "ZIPAIR", "routes": ["tb"], "role": "direct", "browser_access": "allowed",
                     "terms_checked": "2026-11-29"},
                    {"code": "XJ", "name": "XJ", "routes": ["tb"], "role": "direct", "browser_access": "prohibited"},
                    {"code": "7C", "name": "Jeju", "routes": ["tb"], "role": "via_kr", "browser_access": "allowed"}]
        cfg = Config(routes={"tb": r}, airlines=airlines, settings=base.settings)
        plan = prepare.build_plan(db.connect(":memory:"), cfg, "tb", NOW)
        self.assertEqual([a["code"] for a in plan["airlines"]], ["ZG", "XJ"])
        # 禁止の航空会社と、直行のみ設定時の経由用航空会社はブラウザ対象外
        self.assertEqual([(b["code"], b["terms_recheck"]) for b in plan["browser_targets"]], [("ZG", False)])
        self.assertTrue(plan["sample_depart_dates"])

    def test_real_airlines_config_browser_targets(self):
        plan = prepare.build_plan(db.connect(":memory:"), make_cfg(id="tokyo-bangkok"), "tokyo-bangkok", NOW)
        self.assertEqual(sorted(b["code"] for b in plan["browser_targets"]), ["7C", "JL", "KE", "MM", "VZ", "ZE", "ZG"])

    def test_report_market_diff_and_via(self):
        cfg = make_cfg()
        conn = db.connect(":memory:")
        fares = [
            fare(),  # JP 50000 + 8000
            fare(market="KR", site="ZIPAIR KR", currency="KRW", price=375000, baggage_fee=66667),  # 45000 + 8000
            fare(site="Jeju Air", segments=[seg("7C", "7C1", "NRT", "ICN"), seg("7C", "7C2", "ICN", "BKK")],
                 return_segments=[seg("7C", "7C3", "BKK", "ICN"), seg("7C", "7C4", "ICN", "NRT")],
                 price=30000, baggage_fee=None, price_includes={"checked_bag": True}),
        ]
        ingest.ingest(conn, cfg, {"route": "tb", "run_id": "r1", "fares": fares}, "t", NOW, fake_fx)
        text = report.build(conn, cfg, "tb", NOW)
        self.assertIn("한국 사이트 ¥45,000", text)
        self.assertIn("경유 최저: ¥30,000", text)
        self.assertIn("직항 최저: ¥53,000", text)

    def test_report_one_way_not_ranked_with_round(self):
        cfg = make_cfg()
        conn = db.connect(":memory:")
        fares = [
            fare(),  # 往復 58000
            fare(trip="one-way", return_date=None, return_segments=None, price=20000, baggage_fee=3000),
            fare(trip="one-way", depart_date="2027-02-14", return_date=None,
                 segments=[seg("ZG", "ZG52", "BKK", "NRT")], return_segments=None, price=25000, baggage_fee=3000),
        ]
        ingest.ingest(conn, cfg, {"route": "tb", "run_id": "r1", "fares": fares}, "t", NOW, fake_fx)
        text = report.build(conn, cfg, "tb", NOW)
        self.assertIn("이번 최저 총액 ¥58,000", text)  # 片道単体(¥23,000)が往復の最安にならない
        self.assertIn("= **¥51,000**", text)


if __name__ == "__main__":
    unittest.main()
