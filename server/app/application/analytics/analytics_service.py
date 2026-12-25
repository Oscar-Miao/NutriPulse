"""统计分析与诊断服务门面：封装日/周期统计、趋势与周期诊断用例。"""
from __future__ import annotations

from app.application.analytics import report as _report
from app.application.analytics import service as _analytics


class AnalyticsService:
    def day_summary(self, day: str) -> dict:
        return _analytics.day_summary(day)

    def energy_series(self, start: str, end: str, granularity: str = "day") -> dict:
        return _analytics.energy_series(start, end, granularity)

    def macro_summary(self, start: str, end: str) -> dict:
        return _analytics.macro_summary(start, end)

    def habit_summary(self, start: str, end: str) -> dict:
        return _analytics.habit_summary(start, end)

    def generate_diagnosis(self, start: str, end: str) -> dict:
        return _analytics.generate_diagnosis(start, end)

    def build_pdf_report(self, data: dict) -> bytes:
        return _report.build_report(data)
