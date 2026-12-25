"""Free, keyless Open-Meteo real-time weather adapter with in-memory TTL cache."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass

from app.shared.util import utc_now


# WMO Weather interpretation codes indicating precipitation / storm
RAINY_WMO_CODES = frozenset({
    51, 53, 55, 56, 57,
    61, 63, 65, 66, 67,
    71, 73, 75, 77,
    80, 81, 82, 85, 86,
    95, 96, 99,
})

WMO_LABELS: dict[int, str] = {
    0: "晴朗",
    1: "大部晴朗",
    2: "多云",
    3: "阴天",
    45: "有雾",
    48: "冻雾",
    51: "毛毛雨",
    53: "小雨",
    55: "中雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    80: "阵雨",
    81: "中阵雨",
    82: "强阵雨",
    95: "雷阵雨",
    96: "雷阵雨伴冰雹",
    99: "强雷阵雨",
}


@dataclass(frozen=True)
class WeatherSnapshot:
    city: str
    temperature_c: float
    weather_code: int
    condition: str
    is_rainy: bool
    is_extreme_heat: bool
    fetched_at: str
    source: str = "open-meteo"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> "WeatherSnapshot | None":
        if not isinstance(data, dict) or "weather_code" not in data:
            return None
        try:
            code = int(data["weather_code"])
            temp = float(data.get("temperature_c", 22.0))
            return cls(
                city=str(data.get("city") or ""),
                temperature_c=temp,
                weather_code=code,
                condition=str(data.get("condition") or WMO_LABELS.get(code, "多云")),
                is_rainy=bool(data.get("is_rainy", code in RAINY_WMO_CODES)),
                is_extreme_heat=bool(data.get("is_extreme_heat", temp >= 34.0)),
                fetched_at=str(data.get("fetched_at") or utc_now()),
                source=str(data.get("source") or "open-meteo"),
            )
        except (TypeError, ValueError):
            return None


class WeatherClient:
    """Fetches lightweight current weather from Open-Meteo; degrades cleanly to None offline."""

    _cache: dict[tuple[float, float], tuple[float, WeatherSnapshot]] = {}

    def __init__(self, ttl_sec: int = 1800, timeout_sec: float = 3.5):
        self.ttl_sec = ttl_sec
        self.timeout_sec = timeout_sec

    @staticmethod
    def default_location() -> tuple[str, float, float]:
        city = os.environ.get("NUTRIPULSE_DEFAULT_CITY", "深圳").strip() or "深圳"
        try:
            lat = float(os.environ.get("NUTRIPULSE_DEFAULT_LAT", "22.70"))
            lon = float(os.environ.get("NUTRIPULSE_DEFAULT_LON", "114.40"))
        except ValueError:
            lat, lon = 22.70, 114.40
        return city, lat, lon

    def current(
        self,
        lat: float | None = None,
        lon: float | None = None,
        city: str | None = None,
    ) -> WeatherSnapshot | None:
        if os.environ.get("NUTRIPULSE_WEATHER_DISABLED", "").strip() in ("1", "true", "yes"):
            return None
        def_city, def_lat, def_lon = self.default_location()
        use_lat = round(def_lat if lat is None else float(lat), 2)
        use_lon = round(def_lon if lon is None else float(lon), 2)
        use_city = (city or def_city).strip() or def_city
        key = (use_lat, use_lon)
        now_mono = time.monotonic()
        cached = self._cache.get(key)
        if cached and now_mono - cached[0] < self.ttl_sec:
            return cached[1]

        url = (
            f"https://api.open-meteo.com/v1/forecast"
            f"?latitude={use_lat}&longitude={use_lon}"
            f"&current=temperature_2m,weather_code&timezone=auto"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "NutriPulse/2.0"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            cur = data.get("current") or {}
            code = int(cur.get("weather_code", 0))
            temp = round(float(cur.get("temperature_2m", 22.0)), 1)
            snap = WeatherSnapshot(
                city=use_city,
                temperature_c=temp,
                weather_code=code,
                condition=WMO_LABELS.get(code, "阴/多云"),
                is_rainy=code in RAINY_WMO_CODES,
                is_extreme_heat=temp >= 34.0,
                fetched_at=utc_now(),
            )
            self._cache[key] = (now_mono, snap)
            return snap
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError, OSError):
            return None
