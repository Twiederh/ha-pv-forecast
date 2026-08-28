"""A small, dependency-free regression model mapping forecast sun hours to
expected PV generation (kWh), calibrated per system from its own history.

Why not just "kWh per sun hour" as a flat ratio? Because that ratio is
strongly seasonal: the same number of sunshine hours yields very different
energy in December (low sun angle, short days) vs. June (high sun angle,
long days), and differently again depending on a given roof's tilt and
orientation. Generic irradiance-model services such as forecast.solar have
to guess panel orientation/shading/soiling from a handful of config values;
this model instead learns the real relationship directly from years of
*actual* measured output for this exact system, bucketed by calendar month
so the seasonal sun-angle effect is captured automatically.

For each calendar month we fit a simple ordinary-least-squares line

    kWh = intercept + slope * sun_hours

from all historical (sun_hours, kWh) pairs recorded in that month across
every available year. If a month doesn't have enough samples yet (e.g. the
system is newer than a year, or PVOutput history only reaches back a
little way), neighbouring months are folded in until there are enough
points, falling back to the full dataset as a last resort.
"""
from __future__ import annotations

from dataclasses import dataclass

from .const import MIN_SAMPLES_PER_BUCKET


@dataclass
class Sample:
    """One historical (sun_hours, kWh) data point for a given month."""

    month: int  # 1-12
    sun_hours: float
    kwh: float


@dataclass
class MonthModel:
    """A fitted regression for predicting kWh from sun hours."""

    intercept: float
    slope: float
    sample_size: int
    months_used: tuple[int, ...]

    def predict(self, sun_hours: float) -> float:
        value = self.intercept + self.slope * sun_hours
        return max(0.0, value)


def _months_by_distance(target_month: int) -> list[int]:
    """Calendar months ordered by circular distance from ``target_month``,
    e.g. for target 1 (January): [1, 12, 2, 11, 3, ...].
    """
    months = list(range(1, 13))

    def distance(m: int) -> int:
        diff = abs(m - target_month)
        return min(diff, 12 - diff)

    return sorted(months, key=distance)


def fit_month_model(samples: list[Sample], target_month: int) -> MonthModel | None:
    """Fit a regression for ``target_month``, widening to neighbouring
    months if there aren't enough samples yet. Returns None if there is no
    usable data at all.
    """
    if not samples:
        return None

    months_by_distance = _months_by_distance(target_month)
    selected: list[Sample] = []
    months_used: list[int] = []

    for month in months_by_distance:
        months_used.append(month)
        selected.extend(s for s in samples if s.month == month)
        if len(selected) >= MIN_SAMPLES_PER_BUCKET:
            break

    if not selected:
        return None

    intercept, slope = _ordinary_least_squares(
        [s.sun_hours for s in selected], [s.kwh for s in selected]
    )
    return MonthModel(
        intercept=intercept,
        slope=slope,
        sample_size=len(selected),
        months_used=tuple(sorted(months_used)),
    )


def _ordinary_least_squares(xs: list[float], ys: list[float]) -> tuple[float, float]:
    """Fit y = intercept + slope * x by ordinary least squares.

    Falls back to a simple average-ratio model (forced through the origin)
    if there's only one distinct x value, since a proper line can't be
    fitted through a single vertical slice of data.
    """
    n = len(xs)
    if n == 1:
        x, y = xs[0], ys[0]
        slope = (y / x) if x > 0 else 0.0
        return 0.0, slope

    sum_x = sum(xs)
    sum_y = sum(ys)
    sum_xy = sum(x * y for x, y in zip(xs, ys))
    sum_x2 = sum(x * x for x in xs)

    denominator = n * sum_x2 - sum_x * sum_x
    if abs(denominator) < 1e-9:
        # All x values identical (e.g. every sample has the same sun
        # hours) - fall back to average ratio through the origin.
        avg_x = sum_x / n
        avg_y = sum_y / n
        slope = (avg_y / avg_x) if avg_x > 0 else 0.0
        return 0.0, slope

    slope = (n * sum_xy - sum_x * sum_y) / denominator
    intercept = (sum_y - slope * sum_x) / n
    return intercept, slope
