"""Settings: defaults live here, config/settings.yaml overrides them."""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from datetime import time
from pathlib import Path

import yaml

from . import GeofenceError

DAY_RULES = ("first_in", "any")


@dataclass(frozen=True)
class Calibration:
    window_m: float = 300
    min_punches: int = 10
    min_employees: int = 2
    min_punches_single_employee: int = 15
    min_shift_m: float = 50


@dataclass(frozen=True)
class Discovery:
    eps_m: float = 150
    min_samples: int = 5
    in_window: tuple[str, str] = ("07:00", "12:00")
    top_n: int = 3


@dataclass(frozen=True)
class ExceptionRules:
    unlisted_min_punches: int = 3


@dataclass(frozen=True)
class Settings:
    radius_m: float = 500
    review_band_m: float = 500
    day_rule: str = "first_in"
    # Punches before this time of day belong to the previous working day, so a
    # clock-out just after midnight closes that shift instead of starting a new day.
    day_start: str = "04:00"
    ganit_counts_as_present: bool = False
    # Rows of Details with this Category are the client-deployed employees.
    client_category: str = "Client Office"
    calibration: Calibration = field(default_factory=Calibration)
    discovery: Discovery = field(default_factory=Discovery)
    exceptions: ExceptionRules = field(default_factory=ExceptionRules)


_SECTIONS = {"calibration": Calibration, "discovery": Discovery, "exceptions": ExceptionRules}


def parse_hhmm(value: object, key: str) -> time:
    """Read a quoted "HH:MM" setting. Unquoted, YAML turns 07:00 into the number 420."""
    if isinstance(value, str):
        hours, sep, minutes = value.strip().partition(":")
        if sep and hours.isdigit() and minutes.isdigit() and int(hours) < 24 and int(minutes) < 60:
            return time(int(hours), int(minutes))
    raise GeofenceError(f'settings: {key} must be a time in quotes, like "07:00". Found: {value!r}.')


def _check_keys(raw: dict, cls: type, where: str) -> None:
    known = [f.name for f in fields(cls)]
    unknown = sorted(str(k) for k in raw if k not in known)
    if unknown:
        raise GeofenceError(
            f"settings: unknown key(s) {where}: {', '.join(unknown)}. Known keys: {', '.join(known)}."
        )


def _positive(value: object, key: str, *, allow_zero: bool = False, whole: bool = False) -> None:
    is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if whole and not isinstance(value, int):
        is_number = False
    if not is_number or value < 0 or (value == 0 and not allow_zero):
        kind = "a whole number" if whole else "a number"
        bound = "0 or more" if allow_zero else "above 0"
        raise GeofenceError(f"settings: {key} must be {kind} {bound}. Found: {value!r}.")


def _validate(s: Settings) -> None:
    _positive(s.radius_m, "radius_m")
    _positive(s.review_band_m, "review_band_m", allow_zero=True)
    if s.day_rule not in DAY_RULES:
        raise GeofenceError(f"settings: day_rule must be one of {', '.join(DAY_RULES)}. Found: {s.day_rule!r}.")
    parse_hhmm(s.day_start, "day_start")
    if not isinstance(s.ganit_counts_as_present, bool):
        raise GeofenceError("settings: ganit_counts_as_present must be true or false.")
    if not isinstance(s.client_category, str) or not s.client_category.strip():
        raise GeofenceError("settings: client_category must be the Category text used in Details.")

    c = s.calibration
    _positive(c.window_m, "calibration.window_m")
    _positive(c.min_punches, "calibration.min_punches", whole=True)
    _positive(c.min_employees, "calibration.min_employees", whole=True)
    _positive(c.min_punches_single_employee, "calibration.min_punches_single_employee", whole=True)
    _positive(c.min_shift_m, "calibration.min_shift_m", allow_zero=True)

    d = s.discovery
    _positive(d.eps_m, "discovery.eps_m")
    _positive(d.min_samples, "discovery.min_samples", whole=True)
    _positive(d.top_n, "discovery.top_n", whole=True)
    if len(d.in_window) != 2:
        raise GeofenceError('settings: discovery.in_window must be two times, like ["07:00", "12:00"].')
    start, end = (parse_hhmm(v, "discovery.in_window") for v in d.in_window)
    if start >= end:
        raise GeofenceError("settings: discovery.in_window must start before it ends.")

    _positive(s.exceptions.unlisted_min_punches, "exceptions.unlisted_min_punches", whole=True)


def settings_from_dict(raw: dict | None) -> Settings:
    raw = dict(raw or {})
    _check_keys(raw, Settings, "at the top level")
    values: dict = {}
    for key, value in raw.items():
        if key in _SECTIONS:
            cls = _SECTIONS[key]
            if not isinstance(value, dict):
                raise GeofenceError(f"settings: {key} must be a block of 'name: value' lines.")
            _check_keys(value, cls, f"under {key}")
            section = dict(value)
            if key == "discovery" and isinstance(section.get("in_window"), list):
                section["in_window"] = tuple(section["in_window"])
            values[key] = cls(**section)
        else:
            values[key] = value
    settings = Settings(**values)
    _validate(settings)
    return settings


def load_settings(path: str | Path) -> Settings:
    path = Path(path)
    if not path.is_file():
        raise GeofenceError(f"settings file not found: {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise GeofenceError(f"settings: {path.name} is not valid YAML ({exc}).") from exc
    if raw is not None and not isinstance(raw, dict):
        raise GeofenceError(f"settings: {path.name} must contain 'name: value' lines.")
    return settings_from_dict(raw)


def describe(s: Settings) -> list[tuple[str, str]]:
    """Flat (name, value) pairs for the report's Run info sheet."""
    pairs: list[tuple[str, str]] = []
    for f in fields(s):
        value = getattr(s, f.name)
        if f.name in _SECTIONS:
            for sub in fields(value):
                sub_value = getattr(value, sub.name)
                if isinstance(sub_value, tuple):
                    sub_value = " to ".join(sub_value)
                pairs.append((f"{f.name}.{sub.name}", str(sub_value)))
        else:
            pairs.append((f.name, str(value)))
    return pairs
