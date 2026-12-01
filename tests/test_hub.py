"""韓国空港での直接乗り継ぎ(区間航空券 hub_legs の組み合わせ)のテスト(ネットワーク不要)。"""
import contextlib
import io
import json
import pathlib
import unittest
from datetime import timedelta

from fdf import db, hub, ingest, prepare, sales
from fdf.validate import ValidationError, validate_hub_leg
from test_core import (BASE_PARAMS, NOW, InputDatesViewTest, LogTestCase, combo, combo_table, fake_fx, fare,
                       make_cfg, nearby_rows, out_top, ow, route_of, section, seg)

PARAMS = InputDatesViewTest.PARAMS   # 出発 2/11・帰国 2/14・±1日・滞在 2~4泊
ROUTE_PARAMS = {k: v for k, v in PARAMS.items() if k != "return_date_base"}   # make_route 用(入力帰国日は params.json だけ)


def hl(frm, to, day, dep=None, arr=None, carrier="7C", no=None, price=10000, bag=2000, **kw):
    """区間航空券(片道 1 枚)。dep/arr は "HH:MM"(day の現地時刻)または完全な ISO 文字列。"""
    def iso(v):
        return v if v is None or "T" in v else f"{day}T{v}"
    segs = kw.pop("segments", None) or [seg(carrier, no or f"{carrier}{frm}{to}", frm, to, iso(dep), iso(arr))]
    return fare(trip=kw.pop("trip", "one-way"), depart_date=day, return_date=kw.pop("return_date", None),
                segments=segs, return_segments=kw.pop("return_segments", None), price=price, baggage_fee=bag, site=kw.pop("site", carrier),
                source_url=kw.pop("source_url", f"https://example.com/{carrier}"), **kw)


def normalized(legs, **params):
    """hub_legs を ingest と同じ規則で正規化した行と route を返す(為替は偽物)。"""
    route = route_of(**{**ROUTE_PARAMS, **params})
    conn = db.connect(":memory:")
    to_jpy, _ = sales.make_converter(conn, make_cfg(), NOW.date(), fake_fx)
    rejected = []
    rows, _ = ingest.normalize_hub_legs({"hub_legs": legs}, route, NOW, 14, to_jpy,
                                     lambda k, r, why: rejected.append((k, r, why)))
    return rows, route, rejected


class ValidateHubLegTest(unittest.TestCase):
    def v(self, raw, **params):
        return validate_hub_leg(raw, route_of(**{**ROUTE_PARAMS, **params}), NOW, 14)

    def test_leg_kinds_by_airport(self):
        self.assertEqual(self.v(hl("NRT", "ICN", "2027-02-11"))["leg"], "out1")
        self.assertEqual(self.v(hl("ICN", "BKK", "2027-02-11"))["leg"], "out2")
        self.assertEqual(self.v(hl("DMK", "GMP", "2027-02-14"))["leg"], "back1")
        self.assertEqual(self.v(hl("PUS", "HND", "2027-02-14"))["leg"], "back2")
        r = self.v(hl("ICN", "BKK", "2027-02-11"))
        self.assertEqual((r["direction"], r["trip"], r["itinerary_key"], r["self_transfer"]), ("out", "one-way", None, 0))
        r = self.v(hl("BKK", "ICN", "2027-02-14"))
        self.assertEqual(r["direction"], "back")
        for frm, to in (("NRT", "BKK"), ("NRT", "KIX"), ("ICN", "GMP")):
            with self.assertRaisesRegex(ValidationError, "구간 종류를 정할 수 없음"):
                self.v(hl(frm, to, "2027-02-11"))

    def test_dates_second_leg_plus_two_days(self):
        # 往路の範囲 2/10~2/12(±1日)。2 番目の区間だけ +2 日 2/14 まで(夜行で翌日着 → その翌日発)
        self.v(hl("NRT", "ICN", "2027-02-12"))
        with self.assertRaisesRegex(ValidationError, "설정 범위"):
            self.v(hl("NRT", "ICN", "2027-02-13"))
        self.v(hl("ICN", "BKK", "2027-02-14"))
        with self.assertRaisesRegex(ValidationError, "설정 범위"):
            self.v(hl("ICN", "BKK", "2027-02-15"))
        # 復路の範囲 2/12~2/16(出発 2/10~2/12 + 滞在 2~4泊)、2 番目は 2/18 まで
        self.v(hl("BKK", "ICN", "2027-02-16"))
        with self.assertRaisesRegex(ValidationError, "설정 범위"):
            self.v(hl("BKK", "ICN", "2027-02-17"))
        self.v(hl("ICN", "NRT", "2027-02-18"))
        with self.assertRaisesRegex(ValidationError, "설정 범위"):
            self.v(hl("ICN", "NRT", "2027-02-19"))

    def test_max_stops_counts_korea_transfer(self):
        with_stop = [seg("KE", "KE1", "NRT", "PUS"), seg("KE", "KE2", "PUS", "ICN")]
        with self.assertRaisesRegex(ValidationError, r"경유 1회 \+ 한국 직접 환승 1회 > 허용 1회"):
            self.v(hl("NRT", "ICN", "2027-02-11", segments=with_stop))
        self.assertEqual(self.v(hl("NRT", "ICN", "2027-02-11", segments=with_stop), max_stops=2)["stops"], 1)
        with self.assertRaisesRegex(ValidationError, r"경유 0회 \+ 한국 직접 환승 1회 > 허용 0회"):
            self.v(hl("NRT", "ICN", "2027-02-11"), max_stops=0)

    def test_needs_self_transfer_and_allowed_via(self):
        with self.assertRaisesRegex(ValidationError, "allow_self_transfer = false"):
            self.v(hl("NRT", "ICN", "2027-02-11"), allow_self_transfer=False)
        with self.assertRaisesRegex(ValidationError, "allowed_via"):
            self.v(hl("NRT", "ICN", "2027-02-11"), allowed_via=[])

    def test_one_way_only_and_bad_time_and_one_way_route(self):
        with self.assertRaisesRegex(ValidationError, "편도"):
            self.v(hl("NRT", "ICN", "2027-02-11", trip="round", return_date="2027-02-14"))
        with self.assertRaisesRegex(ValidationError, "구간1 arrive 형식 오류"):
            self.v(hl("NRT", "ICN", "2027-02-11", dep="08:00", arr="2027-02-11T25:00"))
        self.v(hl("NRT", "ICN", "2027-02-11"), trip="one-way")
        with self.assertRaisesRegex(ValidationError, "편도 노선에는 오는 편 구간"):
            self.v(hl("BKK", "ICN", "2027-02-14"), trip="one-way")

    def test_bad_items_rejected_run_continues(self):
        rows, _, rejected = normalized([hl("NRT", "ICN", "2027-02-11"), "abc", hl("NRT", "BKK", "2027-02-11"),
                                        hl("ICN", "BKK", "2027-02-11", price="x")])
        self.assertEqual([r["leg"] for r in rows], ["out1"])
        self.assertEqual([k for k, _, _ in rejected], ["구간 항공권"] * 3)


