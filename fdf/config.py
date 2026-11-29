"""設定ファイル(TOML)の読み込み。"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Route:
    id: str
    name: str
    origin: list[str]
    destination: list[str]
    trip: str = "round"
    depart_start: str = ""
    depart_end: str = ""
    stay_min_nights: int = 1
    stay_max_nights: int = 30
    flex_days: int = 3
    max_stops: int = 0
    allowed_via: list[str] = field(default_factory=list)
    allow_self_transfer: bool = False
    min_connection_min: int = 180
    max_layover_hours: int = 24
    baggage_kg: int = 0
    target_price_jpy: int = 0
    markets: list[str] = field(default_factory=lambda: ["JP"])
    preferred_origin: list[str] = field(default_factory=list)
    preferred_destination: list[str] = field(default_factory=list)


@dataclass
class Config:
    routes: dict[str, Route]
    airlines: list[dict]
    settings: dict

    def route(self, route_id: str) -> Route:
        if route_id not in self.routes:
            known = ", ".join(sorted(self.routes)) or "(なし)"
            raise KeyError(f"노선 '{route_id}' 이(가) routes.toml에 없습니다. 등록된 노선: {known}")
        return self.routes[route_id]

    def airlines_for(self, route_id: str) -> list[dict]:
        return [a for a in self.airlines if route_id in a.get("routes", [])]

    def retention(self, key: str):
        return self.settings["retention"][key]


def _load_toml(path: Path) -> dict:
    with path.open("rb") as f:
        return tomllib.load(f)


def load(config_dir: Path | None = None) -> Config:
    config_dir = config_dir or ROOT / "config"
    routes_raw = _load_toml(config_dir / "routes.toml").get("route", [])
    known = set(Route.__dataclass_fields__)
    routes = {}
    for r in routes_raw:
        unknown = set(r) - known
        if unknown:
            # 設定キーの誤字を黙って無視しない
            raise ValueError(f"routes.toml 의 '{r.get('id')}' 에 알 수 없는 키: {sorted(unknown)}")
        route = Route(**r)
        if route.trip not in ("round", "one-way"):
            raise ValueError(f"trip 은 'round' 또는 'one-way' 여야 합니다: {route.id}")
        routes[route.id] = route
    airlines = _load_toml(config_dir / "airlines.toml").get("airline", [])
    settings = _load_toml(config_dir / "settings.toml")
    return Config(routes=routes, airlines=airlines, settings=settings)
