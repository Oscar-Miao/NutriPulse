"""External context providers (e.g., real-time weather via Open-Meteo)."""
from app.infrastructure.context.weather import WeatherClient, WeatherSnapshot

__all__ = ["WeatherClient", "WeatherSnapshot"]
