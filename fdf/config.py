"""設定ファイル(TOML)の読み込みと、実行ごとの検索条件(Route)の組み立て。"""
from __future__ import annotations

import re
import tomllib
from dataclasses import asdict, dataclass, field, fields
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEY_RE = re.compile(r"^[A-Z]{3}-[A-Z]{3}$")
AIRPORT_RE = re.compile(r"^[A-Z]{3}$")
ASKED_FIELDS = ("key", "name", "origin", "destination", "depart_start", "depart_end",
                "stay_min_nights", "stay_max_nights", "adults")


@dataclass
class Route:
    """1回の検索条件。key は都市コードの組(例 TYO-BKK)で、航空会社リストやセール履歴の紐付けに使う。"""
    key: str
    name: str
    origin: list[str]
    destination: list[str]
    trip: str = "round"
    depart_start: str = ""
    depart_end: str = ""
    stay_min_nights: int = 1
    stay_max_nights: int = 30
    flex_days: int = 1
    max_stops: int = 0
    allowed_via: list[str] = field(default_factory=list)
    allow_self_transfer: bool = False
    min_connection_min: int = 180
    # 韓国空港での直接乗り継ぎ(区間航空券の組み合わせ)で空港を移動する場合(例: GMP 着 → ICN 発)の最小乗り継ぎ時間(分)
    min_connection_airport_change_min: int = 300
    max_layover_hours: int = 24
    baggage_kg: int = 0
    target_price_jpy: int = 0
    # 大人の人数(毎回聞く)。運賃 price は大人 N 人分の合計。旧 params.json に無ければ 1 人
    adults: int = 1
    markets: list[str] = field(default_factory=lambda: ["JP"])
    # 時間帯条件 ["HH:MM", "HH:MM"]。既定は終日(=条件なし)。開始>終了なら日付をまたぐ帯(例 22:00~06:00)
    out_depart_window: list[str] = field(default_factory=lambda: ["00:00", "23:59"])
    out_arrive_window: list[str] = field(default_factory=lambda: ["00:00", "23:59"])
    back_depart_window: list[str] = field(default_factory=lambda: ["00:00", "23:59"])
    back_arrive_window: list[str] = field(default_factory=lambda: ["00:00", "23:59"])

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Config:
    defaults: dict
    airlines: list[dict]
    settings: dict

    def airlines_for(self, key: str) -> list[dict]:
        return [a for a in self.airlines if key in a.get("routes", [])]

    def retention(self, k: str):
        return self.settings["retention"][k]


def _load_toml(path: Path) -> dict:
    with path.open("rb") as f:
        return tomllib.load(f)


def load(config_dir: Path | None = None) -> Config:
    config_dir = config_dir or ROOT / "config"
    defaults = _load_toml(config_dir / "routes.toml").get("defaults", {})
    known = {f.name for f in fields(Route)}
    unknown = set(defaults) - known
    if unknown:
        # 設定キーの誤字を黙って無視しない
        raise ValueError(f"routes.toml [defaults] 에 알 수 없는 키: {sorted(unknown)}")
    asked = set(defaults) & set(ASKED_FIELDS)
    if asked:
        raise ValueError(f"routes.toml [defaults] 에는 실행 때 묻는 항목을 넣지 않습니다: {sorted(asked)}")
    airlines = _load_toml(config_dir / "airlines.toml").get("airline", [])
    settings = _load_toml(config_dir / "settings.toml")
    return Config(defaults=defaults, airlines=airlines, settings=settings)


def make_route(cfg: Config, params: dict) -> Route:
    """既定値 + 実行時パラメータ(params.json の内容)から Route を作り、値を検証する。"""
    known = {f.name for f in fields(Route)}
    unknown = set(params) - known
    if unknown:
        raise ValueError(f"알 수 없는 검색 조건: {sorted(unknown)}")
    merged = {**cfg.defaults, **params}
    for k in ("key", "name", "origin", "destination", "depart_start", "depart_end"):
        if not merged.get(k):
            raise ValueError(f"검색 조건 '{k}' 이(가) 비어 있습니다")
    route = Route(**merged)
    if not KEY_RE.match(route.key):
        raise ValueError(f"노선키는 'TYO-BKK' 처럼 도시 코드 3자-3자여야 합니다: {route.key!r}")
    for code in route.origin + route.destination + route.allowed_via:
        if not AIRPORT_RE.match(code):
            raise ValueError(f"공항 코드는 대문자 3자여야 합니다: {code!r}")
    if route.trip not in ("round", "one-way"):
        raise ValueError(f"trip 은 'round' 또는 'one-way' 여야 합니다: {route.trip!r}")
    start, end = date.fromisoformat(route.depart_start), date.fromisoformat(route.depart_end)
    if end < start:
        raise ValueError("depart_end 가 depart_start 보다 앞섭니다")
    if isinstance(route.adults, bool) or not isinstance(route.adults, int) or route.adults < 1:
        raise ValueError(f"성인 인원(adults)은 1 이상의 정수여야 합니다: {route.adults!r}")
    if route.trip == "round" and not 0 <= route.stay_min_nights <= route.stay_max_nights:
        raise ValueError("체류 박수 범위가 잘못되었습니다")
    from .timefilter import parse_window  # 循環 import 回避
    for k in ("out_depart_window", "out_arrive_window", "back_depart_window", "back_arrive_window"):
        parse_window(getattr(route, k), k)
    return route