class CombineBoundaryTest(unittest.TestCase):
    """乗り継ぎ時間の境界: 同じ空港 180 分・空港移動 300 分・最大 24 時間・逆転・時刻なし。"""

    def combos(self, first, second, **params):
        rows, route, rejected = normalized([first, second], **params)
        self.assertEqual(rejected, [])
        return hub.combine(rows, route)

    def test_same_airport_180(self):
        a = hl("NRT", "ICN", "2027-02-11", "08:00", "10:00", carrier="MM")
        self.assertEqual(self.combos(a, hl("ICN", "BKK", "2027-02-11", "12:59", "17:00"))[0], [])
        c, info = self.combos(a, hl("ICN", "BKK", "2027-02-11", "13:00", "17:00"))
        self.assertEqual(len(c), 1)
        self.assertEqual(c[0]["hub_transfer"], {"from": "ICN", "to": "ICN", "minutes": 180})
        self.assertNotIn("공항 이동", c[0]["warnings"])
        self.assertEqual((info["combined"], info["out_of_rule"]), (1, 0))

    def test_airport_change_300(self):
        a = hl("HND", "GMP", "2027-02-11", "08:00", "10:00", carrier="MM")
        c, info = self.combos(a, hl("ICN", "BKK", "2027-02-11", "14:59", "19:00"))
        self.assertEqual((c, info["out_of_rule"]), ([], 1))
        c, _ = self.combos(a, hl("ICN", "BKK", "2027-02-11", "15:00", "19:00"))
        self.assertEqual(len(c), 1)
        self.assertIn("공항 이동 필요(GMP→ICN)", json.loads(c[0]["warnings"]))
        # 設定で変えられる
        self.assertEqual(len(self.combos(a, hl("ICN", "BKK", "2027-02-11", "14:00", "19:00"),
                                         min_connection_airport_change_min=240)[0]), 1)

    def test_max_layover_24h_overnight_and_reverse(self):
        a = hl("NRT", "ICN", "2027-02-11", "08:00", "10:00", carrier="MM")
        c, _ = self.combos(a, hl("ICN", "BKK", "2027-02-12", "10:00", "14:00"))      # 翌日・ちょうど 24 時間
        self.assertEqual(len(c), 1)
        self.assertEqual(c[0]["depart_date"], "2027-02-11")                          # 1 枚目の日付
        self.assertEqual(self.combos(a, hl("ICN", "BKK", "2027-02-12", "10:01", "14:00"))[0], [])
        c, info = self.combos(a, hl("ICN", "BKK", "2027-02-11", "09:00", "13:00"))  # 到着前に出発(逆転)
        self.assertEqual((c, info["out_of_rule"]), ([], 1))
        # 時間帯付きの時刻も現地時刻のまま比べる
        c, _ = self.combos(hl("NRT", "ICN", "2027-02-11", "08:00", "2027-02-11T10:00+09:00", carrier="MM"),
                           hl("ICN", "BKK", "2027-02-11", "13:00", "17:00"))
        self.assertEqual(c[0]["hub_transfer"]["minutes"], 180)

    def test_missing_time_not_combined_and_counted(self):
        c, info = self.combos(hl("NRT", "ICN", "2027-02-11", "08:00", None, carrier="MM"),
                              hl("ICN", "BKK", "2027-02-11", "13:00", "17:00"))
        self.assertEqual(c, [])
        self.assertEqual([(x["leg"], why) for x, why in info["no_time"]], [("out1", "도착 시각 없음")])
        c, info = self.combos(hl("NRT", "ICN", "2027-02-11", "08:00", "10:00", carrier="MM"),
                              hl("ICN", "BKK", "2027-02-11", None, "17:00"))
        self.assertEqual([(x["leg"], why) for x, why in info["no_time"]], [("out2", "출발 시각 없음")])

    def test_total_none_when_baggage_unknown(self):
        c, _ = self.combos(hl("NRT", "ICN", "2027-02-11", "08:00", "10:00", carrier="MM"),
                           hl("ICN", "BKK", "2027-02-11", "13:00", "17:00", bag=None))
        self.assertIsNone(c[0]["total_jpy"])
        self.assertEqual(c[0]["price_jpy"], 20000)


def out_legs(**kw):
    """往路の区間航空券 2 枚(NRT→ICN MM 8,000+2,000 / ICN→BKK 7C 20,000+3,000、乗り継ぎ 3 時間)。"""
    return [hl("NRT", "ICN", "2027-02-11", "08:00", "10:30", carrier="MM", no="MM1", price=8000, **kw),
            hl("ICN", "BKK", "2027-02-11", "13:30", "17:30", carrier="7C", no="7C1", price=20000, bag=3000, **kw)]


def back_legs(**kw):
    """復路の区間航空券 2 枚(BKK→ICN TW 15,000+2,000 / 翌日 ICN→NRT ZE 6,000+2,000、韓国で 1 泊)。"""
    return [hl("BKK", "ICN", "2027-02-14", "23:00", "2027-02-15T06:30", carrier="ZE", no="ZE2", price=15000, **kw),
            hl("ICN", "NRT", "2027-02-15", "12:00", "14:00", carrier="7C", no="7C2", price=6000, **kw)]


