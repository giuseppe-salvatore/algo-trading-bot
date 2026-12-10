"""Decimal inputs for trade calculations and numeric report output."""

import json
from decimal import Decimal
from typing import Any


def as_decimal(value: str | int | float | Decimal) -> Decimal:
    """Read a quantity or price without importing binary float rounding."""
    return Decimal(str(value))


def report_numbers(value: Any) -> Any:
    """Keep the existing numeric output types at the report boundary."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {key: report_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [report_numbers(item) for item in value]
    return value


def load_trade_events(path: str) -> list[dict[str, Any]]:
    """Read numeric as well as string trade fields at their original precision."""
    with open(path) as file:
        return json.load(file, parse_float=Decimal)