class HubReportTest(LogTestCase):
    def test_round_mixed_with_one_way_and_round_fares(self):
        fares = [fare(depart_date="2027-02-11", return_date="2027-02-14", price=60000),   # 往復 68,000
                 ow("back", "2027-02-14", "VZ", 30000, source_url="https://example.com/VZ")]   # 33,000
        summary, text, log_dir = self.run_once({"fares": fares, "hub_legs": out_legs()}, **PARAMS)
        top = combo_table(text)
        # 直接乗り継ぎ片道 33,000 + VZ 復路 33,000 = 66,000 が往復 68,000 より上
        self.assertIn("| 1 | ¥66,000 | 편도+편도 ⚠ 항공권 3장(변경·환불·수하물 따로) | MM MM1 + 7C 7C1 + VZ VZ2 | "
                      "🔁 직접 환승(ICN) ⚠ 항공권 2장 + ✅ 직항 | "
                      "가는 편 02-11 NRT 08:00→ICN 10:30 · ICN 직접 환승 대기 3시간 · ICN 13:30→BKK 17:30 / 오는 편 02-14 ?→? |",
                      top)
        self.assertIn("[MM](https://example.com/MM) + [7C](https://example.com/7C) + [VZ](https://example.com/VZ)", top)
        self.assertIn("직접 환승: 지연 시 보상 없음·수하물 재위탁 필요 가능", top)
        self.assertIn("| 2 | ¥68,000 | 왕복 |", top)
        detail = combo(text).split("### 상세")[1]
        self.assertIn("**1위 ¥66,000 — MM MM1 + 7C 7C1 + VZ VZ2** (🔁 직접 환승(ICN) ⚠ 항공권 2장 + ✅ 직항) "
                      "⚠ 항공권 3장(변경·환불·수하물 따로)", detail)
        self.assertEqual(detail.split("\n\n")[1].count("- 예약:"), 3)               # 航空券ごとの予約リンク
        self.assertIn("- 운임·수하물: MM · 검색 화면 · 위탁 없음(추가 ¥2,000) · 운임 ¥8,000 + 수하물 ¥2,000", detail)
        # ②出国の片道 TOP・④周辺にも確定として入る
        self.assertIn("| 1 | 02-11 | MM MM1 + 7C 7C1 | NRT 08:00→ICN 10:30 · ICN 직접 환승 대기 3시간 · ICN 13:30→BKK 17:30 | "
                      "🔁 직접 환승(ICN) ⚠ 항공권 2장 | ¥33,000 |", out_top(text))
        self.assertIn("[MM](https://example.com/MM) + [7C](https://example.com/7C)", out_top(text))
        row = nearby_rows(text)[0]
        self.assertEqual(row["총액"], "¥66,000")
        self.assertIn("편도+편도 ⚠ 항공권 3장", row["구성"])
        self.assertIn("MM1 + 7C1 · 🔁 직접 환승(ICN) ⚠ 항공권 2장", row["출국편(현지)"])
        self.assertIn("ICN 직접 환승 대기 3시간", row["출국편(현지)"])
        self.assertIn("VZ2 · ✅ 직항", row["귀국편(현지)"])
        self.assertEqual(row["링크"], "[MM 예약](https://example.com/MM) + [7C 예약](https://example.com/7C) + "
                         "[VZ 예약](https://example.com/VZ)")
        hub_sec = section(text, "직접 환승 구간 항공권")
        self.assertIn("구간 항공권 2건 (가는 편 1구간 1 · 2구간 1, 오는 편 1구간 0 · 2구간 0) → 직접 환승 조합 1건", hub_sec)
        self.assertIn("같은 공항 환승 180분 이상, 공항 이동(예: GMP→ICN) 300분 이상(같은 도시 공항끼리만, 예: 부산↔인천 불가), "
                      "대기 24시간 이하", hub_sec)
        # 前回比較用の最安にも入る・区間航空券は fares.json と分けて保存
        self.assertEqual(summary["best_total_jpy"], 66000)
        self.assertEqual(summary["fares"], 2)
        self.assertEqual(summary["hub_legs"], 2)
        self.assertEqual(len(json.loads((log_dir / "fares.json").read_text(encoding="utf-8"))), 2)
        self.assertEqual([x["leg"] for x in json.loads((log_dir / "hub_legs.json").read_text(encoding="utf-8"))],
                         ["out1", "out2"])
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        for needle in ("편도+편도 ⚠ 항공권 3장(변경·환불·수하물 따로)", "🔁 직접 환승(ICN) ⚠ 항공권 2장",
                       "ICN 직접 환승 대기 3시간", "https://example.com/MM", "https://example.com/7C",
                       "직접 환승 구간 항공권 (한국 공항)", "직접 환승 조합 1건", "MM: 검색 화면 · 위탁 없음(추가 ¥2,000)"):
            self.assertIn(needle, html)
        self.assertEqual(html.count('href="https://example.com/MM"'), html.count('href="https://example.com/7C"'))

    def test_both_directions_four_tickets_and_overnight(self):
        _, text, log_dir = self.run_once({"fares": [], "hub_legs": out_legs() + back_legs()}, **PARAMS)
        top = combo_table(text)
        # 往路 33,000 + 復路(2/14 発・ソウル 1 泊・2/15 着)17,000 + 8,000 = 58,000
        self.assertIn("| 1 | ¥58,000 | 편도+편도 ⚠ 항공권 4장(변경·환불·수하물 따로) | MM MM1 + 7C 7C1 + ZE ZE2 + 7C 7C2 |", top)
        self.assertIn("오는 편 02-14 BKK 23:00→ICN 06:30 · ICN 직접 환승 대기 5시간30분 · 02-15 ICN 12:00→NRT 14:00", top)
        self.assertIn("4장", (log_dir / "report.html").read_text(encoding="utf-8"))

    def test_one_way_route_two_tickets(self):
        _, text, log_dir = self.run_once({"fares": [ow("out", "2027-02-11", "ZG", 40000)], "hub_legs": out_legs()},
                                         trip="one-way", **PARAMS)
        top = combo_table(text)
        self.assertIn("| 1 | ¥33,000 | 편도 ⚠ 항공권 2장(변경·환불·수하물 따로) | MM MM1 + 7C 7C1 |", top)
        self.assertIn("| 2 | ¥43,000 | 편도 | ZG ZG1 |", top)
        self.assertIn("구간 항공권 2건 (가는 편 1구간 1 · 2구간 1) → 직접 환승 조합 1건", section(text, "직접 환승 구간"))

    def test_airport_change_warning_and_no_time_shown(self):
        legs = [hl("HND", "GMP", "2027-02-11", "08:00", "10:00", carrier="MM", no="MM9"),
                hl("ICN", "BKK", "2027-02-11", "15:00", "19:00", no="7C9"),
                hl("NRT", "ICN", "2027-02-11", "09:00", None, carrier="ZE", no="ZE1")]          # 到着時刻なし
        _, text, log_dir = self.run_once({"fares": [ow("back", "2027-02-14", "VZ", 30000)], "hub_legs": legs},
                                         **PARAMS)
        top = combo_table(text)
        self.assertIn("🔁 직접 환승(GMP→ICN) ⚠ 항공권 2장", top)
        self.assertIn("GMP→ICN 공항 이동 직접 환승 대기 5시간", top)
        self.assertIn("공항 이동 필요(GMP→ICN)", top)
        hub_sec = section(text, "직접 환승 구간 항공권")
        self.assertIn("⚠ 시각 미확인으로 조합하지 못한 구간 항공권 1건: 가는 편 1구간(출발지→한국) ZE ZE1 02-11(도착 시각 없음)",
                      hub_sec)
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        self.assertIn("시각 미확인으로 조합하지 못한 구간 항공권 1건", html)
        self.assertIn("GMP→ICN 공항 이동 직접 환승 대기 5시간", html)

    def test_baggage_unknown_goes_to_no_total(self):
        legs = [out_legs()[0], hl("ICN", "BKK", "2027-02-11", "13:30", "17:30", no="7C1", price=1000, bag=None,
                                  currency="KRW", market="KR")]
        _, text, log_dir = self.run_once({"fares": [ow("back", "2027-02-14", "VZ", 30000)], "hub_legs": legs}, **PARAMS)
        self.assertNotIn("직접 환승", combo_table(text))
        nt = section(text, "수하물 요금 미확인")
        self.assertIn("| - | ¥8,120 (1,000 KRW) | MM MM1 + 7C 7C1 | 🔁 직접 환승(ICN) ⚠ 항공권 2장 |", nt)
        self.assertIn("일본 사이트 · [MM](https://example.com/MM) + 한국 사이트 · [7C](https://example.com/7C)", nt)
        self.assertIn("수하물 요금 미확인", nt)
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        self.assertIn("¥8,120 MM MM1 + 7C 7C1 🔁 직접 환승(ICN) ⚠ 항공권 2장 2027-02-11", html)

    def test_market_diff_excludes_hub_legs(self):
        legs = out_legs() + [hl("ICN", "BKK", "2027-02-11", "13:30", "17:30", no="7C1", price=150000, bag=30000,
                                currency="KRW", market="KR")]
        _, text, _ = self.run_once({"fares": [ow("back", "2027-02-14", "VZ", 30000)], "hub_legs": legs}, **PARAMS)
        self.assertIn("같은 항공편을 두 나라 사이트에서 모두 확인한 건이 없어", section(text, "일본/한국 사이트 가격차"))

    def test_adults_total_and_time_window_on_composite(self):
        legs = out_legs(adults=2)
        fares = [ow("back", "2027-02-14", "VZ", 60000, bag=6000, adults=2)]
        _, text, _ = self.run_once({"fares": fares, "hub_legs": legs}, adults=2, **PARAMS)
        self.assertIn("| 1 | ¥99,000 (1인 ¥49,500) | 편도+편도 ⚠ 항공권 3장", combo_table(text))   # 33,000 + 66,000
        # 往路の到着時間帯は 2 枚目の到着(17:30)で判定する
        _, text, _ = self.run_once({"fares": [ow("back", "2027-02-14", "VZ", 30000)], "hub_legs": out_legs()},
                                   now=NOW + timedelta(seconds=1), out_arrive_window=["18:00", "23:59"], **PARAMS)
        self.assertNotIn("직접 환승(ICN)", combo_table(text))
        self.assertIn("조건 밖 1건 제외", text)
        _, text, _ = self.run_once({"fares": [ow("back", "2027-02-14", "VZ", 30000)], "hub_legs": out_legs()},
                                   now=NOW + timedelta(seconds=2), out_arrive_window=["17:00", "23:59"],
                                   out_depart_window=["07:30", "09:00"], **PARAMS)
        self.assertIn("직접 환승(ICN)", combo_table(text))

    def test_rejected_when_self_transfer_disallowed(self):
        summary, text, log_dir = self.run_once({"fares": [], "hub_legs": out_legs()}, allow_self_transfer=False,
                                               **PARAMS)
        self.assertEqual(summary["hub_legs"], 0)
        self.assertEqual(sum(1 for k, _, _ in summary["rejected"] if k == "구간 항공권"), 2)
        self.assertIn("저장 거절(구간 항공권)", text)
        self.assertIn("allow_self_transfer = false", text)

    def test_without_hub_legs_no_hub_output(self):
        summary, text, log_dir = self.run_once({"fares": [fare(depart_date="2027-02-11", return_date="2027-02-14")]},
                                               **PARAMS)
        self.assertNotIn("hub_legs", summary)
        self.assertNotIn("hub_carriers_checked", summary)
        self.assertFalse((log_dir / "hub_legs.json").exists())
        self.assertNotIn("직접 환승 구간", text)
        self.assertNotIn("직접 환승 구간", (log_dir / "report.html").read_text(encoding="utf-8"))
        self.assertNotIn("hub", ingest.preview(self.conn, make_cfg(), log_dir, NOW, fake_fx))

    def test_cli_report_regenerates_with_hub_legs(self):
        from fdf import __main__ as cli
        _, text, log_dir = self.run_once({"fares": [ow("back", "2027-02-14", "VZ", 30000)], "hub_legs": out_legs()},
                                         **PARAMS)
        (log_dir / "report.md").unlink()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["--db", ":memory:", "report", str(log_dir)]), 0)
        regen = (log_dir / "report.md").read_text(encoding="utf-8")
        self.assertIn("| 1 | ¥66,000 | 편도+편도 ⚠ 항공권 3장", combo_table(regen))
        self.assertEqual(section(regen, "직접 환승 구간 항공권"), section(text, "직접 환승 구간 항공권"))


class HubPreviewTest(LogTestCase):
    def write(self, payload, **params):
        plan = prepare.build_plan(self.conn, make_cfg(), {**BASE_PARAMS, **PARAMS, **params}, NOW, self.tmp)
        log_dir = pathlib.Path(plan["log_dir"])
        (log_dir / "results.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return log_dir

    def test_preview_leg_best_and_no_time(self):
        legs = out_legs() + back_legs() + [
            hl("ICN", "BKK", "2027-02-12", "09:00", "13:00", no="7C5", price=15000),          # 翌日の 2 番目 17,000
            hl("ICN", "BKK", "2027-02-11", None, "20:00", no="7C6", price=30000),              # 出発時刻なし
        ]
        log_dir = self.write({"fares": [ow("back", "2027-02-14", "VZ", 30000)], "hub_legs": legs})
        p = ingest.preview(self.conn, make_cfg(), log_dir, NOW, fake_fx)
        h = p["hub"]
        self.assertEqual(h["leg_best"]["out1"], {"by_date": [{"date": "2027-02-11", "days_after_input": 0, "total_jpy": 10000}],
                                                 "min_jpy": 10000})
        self.assertEqual(h["leg_best"]["out2"]["by_date"],
                         [{"date": "2027-02-11", "days_after_input": 0, "total_jpy": 23000},
                          {"date": "2027-02-12", "days_after_input": 1, "total_jpy": 17000}])
        self.assertEqual(h["leg_best"]["out2"]["min_jpy"], 17000)
        self.assertEqual(h["leg_best"]["back2"]["by_date"], [{"date": "2027-02-15", "days_after_input": 1, "total_jpy": 8000}])
        self.assertEqual((h["combined"], h["no_time"]), (3, 1))
        self.assertIn("out2 7C 7C6 2027-02-11 (출발 시각 없음)", h["no_time_legs"])
        first = p["combo_top"][0]
        # 往路は翌日の 7C5 と組む(10:30 着 → 翌 09:00 発 22 時間 30 分)10,000 + 17,000 / 復路 ZE+7C 25,000
        self.assertEqual(first["total_jpy"], 52000)
        self.assertEqual(first["kind"], "편도+편도 ⚠ 항공권 4장(변경·환불·수하물 따로)")
        self.assertEqual(first["sources"], ["https://example.com/MM", "https://example.com/7C",
                                            "https://example.com/ZE", "https://example.com/7C"])
        self.assertIn("ICN 직접 환승 대기 22시간30분", first["schedule"])
        row = next(r for r in p["out_top"] if r["path"].startswith("🔁 직접 환승"))
        self.assertEqual(row["links"], ["https://example.com/MM", "https://example.com/7C"])


class HubPrunedTest(LogTestCase):
    """区間航空券の省略: 下限 = 1 人のカレンダー最安 × N + pair(同じ方向のもう一方の区間 + 反対方向の確定片道)。"""

    def test_lower_multiplied_once_and_recomputed(self):
        pruned = [
            # out2 の別会社: 1 人 20,000 × 2 + pair(MM 往路 1 区間 10,000 + VZ 復路 66,000、どちらも 2 人分)
            {"airline": "LJ", "dates": "2027-02-11", "lower_bound": 20000, "currency": "JPY", "pair_total_jpy": 76000,
             "best_total_jpy": 110000, "source_url": "https://example.com/lj", "category": "out2"},
            # back1: 同じ方向のもう一方(back2)がこの実行に無い → 근거 부족
            {"airline": "TG", "dates": "2027-02-14", "lower_bound": 30000, "currency": "JPY", "pair_total_jpy": 80000,
             "best_total_jpy": 120000, "source_url": "https://example.com/tg", "category": "back1"},
        ]
        fares = [ow("back", "2027-02-14", "VZ", 60000, bag=6000, adults=2)] + [
            fare(depart_date="2027-02-11", return_date="2027-02-14", price=150000, baggage_fee=16000, adults=2)
            for _ in range(1)]
        summary, text, log_dir = self.run_once({"fares": fares, "hub_legs": out_legs(adults=2), "pruned": pruned},
                                               adults=2, **PARAMS)
        self.assertEqual(summary["pruned"][0]["lower_jpy"], 116000)                    # 20,000 × 2 + 76,000(×N しない)
        sec = section(text, "달력 최저가가 비싸")
        self.assertIn("직접 환승 구간은 같은 방향 다른 구간의 확정 최저 + 반대 방향 확정 편도 최저를 더해 비교합니다", sec)
        line = sec.split("| LJ |")[1].split("\n")[0]
        self.assertIn("¥116,000 (1인 20,000 JPY × 2명 · 다른 구간·반대 방향 ¥76,000 포함)", line)
        # 再計算: この実行の out1 最安 10,000 + 復路確定片道最安 66,000 = 76,000 → 保存値と同じ
        self.assertNotIn("재계산", line)
        self.assertNotIn("⚠ 이번 실행에", line)
        self.assertIn("| 직접 환승 가는 편 2구간(한국→목적지) | LJ |", sec)
        tg = sec.split("| TG |")[1].split("\n")[0]
        self.assertIn("⚠ 이번 실행에 같은 방향 오는 편 2구간(한국→출발지) 확정 운임이(가) 없어 하한을 다시 계산할 수 없음 — 생략 근거 부족",
                      tg)
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        self.assertIn("[직접 환승 가는 편 2구간(한국→목적지)] LJ 2027-02-11: 달력 하한 ¥116,000", html)

    def test_recompute_with_cheaper_current_values_flags(self):
        pruned = [{"airline": "LJ", "dates": "2027-02-11", "lower_bound": 30000, "currency": "JPY",
                   "pair_total_jpy": 50000, "best_total_jpy": 70000, "source_url": "https://example.com/lj",
                   "category": "out2"}]
        # この実行: out1 最安 10,000、復路確定片道最安(直接乗り継ぎ片道を含む)= ZE+7C 25,000 → 下限 30,000+35,000 = 65,000
        fares = [ow("back", "2027-02-14", "VZ", 30000)] + [
            fare(depart_date="2027-02-11", return_date="2027-02-14", price=60000 + i * 1000) for i in range(5)]
        _, text, _ = self.run_once({"fares": fares, "hub_legs": out_legs() + back_legs(), "pruned": pruned}, **PARAMS)
        line = section(text, "달력 최저가가 비싸").split("| LJ |")[1].split("\n")[0]
        self.assertIn("재계산: 이번 실행 가는 편 1구간(출발지→한국) 최저 ¥10,000 + 반대 방향 확정 편도 최저 ¥25,000 기준 하한 ¥65,000",
                      line)
        self.assertIn("⚠ 최종 5위", line)

    def test_categories_validation(self):
        pruned = [{"airline": "LJ", "dates": "2027-02-11", "lower_bound": 30000, "currency": "JPY", "pair_total_jpy": 1000,
                   "best_total_jpy": 30000, "source_url": "https://example.com/lj", "category": c}
                  for c in ("out1", "back2", "round")]
        summary, _, _ = self.run_once({"fares": [], "pruned": pruned}, trip="one-way", **PARAMS)
        # 片道路線: out1 は pair 可(同じ方向のもう一方)、back2 は無い区間、round の pair は取り違え
        self.assertEqual([p["category"] for p in summary["pruned"]], ["out1"])
        reasons = [why for k, _, why in summary["rejected"] if k == "생략 기록"]
        self.assertTrue(any("오는 편 구간(back2)" in w for w in reasons))
        self.assertTrue(any("pair_total_jpy 는 category out/back 에만" in w for w in reasons))


class HubPrepareTest(LogTestCase):
    def legs_of(self, plan):
        return {(h["key"], x["leg"]): x for h in plan["hub_routes"] for x in h["legs"]}

    def test_hub_routes_two_keys_per_city_and_dates(self):
        # 実ファイルの airlines.toml に依存しない(区間の路線キーが未登録 = 空の一覧)
        plan = prepare.build_plan(self.conn, make_cfg([]), {**BASE_PARAMS, **PARAMS, "return_date_base": "2027-02-14"},
                                  NOW, self.tmp)
        # 本路線と同じく方向のない 2 キー: out1・back2 = TYO-SEL、out2・back1 = SEL-BKK
        self.assertEqual([h["key"] for h in plan["hub_routes"]], ["TYO-SEL", "SEL-BKK", "TYO-PUS", "PUS-BKK"])
        legs = self.legs_of(plan)
        self.assertEqual(sorted(k for k in legs if k[0] == "TYO-SEL"), [("TYO-SEL", "back2"), ("TYO-SEL", "out1")])
        self.assertEqual(sorted(k for k in legs if k[0] == "SEL-BKK"), [("SEL-BKK", "back1"), ("SEL-BKK", "out2")])
        self.assertEqual(legs[("TYO-SEL", "out1")]["to"], ["ICN", "GMP"])
        self.assertEqual(legs[("TYO-SEL", "back2")]["from"], ["ICN", "GMP"])
        self.assertEqual(legs[("TYO-SEL", "out1")]["dates"], ["2027-02-11"])
        self.assertEqual(legs[("SEL-BKK", "out2")]["dates"], ["2027-02-11", "2027-02-12", "2027-02-13"])
        self.assertEqual(legs[("TYO-SEL", "back2")]["dates"], ["2027-02-14", "2027-02-15", "2027-02-16"])
        tyo_sel = plan["hub_routes"][0]
        self.assertTrue(tyo_sel["airlines_missing"])                                   # airlines.toml には未登録
        self.assertTrue(tyo_sel["carrier_check"]["needed"])
        # 登録された区間の路線キーは本路線と同じく航空会社・ブラウザ対象を出す
        airlines = [{"code": "MM", "name": "Peach", "routes": ["TYO-SEL"], "browser_access": "allowed",
                     "terms_checked": "2026-11-29"}]
        plan = prepare.build_plan(self.conn, make_cfg(airlines), {**BASE_PARAMS, **PARAMS}, NOW + timedelta(seconds=1),
                                  self.tmp)
        self.assertEqual([b["code"] for b in plan["hub_routes"][0]["browser_targets"]], ["MM"])

    def test_dates_same_as_report_without_return_base_and_no_past(self):
        # 帰国日の入力なし: 復路はレポートと同じ input_window(出発 2/11 + 滞在 2~4泊 ± 1日 = 2/12~2/16)、2 番目は 2/17 まで
        plan = prepare.build_plan(self.conn, make_cfg(), {**BASE_PARAMS, **ROUTE_PARAMS}, NOW, self.tmp)
        legs = self.legs_of(plan)
        self.assertEqual(legs[("SEL-BKK", "back1")]["dates"],
                         ["2027-02-12", "2027-02-13", "2027-02-14", "2027-02-15", "2027-02-16"])
        self.assertEqual(legs[("TYO-SEL", "back2")]["dates"][-1], "2027-02-18")
        # 出発日の範囲が今日より前から始まっていれば過去の日は出さない(今日 = 11/29)
        plan = prepare.build_plan(self.conn, make_cfg(), {**BASE_PARAMS, "depart_start": "2026-11-28",
                                                          "depart_end": "2026-11-30", "trip": "one-way"},
                                  NOW + timedelta(seconds=1), self.tmp)
        legs = self.legs_of(plan)
        self.assertEqual(legs[("TYO-SEL", "out1")]["dates"], ["2026-11-29", "2026-11-30"])
        self.assertEqual(legs[("SEL-BKK", "out2")]["dates"], ["2026-11-29", "2026-11-30", "2026-12-01", "2026-12-02"])

    def test_carrier_check_safe_reuse(self):
        hub_check = {"fares": [], "hub_carrier_check": [
            {"key": "TYO-SEL", "source_urls": ["https://example.com/r"]},
            {"key": "TYO-XXX", "source_urls": ["https://example.com/r"]},
            {"key": "SEL-BKK", "source_urls": []}]}
        summary, _, _ = self.run_once(hub_check, **PARAMS)
        self.assertEqual(list(summary["hub_carriers_checked"]), ["TYO-SEL"])
        self.assertEqual(sum(1 for k, _, _ in summary["rejected"] if k == "hub_carrier_check"), 2)
        later = NOW + timedelta(days=30)
        # airlines.toml に区間の路線キーが無いと常に確認が必要なので、登録済みの設定で再利用だけを見る
        cfg = make_cfg([{"code": "MM", "name": "Peach", "routes": ["TYO-SEL", "SEL-BKK"], "browser_access": "allowed"}])
        cc = {h["key"]: h["carrier_check"]["needed"]
              for h in prepare.build_plan(self.conn, cfg, {**BASE_PARAMS, **ROUTE_PARAMS}, later, self.tmp)["hub_routes"]}
        self.assertEqual((cc["TYO-SEL"], cc["SEL-BKK"]), (False, True))      # 区間の確認は区間の確認として再利用

        def main_plan(now, **kw):
            return prepare.build_plan(self.conn, cfg, {**BASE_PARAMS, "key": "TYO-SEL", "destination": ["ICN", "GMP"],
                                                              **kw}, now, self.tmp)["carrier_check"]["needed"]
        # 区間の確認(直行便の運航会社だけ)は、経由も見る max_stops≥1 の本路線 TYO-SEL では再利用しない
        self.assertTrue(main_plan(later + timedelta(seconds=1)))
        # max_stops=0 の本路線なら再利用する
        self.assertFalse(main_plan(later + timedelta(seconds=2), max_stops=0))
        # 本路線 SEL-BKK の確認は区間 SEL-BKK の確認として再利用する
        self.run_once({"fares": [], "carrier_check": {"checked": True, "source_urls": ["https://example.com/m"]}},
                      now=NOW + timedelta(seconds=5), key="SEL-BKK", origin=["ICN", "GMP"], **ROUTE_PARAMS)
        cc = {h["key"]: h["carrier_check"]["needed"]
              for h in prepare.build_plan(self.conn, cfg, {**BASE_PARAMS, **ROUTE_PARAMS},
                                          later + timedelta(seconds=3), self.tmp)["hub_routes"]}
        self.assertEqual((cc["TYO-SEL"], cc["SEL-BKK"]), (False, False))

    def test_main_route_reuse_needs_enough_max_stops(self):
        """運航確認の記録は、確認した範囲(その実行の max_stops)が今回の max_stops 以上のときだけ再利用する。"""
        check = {"fares": [], "carrier_check": {"checked": True, "source_urls": ["https://example.com/m"]}}

        def needed(now, **kw):
            return prepare.build_plan(self.conn, make_cfg(), {**BASE_PARAMS, **kw}, now, self.tmp)["carrier_check"]["needed"]
        # 直行だけ見た確認(max_stops=0) → max_stops=1 の検索では再確認、0 なら再利用
        self.run_once(check, max_stops=0)
        self.assertTrue(needed(NOW + timedelta(days=1)))
        self.assertFalse(needed(NOW + timedelta(days=1, seconds=1), max_stops=0))
        # max_stops=1 で確認した記録は 0・1 どちらでも再利用
        self.run_once(check, now=NOW + timedelta(days=2))
        self.assertFalse(needed(NOW + timedelta(days=3)))
        self.assertFalse(needed(NOW + timedelta(days=3, seconds=1), max_stops=0))

    def test_old_record_without_max_stops_counts_as_direct_only(self):
        check = {"fares": [], "carrier_check": {"checked": True, "source_urls": ["https://example.com/m"]}}
        _, _, log_dir = self.run_once(check)
        params = json.loads((log_dir / "params.json").read_text(encoding="utf-8"))
        del params["max_stops"]                                   # 判別できない記録
        (log_dir / "params.json").write_text(json.dumps(params), encoding="utf-8")
        plan = prepare.build_plan(self.conn, make_cfg(), dict(BASE_PARAMS), NOW + timedelta(days=1), self.tmp)
        self.assertTrue(plan["carrier_check"]["needed"])           # 範囲不足とみなして再確認
        plan = prepare.build_plan(self.conn, make_cfg(), {**BASE_PARAMS, "max_stops": 0}, NOW + timedelta(days=1, seconds=1),
                                  self.tmp)
        self.assertFalse(plan["carrier_check"]["needed"])          # 直行だけの検索なら再利用

    def test_no_hub_routes_when_disabled_or_one_way(self):
        for params in ({"max_stops": 0}, {"allow_self_transfer": False}, {"allowed_via": []}):
            plan = prepare.build_plan(self.conn, make_cfg(), {**BASE_PARAMS, **params}, NOW + timedelta(seconds=len(str(params))),
                                      self.tmp)
            self.assertEqual(plan["hub_routes"], [], params)
        plan = prepare.build_plan(self.conn, make_cfg(), {**BASE_PARAMS, "trip": "one-way"}, NOW + timedelta(minutes=1),
                                  self.tmp)
        self.assertEqual({x["leg"] for h in plan["hub_routes"] for x in h["legs"]}, {"out1", "out2"})


class HubReviewFixTest(LogTestCase):
    """リビュー指摘・利用者決定(2026-12-01)の固定: 翌日出発の日付表示、日付だけの時刻、時間帯換算、
    数える組の範囲、別都市の乗り継ぎ禁止、同じ便の重複除去、return_segments 拒否、重複数。"""

    def combos(self, legs, **params):
        rows, route, rejected = normalized(legs, **params)
        self.assertEqual(rejected, [])
        return hub.combine(rows, route)

    def test_next_day_second_ticket_date_shown_md_and_html(self):
        legs = [hl("NRT", "ICN", "2027-02-11", "08:00", "10:30", carrier="MM", no="MM1", price=8000),
                hl("ICN", "BKK", "2027-02-12", "09:00", "13:00", no="7C5", price=15000)]
        _, text, log_dir = self.run_once({"fares": [ow("back", "2027-02-14", "VZ", 30000)], "hub_legs": legs}, **PARAMS)
        expect = "NRT 08:00→ICN 10:30 · ICN 직접 환승 대기 22시간30분 · 02-12 ICN 09:00→BKK 13:00"
        self.assertIn("가는 편 02-11 " + expect, combo_table(text))
        self.assertIn("- 일정: 가는 편 02-11 " + expect, combo(text))
        self.assertIn(expect, out_top(text))
        self.assertIn(expect, nearby_rows(text)[0]["출국편(현지)"])
        html = (log_dir / "report.html").read_text(encoding="utf-8")
        self.assertIn(expect, html.split("<h2>④")[1].split("<h2>⑤")[0])
        # 総額比較不可の表(日付欄)にも出す
        legs[1] = hl("ICN", "BKK", "2027-02-12", "09:00", "13:00", no="7C5", price=15000, bag=None)
        _, text, log_dir = self.run_once({"fares": [], "hub_legs": legs}, now=NOW + timedelta(seconds=1), **PARAMS)
        self.assertIn("| 2027-02-11 (2구간 02-12 출발) (편도·가는 편) |", section(text, "수하물 요금 미확인"))
        self.assertIn("2027-02-11 (2구간 02-12 출발) —", (log_dir / "report.html").read_text(encoding="utf-8"))

    def test_date_only_time_is_no_time_and_timezone_converted(self):
        date_only = [seg("MM", "MM1", "NRT", "ICN", "2027-02-11T08:00", "2027-02-11")]
        c, info = self.combos([hl("NRT", "ICN", "2027-02-11", carrier="MM", segments=date_only),
                               hl("ICN", "BKK", "2027-02-11", "13:00", "17:00")])
        self.assertEqual((c, [why for _, why in info["no_time"]]), ([], ["도착 시각 없음"]))
        # 01:00 UTC = 10:00 KST → 13:00 発まで 180 分(時間帯を外すだけだと 720 分になる)
        c, _ = self.combos([hl("NRT", "ICN", "2027-02-11", "08:00", "2027-02-11T01:00+00:00", carrier="MM"),
                            hl("ICN", "BKK", "2027-02-11", "13:00", "17:00")])
        self.assertEqual(c[0]["hub_transfer"]["minutes"], 180)

    def test_overnight_first_flight_uses_arrival_date(self):
        # back1 が夜行(2/14 23:30 発 → 2/15 07:00 着)。back2 は到着日の翌日 2/16 06:00 発 = 待ち 23 時間 → 組み合わせる
        night = hl("BKK", "ICN", "2027-02-14", "23:30", "2027-02-15T07:00", carrier="ZE", no="ZE9")
        c, info = self.combos([night, hl("ICN", "NRT", "2027-02-16", "06:00", "08:30", no="7C9")])
        self.assertEqual((len(c), c[0]["hub_transfer"]["minutes"], info["out_of_rule"]), (1, 23 * 60, 0))
        # 24 時間 1 分は条件外(到着日の翌日なので件数に数える)
        c, info = self.combos([night, hl("ICN", "NRT", "2027-02-16", "07:01", "09:30", no="7C9")])
        self.assertEqual((c, info["out_of_rule"]), ([], 1))
        # 到着日の 2 日後(2/17)は候補外 → 件数にも数えない
        c, info = self.combos([night, hl("ICN", "NRT", "2027-02-17", "06:00", "08:30", no="7C9")])
        self.assertEqual((c, info["out_of_rule"]), ([], 0))
        # 到着前の出発(到着日当日)は条件外として数える
        c, info = self.combos([night, hl("ICN", "NRT", "2027-02-15", "05:00", "07:30", no="7C9")])
        self.assertEqual((c, info["out_of_rule"]), ([], 1))
        # レポートでも 1 枚目の日付と違う 2 枚目の日付を明示する
        _, text, _ = self.run_once({"fares": [ow("out", "2027-02-11", "ZG", 30000)],
                                    "hub_legs": [night, hl("ICN", "NRT", "2027-02-16", "06:00", "08:30", no="7C9")]},
                                   **PARAMS)
        self.assertIn("BKK 23:30→ICN 07:00 · ICN 직접 환승 대기 23시간 · 02-16 ICN 06:00→NRT 08:30",
                      section(text, "③ 귀국 편도"))

    def test_out_of_rule_counts_only_same_or_next_day_pairs(self):
        a = hl("NRT", "ICN", "2027-02-11", "08:00", "10:00", carrier="MM")
        c, info = self.combos([a, hl("ICN", "BKK", "2027-02-13", "09:00", "13:00")])   # 到着日の 2 日後 = 候補外
        self.assertEqual((c, info["out_of_rule"]), ([], 0))
        c, info = self.combos([a, hl("ICN", "BKK", "2027-02-12", "11:00", "15:00")])   # 翌日・25 時間 = 条件外
        self.assertEqual((c, info["out_of_rule"]), ([], 1))

    def test_different_city_transfer_rejected(self):
        c, info = self.combos([hl("NRT", "PUS", "2027-02-11", "08:00", "10:00", carrier="MM"),
                               hl("ICN", "BKK", "2027-02-11", "18:00", "22:00")])
        self.assertEqual((c, info["out_of_rule"]), ([], 1))
        c, _ = self.combos([hl("NRT", "GMP", "2027-02-11", "08:00", "10:00", carrier="MM"),
                            hl("ICN", "BKK", "2027-02-11", "18:00", "22:00")])
        self.assertEqual(len(c), 1)
        _, text, _ = self.run_once({"fares": [], "hub_legs": [hl("NRT", "PUS", "2027-02-11", "08:00", "10:00", carrier="MM"),
                                                             hl("ICN", "BKK", "2027-02-11", "18:00", "22:00")]}, **PARAMS)
        self.assertIn("환승 조건 밖이라 조합하지 않은 쌍 1건", section(text, "직접 환승 구간 항공권"))
        self.assertIn("같은 도시 공항끼리만", section(text, "직접 환승 구간 항공권"))

    def test_same_flight_combos_deduped(self):
        first = hl("NRT", "ICN", "2027-02-11", "08:00", "10:00", carrier="MM", no="MM1", price=8000)
        jp = hl("ICN", "BKK", "2027-02-11", "13:00", "17:00", no="7C1", price=20000)                      # 22,000
        kr = hl("ICN", "BKK", "2027-02-11", "13:00", "17:00", no="7C1", price=150000, bag=10000,
                currency="KRW", market="KR", site="7C KR")                                                # 19,200
        c, info = self.combos([first, jp, kr])
        self.assertEqual([x["total_jpy"] for x in c], [29200])                    # 総額最安 1 件
        self.assertEqual((info["same_flight"], info["combined"]), (1, 1))
        # 総額がない方より総額がある方を残す
        c, _ = self.combos([first, hl("ICN", "BKK", "2027-02-11", "13:00", "17:00", no="7C1", price=1000, bag=None), jp])
        self.assertEqual([x["total_jpy"] for x in c], [32000])
        # 両方総額なし → 確認段階が高い方(合成の確認段階は低い方なので 1 枚目は final にする)
        f_final = hl("NRT", "ICN", "2027-02-11", "08:00", "10:00", carrier="MM", no="MM1", price=8000, confidence="final")
        c, _ = self.combos([f_final, hl("ICN", "BKK", "2027-02-11", "13:00", "17:00", no="7C1", price=1000, bag=None),
                            hl("ICN", "BKK", "2027-02-11", "13:00", "17:00", no="7C1", price=2000, bag=None,
                               confidence="final", site="7C B")])
        self.assertEqual([(x["total_jpy"], x["hub_parts"][1]["site"]) for x in c], [(None, "7C B")])
        # 同額 → 確認段階が高い方
        c, _ = self.combos([f_final, jp, hl("ICN", "BKK", "2027-02-11", "13:00", "17:00", no="7C1", price=20000,
                                            confidence="final", site="7C B")])
        self.assertEqual([(x["confidence"], x["hub_parts"][1]["site"]) for x in c], [("final", "7C B")])
        # 便名が 1 つでも無い組み合わせは重複判定しない(両方残る)
        c, info = self.combos([first, hl("ICN", "BKK", "2027-02-11", "13:00", "17:00", no="7C1", price=20000),
                               hl("ICN", "BKK", "2027-02-11", "13:00", "17:00", no="", price=21000, site="x",
                                  segments=[seg("7C", None, "ICN", "BKK", "2027-02-11T13:00", "2027-02-11T17:00")])])
        self.assertEqual((len(c), info["same_flight"]), (2, 0))
        _, text, _ = self.run_once({"fares": [], "hub_legs": [first, jp, kr]}, **PARAMS)
        self.assertIn("같은 편·같은 날짜 조합 중복 1건 제외", section(text, "직접 환승 구간 항공권"))
        self.assertIn("구간 항공권 3건", section(text, "직접 환승 구간 항공권"))            # 個別の記録はそのまま数える

    def test_return_segments_rejected(self):
        with self.assertRaisesRegex(ValidationError, "return_segments"):
            validate_hub_leg(hl("NRT", "ICN", "2027-02-11", return_segments=[seg("MM", "MM2", "ICN", "NRT")]),
                             route_of(**ROUTE_PARAMS), NOW, 14)
        validate_hub_leg(hl("NRT", "ICN", "2027-02-11", return_segments=[]), route_of(**ROUTE_PARAMS), NOW, 14)

    def test_hub_duplicates_counted_only_when_present(self):
        dup = hl("NRT", "ICN", "2027-02-11", "08:00", "10:00", carrier="MM", no="MM1")
        summary, _, log_dir = self.run_once({"fares": [], "hub_legs": [dup, dup]}, **PARAMS)
        self.assertEqual((summary["duplicates"], summary["hub_legs"]), (1, 1))
        self.assertEqual(ingest.preview(self.conn, make_cfg(), log_dir, NOW, fake_fx)["duplicates"], 1)


if __name__ == "__main__":
    unittest.main()
