#!/usr/bin/env python3
"""
Script to generate UK Financial Year capital gains reports across all symbols.
Processes all events from day 0 to maintain accurate cost basis, but only counts
profits from events within the specified UK FY period (April 6 to April 5).

Uses the same Average Cost Basis method as balance_tracker.py for consistency.
"""

import argparse
import csv
import json
import os
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

# Import functions from balance_tracker and analyze_events
from analyze_events import analyze_events
from balance_tracker import (
    apply_splits,
    format_currency,
    format_datetime,
    format_number,
    load_name_changes,
    load_splits,
    resolve_symbol,
)
from decimal_utils import as_decimal, report_numbers
from fx_utils import GBPConversionInfo, get_gbp_conversion_info

try:
    # Preferred: provided by the installed exchange-rate package
    from exchange_rate_config import get_default_provider
except ImportError:  # pragma: no cover - fallback to direct src path
    project_root_for_fx = Path(__file__).parent.parent.parent.parent
    fx_src_path = project_root_for_fx / "packages" / "exchange_rate" / "src"
    if str(fx_src_path) not in sys.path:
        sys.path.insert(0, str(fx_src_path))
    from exchange_rate_config import get_default_provider


@dataclass
class TaxableEventGBP:
    """Represents a single taxable event with original and GBP values."""

    symbol: str
    transaction_time: str
    profit_original: float
    profit_gbp: float
    fx: GBPConversionInfo | None


def parse_fy_date_range(fy_string: str) -> tuple[datetime, datetime]:
    """
    Parse UK Financial Year string and return date range.

    Args:
        fy_string: UK FY format "YYYY-YY" (e.g., "2025-26")

    Returns:
        Tuple of (start_date, end_date) where:
        - start_date: April 6, YYYY at 00:00:00
        - end_date: April 5, YYYY+1 at 23:59:59.999999

    Raises:
        ValueError: If fy_string format is invalid
    """
    # Parse format: "YYYY-YY" (e.g., "2025-26")
    if "-" not in fy_string:
        raise ValueError(
            f"Invalid FY format: {fy_string}. Expected format: YYYY-YY (e.g., 2025-26)"
        )

    parts = fy_string.split("-")
    if len(parts) != 2:
        raise ValueError(
            f"Invalid FY format: {fy_string}. Expected format: YYYY-YY (e.g., 2025-26)"
        )

    try:
        start_year = int(parts[0])
        end_year_short = int(parts[1])

        # Validate that end_year_short is start_year + 1 (last two digits)
        expected_end_year_short = (start_year + 1) % 100
        if end_year_short != expected_end_year_short:
            raise ValueError(
                f"Invalid FY format: {fy_string}. End year {end_year_short:02d} "
                f"does not match start year {start_year} (expected {(start_year + 1) % 100:02d})"
            )

        # UK FY: April 6, YYYY to April 5, YYYY+1
        # Make timezone-aware (UTC) to match transaction times
        start_date = datetime(start_year, 4, 6, 0, 0, 0, tzinfo=UTC)
        end_date = datetime(start_year + 1, 4, 5, 23, 59, 59, 999999, tzinfo=UTC)

        return start_date, end_date

    except ValueError as e:
        if "Invalid FY format" in str(e):
            raise
        raise ValueError(f"Invalid FY format: {fy_string}. {e}") from e


def is_event_in_fy_range(
    transaction_time: str, fy_start: datetime | None, fy_end: datetime | None
) -> bool:
    """
    Check if transaction date falls within FY range.

    Args:
        transaction_time: ISO timestamp string (e.g., "2020-07-07T13:33:15.023Z")
        fy_start: FY start date (datetime) or None for all-time analysis
        fy_end: FY end date (datetime) or None for all-time analysis

    Returns:
        True if transaction date is within FY range (or always True for all-time),
        False otherwise
    """
    # If no date range specified, include all events (all-time analysis)
    if fy_start is None or fy_end is None:
        return True

    try:
        # Parse ISO timestamp (will be timezone-aware)
        dt = datetime.fromisoformat(transaction_time.replace("Z", "+00:00"))
        # Compare dates (both should be timezone-aware now)
        return fy_start <= dt <= fy_end
    except (ValueError, AttributeError):
        return False


def calculate_fy_gains_per_symbol(
    fy_start: datetime | None,
    fy_end: datetime | None,
    input_file: str,
    splits_file: str | None = None,
    name_changes_file: str | None = None,
    fx_provider: str | None = None,
    base_currency: str = "USD",
) -> tuple[
    dict[str, float],
    dict[str, float],
    list[TaxableEventGBP],
    dict[str, Any],
    list[dict[str, Any]],
]:
    """
    Calculate capital gains per symbol for the specified UK Financial Year.

    Processes ALL events from day 0 to maintain accurate cost basis, but only
    counts profits from taxable events that occur within the FY date range.

    Args:
        fy_start: FY start date (datetime)
        fy_end: FY end date (datetime)
        input_file: Path to analyzed events JSON file
        splits_file: Optional path to splits.json file
        name_changes_file: Optional path to name_changes.json file

    Returns:
        Tuple of (gains_by_symbol, gains_by_symbol_gbp, taxable_events_gbp,
                  fx_metadata, taxable_events_detailed).
        taxable_events_detailed is a list of dicts with full row data per disposal.
    """
    # Check if input file exists
    input_path = Path(input_file)
    if not input_path.exists():
        error_msg = f"Error: Input file not found: {input_file}\n"
        error_msg += "Please run the analyzer first to generate the analyzed events file.\n"
        raise FileNotFoundError(error_msg)

    # Load analyzed events (ALL events, not filtered by date)
    print(f"Loading and analyzing events from {input_file}...")
    all_events = analyze_events(input_file)

    if not all_events:
        print("No events found")
        return {}

    # Set up file paths
    if name_changes_file is None:
        name_changes_file = str(input_path.parent / "name_changes.json")

    if splits_file is None:
        splits_file = str(input_path.parent / "splits.json")

    # Load name changes and splits
    name_changes_mapping = load_name_changes(name_changes_file)
    splits_by_symbol = load_splits(splits_file)
    if splits_by_symbol:
        print(f"Loaded splits for {len(splits_by_symbol)} symbols")

    # Normalize all symbols to their latest names
    symbol_to_latest: dict[str, str] = {}
    for event in all_events:
        symbol = event.get("symbol", "").upper()
        if symbol:
            latest_symbol, _, _ = resolve_symbol(symbol, name_changes_mapping)
            symbol_to_latest[symbol] = latest_symbol
            event["symbol"] = latest_symbol

    # Group events by normalized symbol
    events_by_symbol: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in all_events:
        symbol = event.get("symbol", "").upper()
        if symbol:
            events_by_symbol[symbol].append(event)

    # Sort events by transaction_time for each symbol
    for symbol in events_by_symbol:
        events_by_symbol[symbol].sort(key=lambda x: x.get("transaction_time", ""))

    print(f"Processing {len(events_by_symbol)} unique symbols...")

    # Track gains per symbol (only for FY period)
    gains_by_symbol: dict[str, Decimal] = defaultdict(Decimal)
    gains_by_symbol_gbp: dict[str, float] = defaultdict(float)
    taxable_events_gbp: list[TaxableEventGBP] = []
    taxable_events_detailed: list[dict[str, Any]] = []

    # FX statistics / metadata
    fx_metadata: dict[str, Any] = {
        "provider": fx_provider,
        "base_currency": base_currency,
        "target_currency": "GBP",
        "dates_used": set(),
        # Becomes False if ANY FX lookup fails for a taxable event.
        "all_rates_available": True,
        # Track which dates we failed to obtain a rate for.
        "missing_rate_dates": set(),
    }

    # Process each symbol
    for symbol, symbol_events in events_by_symbol.items():
        # Track position state for this symbol
        position = Decimal(0)
        cost_basis = Decimal(0)
        avg_cost = Decimal(0)
        last_processed_date: str | None = None
        # Buffer all event rows for this symbol; flush to taxable_events_detailed
        # if symbol has any FY activity (so report includes pre-FY cost-basis trail)
        symbol_event_rows: list[dict[str, Any]] = []
        symbol_has_fy_activity = False

        # Process ALL events chronologically (from day 0)
        for event in symbol_events:
            side = event.get("side", "").lower()
            qty = as_decimal(event.get("qty", 0))
            price = as_decimal(event.get("price", 0))
            transaction_time = event.get("transaction_time", "")

            # Extract date from transaction_time
            event_date = (
                transaction_time.split("T")[0] if "T" in transaction_time else transaction_time[:10]
            )

            # Apply any splits that occurred between last event and this event
            position, cost_basis, avg_cost, _ = apply_splits(
                position,
                cost_basis,
                avg_cost,
                symbol,
                event_date,
                splits_by_symbol,
                last_processed_date,
            )

            # Update last processed date
            last_processed_date = event_date

            # Track previous state (after split adjustments)
            prev_cost_basis = cost_basis

            # Initialize profit and row fields (set in branches; all events in FY get a row)
            profit = None
            is_taxable_event = False
            status = ""
            status_icon = ""
            profit_gbp_row: float | None = None
            fx_row: GBPConversionInfo | None = None

            # Normalize side
            if side in ["sell_short", "sell"]:
                side = "sell"

            # Check if this event is within FY range (for counting profits)
            in_fy_range = is_event_in_fy_range(transaction_time, fy_start, fy_end)

            # Process buy or sell
            if side == "buy":
                # Buying: handle covering shorts and creating long positions
                if position < 0:
                    # We have a short position - need to cover
                    short_qty = abs(position)
                    if qty <= short_qty:
                        # Covering part or all of the short (TAXABLE EVENT)
                        short_cost_basis_portion = (
                            (qty / short_qty) * abs(cost_basis) if cost_basis < 0 else 0
                        )
                        cover_cost = qty * price
                        profit = short_cost_basis_portion - cover_cost

                        cost_basis += cover_cost
                        position += qty

                        if position == 0:
                            cost_basis = 0
                            avg_cost = 0
                        else:
                            avg_cost = abs(cost_basis / position) if position != 0 else 0

                        is_taxable_event = True
                        status = "closed" if position == 0 else "updated"
                        status_icon = "🔴" if position == 0 else "🔄"

                    else:
                        # Covering short and creating long position
                        excess_qty = qty - short_qty

                        # Close short position (TAXABLE EVENT)
                        short_proceeds = abs(prev_cost_basis) if prev_cost_basis < 0 else 0
                        cover_cost = short_qty * price
                        short_profit = short_proceeds - cover_cost

                        if in_fy_range:
                            gains_by_symbol[symbol] += short_profit
                            # FX and detailed record for this disposal (close short)
                            fx_info_cover: GBPConversionInfo | None = None
                            profit_gbp_cover = 0.0
                            if fx_provider:
                                fx_info_cover = get_gbp_conversion_info(
                                    transaction_time=transaction_time,
                                    provider_name=fx_provider,
                                    from_currency=base_currency,
                                    to_currency="GBP",
                                )
                                if fx_info_cover:
                                    profit_gbp_cover = fx_info_cover.convert(float(short_profit))
                                    gains_by_symbol_gbp[symbol] += profit_gbp_cover
                                    fx_metadata["dates_used"].add(fx_info_cover.rate_date)
                                else:
                                    fx_metadata["all_rates_available"] = False
                                    fx_metadata["missing_rate_dates"].add(
                                        transaction_time.split("T")[0]
                                        if "T" in transaction_time
                                        else transaction_time[:10]
                                    )
                            taxable_events_gbp.append(
                                TaxableEventGBP(
                                    symbol=symbol,
                                    transaction_time=transaction_time,
                                    profit_original=float(short_profit),
                                    profit_gbp=profit_gbp_cover,
                                    fx=fx_info_cover,
                                )
                            )

                        # Set for single end-of-loop row (this event has one row)
                        if in_fy_range:
                            profit = short_profit
                            profit_gbp_row = profit_gbp_cover
                            fx_row = fx_info_cover
                        status = "closed"
                        status_icon = "🔴"

                        # Update state for closing short
                        cost_basis = excess_qty * price
                        position = excess_qty
                        avg_cost = price

                elif position == 0:
                    # Starting new long position (not taxable)
                    cost_basis = qty * price
                    avg_cost = price
                    position = qty
                    status = "opened"
                    status_icon = "🟢"
                else:
                    # Adding to existing long position (not taxable)
                    total_cost = cost_basis + (qty * price)
                    position += qty
                    cost_basis = total_cost
                    avg_cost = cost_basis / position if position > 0 else 0
                    status = "updated"
                    status_icon = "🔄"

            elif side == "sell":
                # Selling: handle reducing long positions and creating short positions
                if position > 0:
                    # We have a long position
                    if qty < position:
                        # Partial sale (TAXABLE EVENT)
                        sale_cost_basis = (qty / position) * cost_basis
                        sale_proceeds = qty * price
                        profit = sale_proceeds - sale_cost_basis

                        cost_basis -= sale_cost_basis
                        position -= qty
                        avg_cost = cost_basis / position if position > 0 else 0

                        is_taxable_event = True
                        status = "updated"
                        status_icon = "🔄"

                    elif qty == position:
                        # Full sale (TAXABLE EVENT)
                        sale_proceeds = qty * price
                        profit = sale_proceeds - cost_basis

                        cost_basis = 0
                        position = 0
                        avg_cost = 0

                        is_taxable_event = True
                        status = "closed"
                        status_icon = "🔴"

                    else:
                        # Selling more than position (creates short)
                        long_qty = position
                        excess_qty = qty - position

                        # Close long position (TAXABLE EVENT)
                        long_sale_proceeds = long_qty * price
                        long_profit = long_sale_proceeds - cost_basis

                        if in_fy_range:
                            gains_by_symbol[symbol] += long_profit
                            # FX and detailed record for this disposal (close long)
                            fx_info_sell: GBPConversionInfo | None = None
                            profit_gbp_sell = 0.0
                            if fx_provider:
                                fx_info_sell = get_gbp_conversion_info(
                                    transaction_time=transaction_time,
                                    provider_name=fx_provider,
                                    from_currency=base_currency,
                                    to_currency="GBP",
                                )
                                if fx_info_sell:
                                    profit_gbp_sell = fx_info_sell.convert(float(long_profit))
                                    gains_by_symbol_gbp[symbol] += profit_gbp_sell
                                    fx_metadata["dates_used"].add(fx_info_sell.rate_date)
                                else:
                                    fx_metadata["all_rates_available"] = False
                                    fx_metadata["missing_rate_dates"].add(
                                        transaction_time.split("T")[0]
                                        if "T" in transaction_time
                                        else transaction_time[:10]
                                    )
                            taxable_events_gbp.append(
                                TaxableEventGBP(
                                    symbol=symbol,
                                    transaction_time=transaction_time,
                                    profit_original=float(long_profit),
                                    profit_gbp=profit_gbp_sell,
                                    fx=fx_info_sell,
                                )
                            )

                        # Set for single end-of-loop row
                        # (this event = close long + open short; one row)
                        if in_fy_range:
                            profit = long_profit
                            profit_gbp_row = profit_gbp_sell
                            fx_row = fx_info_sell
                        status = "closed"
                        status_icon = "🔴"

                        # Open short position with excess
                        short_proceeds = excess_qty * price
                        cost_basis = -short_proceeds
                        position = -excess_qty
                        avg_cost = price

                elif position == 0:
                    # Selling without position (short sale, not taxable yet)
                    short_proceeds = qty * price
                    cost_basis = -short_proceeds
                    position = -qty
                    avg_cost = price
                    status = "opened"
                    status_icon = "🟢"
                else:
                    # We have a short position - increasing the short (not taxable)
                    additional_proceeds = qty * price
                    cost_basis -= additional_proceeds
                    position -= qty
                    avg_cost = abs(cost_basis / position) if position != 0 else 0
                    status = "updated"
                    status_icon = "🔄"

            # Count profit if this is a taxable event within FY range
            if is_taxable_event and profit is not None and in_fy_range:
                gains_by_symbol[symbol] += profit

                fx_info: GBPConversionInfo | None = None
                profit_gbp = 0.0
                if fx_provider:
                    fx_info = get_gbp_conversion_info(
                        transaction_time=transaction_time,
                        provider_name=fx_provider,
                        from_currency=base_currency,
                        to_currency="GBP",
                    )
                    if fx_info:
                        profit_gbp = fx_info.convert(float(profit))
                        gains_by_symbol_gbp[symbol] += profit_gbp
                        fx_metadata["dates_used"].add(fx_info.rate_date)
                    else:
                        # Mark that FX data is incomplete for this run
                        fx_metadata["all_rates_available"] = False
                        fx_metadata["missing_rate_dates"].add(
                            transaction_time.split("T")[0]
                            if "T" in transaction_time
                            else transaction_time[:10]
                        )

                taxable_events_gbp.append(
                    TaxableEventGBP(
                        symbol=symbol,
                        transaction_time=transaction_time,
                        profit_original=float(profit),
                        profit_gbp=profit_gbp,
                        fx=fx_info,
                    )
                )
                profit_gbp_row = profit_gbp
                fx_row = fx_info

            # Buffer one row per event (all operations); flush later if symbol has FY activity
            if in_fy_range:
                symbol_has_fy_activity = True
            event_cost_basis = qty * price
            symbol_event_rows.append(
                {
                    "symbol": symbol,
                    "transaction_time": transaction_time,
                    "side": side,
                    "qty": qty,
                    "price": price,
                    "event_cost_basis": event_cost_basis,
                    "profit": profit,
                    "profit_gbp": profit_gbp_row,
                    "fx": fx_row,
                    "status": status,
                    "position_after": position,
                    "avg_cost_after": avg_cost,
                    "status_icon": status_icon,
                }
            )

        # If symbol had any FY activity, add all its rows up to fy_end (pre-FY + in-FY)
        if symbol_has_fy_activity:
            if fy_end is None:
                taxable_events_detailed.extend(symbol_event_rows)
            else:
                for row in symbol_event_rows:
                    try:
                        dt = datetime.fromisoformat(row["transaction_time"].replace("Z", "+00:00"))
                    except (ValueError, AttributeError):
                        dt = None
                    if dt is None or dt <= fy_end:
                        taxable_events_detailed.append(row)

    # Convert sets to sorted lists for JSON-serialisable metadata
    fx_metadata["dates_used"] = sorted(fx_metadata["dates_used"])
    fx_metadata["missing_rate_dates"] = sorted(fx_metadata["missing_rate_dates"])

    return (
        report_numbers(dict(gains_by_symbol)),
        dict(gains_by_symbol_gbp),
        taxable_events_gbp,
        fx_metadata,
        report_numbers(taxable_events_detailed),
    )


def generate_text_report(
    fy_string: str | None,
    fy_start: datetime | None,
    fy_end: datetime | None,
    gains_by_symbol: dict[str, float],
    gains_by_symbol_gbp: dict[str, float] | None,
    fx_metadata: dict[str, Any] | None,
    output_file: str,
):
    """Generate human-readable text report."""
    output_path = Path(output_file)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Calculate totals
    total_profit = sum(gains_by_symbol.values())
    total_profit_gbp = sum(gains_by_symbol_gbp.values()) if gains_by_symbol_gbp else None
    gains_only = {s: p for s, p in gains_by_symbol.items() if p > 0}
    losses_only = {s: p for s, p in gains_by_symbol.items() if p <= 0}

    # Sort by profit (highest first)
    sorted_gains = sorted(gains_by_symbol.items(), key=lambda x: x[1], reverse=True)

    with open(output_file, "w") as f:
        # Header
        f.write("=" * 80 + "\n")
        if fy_string:
            f.write("UK Financial Year Capital Gains Report\n")
            f.write(
                f"Financial Year: {fy_string} "
                f"({fy_start.strftime('%B %d, %Y')} to {fy_end.strftime('%B %d, %Y')})\n"
            )
        else:
            f.write("All-Time Capital Gains Report\n")
            f.write("Period: All trading events from day 0\n")
        f.write("=" * 80 + "\n\n")

        # Summary
        f.write("Summary:\n")
        f.write("-" * 80 + "\n")
        f.write(f"Total Profit/Loss: {format_currency(total_profit)}\n")
        if total_profit_gbp is not None:
            f.write(f"Total Profit/Loss (GBP): £{total_profit_gbp:,.2f}\n")
        if fx_metadata and fx_metadata.get("provider"):
            provider = fx_metadata["provider"]
            base_ccy = fx_metadata.get("base_currency", "USD")
            f.write(
                f"FX Provider: {provider} (converting {base_ccy} to GBP using per-day spot rates)\n"
            )
            f.write(
                "Note: Missing FX data for the chosen provider is fetched on-demand "
                "and cached for future runs.\n"
            )
        f.write(f"Number of Symbols with Gains: {len(gains_only)}\n")
        f.write(f"Number of Symbols with Losses: {len(losses_only)}\n")
        f.write(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n")

        # Detailed table
        if sorted_gains:
            f.write("Gains by Symbol (sorted by profit, highest first):\n")
            f.write("-" * 80 + "\n")
            if gains_by_symbol_gbp:
                f.write(f"{'Symbol':<15} {'Profit/Loss':>20} {'Profit/Loss (GBP)':>20}\n")
            else:
                f.write(f"{'Symbol':<15} {'Profit/Loss':>20}\n")
            f.write("-" * 80 + "\n")

            for symbol, profit in sorted_gains:
                if gains_by_symbol_gbp:
                    profit_gbp = gains_by_symbol_gbp.get(symbol, 0.0)
                    f.write(
                        f"{symbol:<15} {format_currency(profit):>20} "
                        f"{'£' + format(profit_gbp, ',.2f'):>20}\n"
                    )
                else:
                    f.write(f"{symbol:<15} {format_currency(profit):>20}\n")

            f.write("-" * 80 + "\n\n")

        # Sections for gains and losses
        if gains_only:
            f.write("Symbols with Gains:\n")
            f.write("-" * 80 + "\n")
            sorted_gains_only = sorted(gains_only.items(), key=lambda x: x[1], reverse=True)
            for symbol, profit in sorted_gains_only:
                f.write(f"{symbol:<15} {format_currency(profit):>20}\n")
            f.write("\n")

        if losses_only:
            f.write("Symbols with Losses:\n")
            f.write("-" * 80 + "\n")
            sorted_losses_only = sorted(losses_only.items(), key=lambda x: x[1])
            for symbol, profit in sorted_losses_only:
                f.write(f"{symbol:<15} {format_currency(profit):>20}\n")
            f.write("\n")

    print(f"Text report written to {output_file}")


def generate_json_report(
    fy_string: str | None,
    fy_start: datetime | None,
    fy_end: datetime | None,
    gains_by_symbol: dict[str, float],
    gains_by_symbol_gbp: dict[str, float] | None,
    fx_metadata: dict[str, Any] | None,
    output_file: str,
):
    """Generate JSON report."""
    output_path = Path(output_file)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Sort by profit (highest first)
    sorted_gains = sorted(gains_by_symbol.items(), key=lambda x: x[1], reverse=True)

    total_profit = sum(gains_by_symbol.values())
    total_profit_gbp = sum(gains_by_symbol_gbp.values()) if gains_by_symbol_gbp else None

    report_data: dict[str, Any] = {
        "total_profit_loss": total_profit,
        "total_profit_loss_gbp": total_profit_gbp,
        "gains_by_symbol": [],
        "metadata": {
            "generated_at": datetime.now().isoformat(),
            "num_symbols": len(gains_by_symbol),
        },
    }

    for symbol, profit in sorted_gains:
        entry: dict[str, Any] = {"symbol": symbol, "profit_loss": profit}
        if gains_by_symbol_gbp:
            entry["profit_loss_gbp"] = gains_by_symbol_gbp.get(symbol, 0.0)
        report_data["gains_by_symbol"].append(entry)

    if fx_metadata:
        # Shallow copy and ensure JSON-serialisable types
        metadata_fx = {
            "provider": fx_metadata.get("provider"),
            "base_currency": fx_metadata.get("base_currency"),
            "target_currency": fx_metadata.get("target_currency"),
            "dates_used": fx_metadata.get("dates_used", []),
        }
        report_data.setdefault("fx_metadata", metadata_fx)

    if fy_string:
        report_data["financial_year"] = fy_string
        report_data["period"] = {
            "start_date": fy_start.isoformat(),
            "end_date": fy_end.isoformat(),
        }
    else:
        report_data["period"] = "all-time"

    with open(output_file, "w") as f:
        json.dump(report_data, f, indent=2)

    print(f"JSON report written to {output_file}")


def generate_csv_report(
    gains_by_symbol: dict[str, float],
    gains_by_symbol_gbp: dict[str, float] | None,
    output_file: str,
):
    """Generate CSV report."""
    output_path = Path(output_file)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Sort by profit (highest first)
    sorted_gains = sorted(gains_by_symbol.items(), key=lambda x: x[1], reverse=True)

    with open(output_file, "w", newline="") as f:
        writer = csv.writer(f)
        if gains_by_symbol_gbp:
            writer.writerow(["Symbol", "Profit/Loss", "Profit/Loss (GBP)"])
        else:
            writer.writerow(["Symbol", "Profit/Loss"])

        for symbol, profit in sorted_gains:
            if gains_by_symbol_gbp:
                writer.writerow([symbol, profit, gains_by_symbol_gbp.get(symbol, 0.0)])
            else:
                writer.writerow([symbol, profit])

    print(f"CSV report written to {output_file}")


def generate_disposals_report(
    fy_string: str,
    fy_start: datetime,
    fy_end: datetime,
    taxable_events_detailed: list[dict[str, Any]],
    fx_metadata: dict[str, Any],
    output_file: str,
) -> None:
    """
    Generate a chronological report of all operations in FY (buys, sells, shorts)
    with accumulated gains on disposals, in the same table format as balance_tracker.
    """
    output_path = Path(output_file)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Sort by transaction_time for global chronological order
    sorted_events = sorted(
        taxable_events_detailed,
        key=lambda e: e.get("transaction_time", ""),
    )

    # Totals and disposals count only FY events (pre-FY rows are for cost-basis trail)
    total_profit_usd = sum(
        e.get("profit", 0) or 0
        for e in sorted_events
        if is_event_in_fy_range(e.get("transaction_time", ""), fy_start, fy_end)
    )
    total_profit_gbp = sum(
        e.get("profit_gbp", 0.0) or 0.0
        for e in sorted_events
        if is_event_in_fy_range(e.get("transaction_time", ""), fy_start, fy_end)
    )
    num_disposals_fy = sum(
        1
        for e in sorted_events
        if e.get("profit") is not None
        and is_event_in_fy_range(e.get("transaction_time", ""), fy_start, fy_end)
    )

    with open(output_file, "w") as f:
        f.write("=" * 80 + "\n")
        f.write(
            f"UK FY {fy_string} Capital Gains – All Operations (Chronological)\n"
            f"Period: {fy_start.strftime('%B %d, %Y')} to {fy_end.strftime('%B %d, %Y')}\n"
        )
        f.write("=" * 80 + "\n\n")
        if fx_metadata.get("provider"):
            f.write(
                f"FX Provider: {fx_metadata['provider']} "
                f"(converting {fx_metadata.get('base_currency', 'USD')} "
                f"to {fx_metadata.get('target_currency', 'GBP')} "
                "using per-day spot rates)\n"
            )
        f.write(f"Total Operations: {len(sorted_events)} (Disposals: {num_disposals_fy})\n")
        f.write(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n")

        # Table header (same column layout as balance_tracker GBP report)
        header_gbp = (
            f"{'Date/Time':<20} {'Symbol':<10} {'Side':<10} {'Qty':<12} {'Price':<12} "
            f"{'Cost Basis (USD)':<18} {'Cost Basis (GBP)':<18} "
            f"{'Status/Icon':<12} {'Type':<6} {'Position':<12} "
            f"{'Avg Cost':<12} {'Profit (USD)':<15} {'Profit (GBP)':<15} "
            f"{'Acc. Gains (USD)':<18} {'Acc. Gains (GBP)':<18} "
            f"{'FX Rate (USD→GBP)':<18}\n"
        )
        table_width = len(header_gbp.rstrip("\n"))
        f.write("-" * table_width + "\n")
        f.write(header_gbp)
        f.write("-" * table_width + "\n")

        running_accum_usd = 0.0
        running_accum_gbp = 0.0

        for pe in sorted_events:
            date_time = format_datetime(pe["transaction_time"])
            symbol = pe["symbol"]
            side = pe["side"].upper()
            qty = pe["qty"]
            price = pe["price"]
            event_cost_basis = pe.get("event_cost_basis", pe["qty"] * pe["price"])
            profit = pe.get("profit")
            profit_gbp_val = pe.get("profit_gbp")
            fx_info = pe.get("fx")
            status = pe.get("status", "")
            status_icon = pe.get("status_icon", "")
            position_after = pe.get("position_after", 0)
            avg_cost_after = pe.get("avg_cost_after", 0)

            qty_str = format_number(qty)
            price_str = format_currency(price)
            cost_basis_usd_str = format_currency(event_cost_basis)
            position_str = format_number(position_after) if position_after != 0 else "0"
            avg_cost_str = format_currency(avg_cost_after) if avg_cost_after != 0 else "-"

            if position_after > 0:
                position_type = "LONG"
            elif position_after < 0:
                position_type = "SHORT"
            else:
                position_type = "-"

            profit_str = format_currency(profit) if profit is not None else "-"
            if profit_gbp_val is not None:
                profit_gbp_str = f"£{profit_gbp_val:,.2f}"
            else:
                profit_gbp_str = "-"

            # Acc. Gains only increase for FY disposals (pre-FY rows are for cost-basis trail)
            pe_in_fy = is_event_in_fy_range(pe.get("transaction_time", ""), fy_start, fy_end)
            if profit is not None and pe_in_fy:
                running_accum_usd += profit
            accumulated_gains_usd_str = format_currency(running_accum_usd)
            if profit_gbp_val is not None and pe_in_fy:
                running_accum_gbp += profit_gbp_val
            accumulated_gains_gbp_str = f"£{running_accum_gbp:,.2f}"

            if fx_info is not None and hasattr(fx_info, "convert"):
                cost_basis_gbp = fx_info.convert(float(event_cost_basis))
                cost_basis_gbp_str = f"£{cost_basis_gbp:,.2f}"
            else:
                cost_basis_gbp_str = "-"
            rate_val = getattr(fx_info, "rate", None) if fx_info else None
            rate_str = f"{rate_val:.6f}" if rate_val is not None else "-"

            row = (
                f"{date_time:<20} {symbol:<10} {side:<10} {qty_str:<12} {price_str:<12} "
                f"{cost_basis_usd_str:<18} {cost_basis_gbp_str:<18} "
                f"{status_icon} {status:<9} {position_type:<6} "
                f"{position_str:<12} {avg_cost_str:<12} {profit_str:<15} "
                f"{profit_gbp_str:<15} {accumulated_gains_usd_str:<18} "
                f"{accumulated_gains_gbp_str:<18} {rate_str:<18}\n"
            )
            f.write(row)

        f.write("-" * table_width + "\n\n")
        f.write("Summary:\n")
        f.write("-" * 80 + "\n")
        f.write(f"Total Profit/Loss (USD): {format_currency(total_profit_usd)}\n")
        f.write(f"Total Profit/Loss (GBP): £{total_profit_gbp:,.2f}\n")
        f.write(f"Total Operations: {len(sorted_events)} (Disposals: {num_disposals_fy})\n")
        f.write("-" * 80 + "\n")

    # Printable version (same content, fewer columns for printing)
    printable_path = Path(output_file)
    printable_file = printable_path.parent / (
        printable_path.stem + "_printable" + printable_path.suffix
    )
    with open(printable_file, "w") as f:
        f.write("=" * 80 + "\n")
        f.write(
            f"UK FY {fy_string} Capital Gains – All Operations (Chronological)\n"
            f"Period: {fy_start.strftime('%B %d, %Y')} to {fy_end.strftime('%B %d, %Y')}\n"
        )
        f.write("=" * 80 + "\n\n")
        if fx_metadata.get("provider"):
            f.write(
                f"FX Provider: {fx_metadata['provider']} "
                f"(converting {fx_metadata.get('base_currency', 'USD')} "
                f"to {fx_metadata.get('target_currency', 'GBP')} "
                "using per-day spot rates)\n"
            )
        f.write(f"Total Operations: {len(sorted_events)} (Disposals: {num_disposals_fy})\n")
        f.write(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n")

        header_printable = (
            f"{'Date/Time':<20} {'Symbol':<10} {'Side':<10} {'Qty':<12} {'Price':<12} "
            f"{'Cost Basis (USD)':<18} {'Cost Basis (GBP)':<18} "
            f"{'Avg Cost':<12} {'Profit (USD)':<15} {'Profit (GBP)':<15} "
            f"{'Acc. Gains (USD)':<18} {'Acc. Gains (GBP)':<18} "
            f"{'FX Rate (USD→GBP)':<18}\n"
        )
        table_width_printable = len(header_printable.rstrip("\n"))
        f.write("-" * table_width_printable + "\n")
        f.write(header_printable)
        f.write("-" * table_width_printable + "\n")

        running_accum_usd_p = 0.0
        running_accum_gbp_p = 0.0
        for pe in sorted_events:
            date_time = format_datetime(pe["transaction_time"])
            symbol = pe["symbol"]
            side = pe["side"].upper()
            qty = pe["qty"]
            price = pe["price"]
            event_cost_basis = pe.get("event_cost_basis", pe["qty"] * pe["price"])
            profit = pe.get("profit")
            profit_gbp_val = pe.get("profit_gbp")
            fx_info = pe.get("fx")
            avg_cost_after = pe.get("avg_cost_after", 0)

            qty_str = format_number(qty)
            price_str = format_currency(price)
            cost_basis_usd_str = format_currency(event_cost_basis)
            avg_cost_str = format_currency(avg_cost_after) if avg_cost_after != 0 else "-"
            profit_str = format_currency(profit) if profit is not None else "-"
            if profit_gbp_val is not None:
                profit_gbp_str = f"£{profit_gbp_val:,.2f}"
            else:
                profit_gbp_str = "-"
            pe_in_fy = is_event_in_fy_range(pe.get("transaction_time", ""), fy_start, fy_end)
            if profit is not None and pe_in_fy:
                running_accum_usd_p += profit
            accumulated_gains_usd_str = format_currency(running_accum_usd_p)
            if profit_gbp_val is not None and pe_in_fy:
                running_accum_gbp_p += profit_gbp_val
            accumulated_gains_gbp_str = f"£{running_accum_gbp_p:,.2f}"
            if fx_info is not None and hasattr(fx_info, "convert"):
                cost_basis_gbp = fx_info.convert(float(event_cost_basis))
                cost_basis_gbp_str = f"£{cost_basis_gbp:,.2f}"
            else:
                cost_basis_gbp_str = "-"
            rate_val = getattr(fx_info, "rate", None) if fx_info else None
            rate_str = f"{rate_val:.6f}" if rate_val is not None else "-"
            row_printable = (
                f"{date_time:<20} {symbol:<10} {side:<10} {qty_str:<12} {price_str:<12} "
                f"{cost_basis_usd_str:<18} {cost_basis_gbp_str:<18} "
                f"{avg_cost_str:<12} {profit_str:<15} {profit_gbp_str:<15} "
                f"{accumulated_gains_usd_str:<18} {accumulated_gains_gbp_str:<18} "
                f"{rate_str:<18}\n"
            )
            f.write(row_printable)

        f.write("-" * table_width_printable + "\n\n")
        f.write("Summary:\n")
        f.write("-" * 80 + "\n")
        f.write(f"Total Profit/Loss (USD): {format_currency(total_profit_usd)}\n")
        f.write(f"Total Profit/Loss (GBP): £{total_profit_gbp:,.2f}\n")
        f.write(f"Total Operations: {len(sorted_events)} (Disposals: {num_disposals_fy})\n")
        f.write("-" * 80 + "\n")

    print(f"All-operations report written to {output_file}")
    print(f"Printable report (narrower) written to {printable_file}")


def main():
    """Main function."""
    parser = argparse.ArgumentParser(
        description="Generate UK Financial Year or all-time capital gains report across all symbols"
    )
    parser.add_argument(
        "fy",
        type=str,
        nargs="?",
        default=None,
        help=(
            'UK Financial Year (e.g., "2025-26" for April 6, 2025 to April 5, 2026). '
            "If omitted, performs all-time analysis."
        ),
    )
    parser.add_argument(
        "--input",
        "-i",
        type=str,
        help="Path to input analyzed events JSON file (overrides default)",
    )
    parser.add_argument(
        "--splits",
        "-s",
        type=str,
        help="Path to splits.json file (overrides default)",
    )
    parser.add_argument(
        "--name-changes",
        "-n",
        type=str,
        help="Path to name_changes.json file (overrides default)",
    )
    parser.add_argument(
        "--output-dir",
        "-o",
        type=str,
        help="Output directory (overrides default: data/tax-return/reports/)",
    )
    parser.add_argument(
        "--fx-provider",
        type=str,
        default=None,
        help=(
            "Exchange rate provider to use for GBP conversion. "
            "Precedence: --fx-provider > TAX_REPORT_FX_PROVIDER env var > "
            "config/exchange_rates.json default_provider > 'exchangerate_api'."
        ),
    )

    args = parser.parse_args()

    # Validate and parse FY (or set to all-time)
    fy_start: datetime | None = None
    fy_end: datetime | None = None
    fy_string: str | None = None

    if args.fy:
        try:
            fy_start, fy_end = parse_fy_date_range(args.fy)
            fy_string = args.fy
            print(f"Financial Year: {args.fy}")
            print(f"Period: {fy_start.strftime('%B %d, %Y')} to {fy_end.strftime('%B %d, %Y')}")
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
    else:
        print("All-Time Analysis: Processing all events from day 0")

    # Get project root
    project_root = Path(__file__).parent.parent.parent.parent

    # Set default paths
    if args.input:
        input_file = Path(args.input)
    else:
        input_file = (
            project_root
            / "data"
            / "trading"
            / "alpaca"
            / "live"
            / "taxable_activities_analyzed.json"
        )

    splits_file = None
    if args.splits:
        splits_file = str(Path(args.splits))
    else:
        splits_file = str(input_file.parent / "splits.json")

    name_changes_file = None
    if args.name_changes:
        name_changes_file = str(Path(args.name_changes))
    else:
        name_changes_file = str(input_file.parent / "name_changes.json")

    # Set output directory
    if args.output_dir:
        output_dir = Path(args.output_dir)
    else:
        output_dir = project_root / "data" / "tax-return" / "reports"

    output_dir.mkdir(parents=True, exist_ok=True)

    # Resolve FX provider using precedence:
    # 1) CLI --fx-provider
    # 2) TAX_REPORT_FX_PROVIDER env var
    # 3) config/exchange_rates.json default_provider
    # 4) hard-coded 'exchangerate_api'
    env_fx_provider = os.getenv("TAX_REPORT_FX_PROVIDER")
    if args.fx_provider:
        resolved_fx_provider = args.fx_provider
    elif env_fx_provider:
        resolved_fx_provider = env_fx_provider
    else:
        resolved_fx_provider = get_default_provider()

    print(f"Using FX provider for GBP conversion: {resolved_fx_provider}")

    # Calculate FY gains
    try:
        (
            gains_by_symbol,
            gains_by_symbol_gbp,
            _taxable_events_gbp,
            fx_metadata,
            taxable_events_detailed,
        ) = calculate_fy_gains_per_symbol(
            fy_start,
            fy_end,
            str(input_file),
            splits_file,
            name_changes_file,
            fx_provider=resolved_fx_provider,
            base_currency="USD",
        )
    except FileNotFoundError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)

    if not gains_by_symbol:
        period_desc = f"Financial Year {args.fy}" if args.fy else "all-time period"
        print(f"No taxable events found for the specified {period_desc}.")
        sys.exit(0)

    # Generate reports
    if fy_string:
        base_filename = f"FY_{fy_string}_capital_gains_report"
        report_title = f"FY {fy_string}"
    else:
        base_filename = "all_time_capital_gains_report"
        report_title = "All-Time"

    # Always generate USD-only reports to ensure we have a stable baseline,
    # regardless of FX provider availability.
    usd_text_file = output_dir / f"{base_filename}.USD.txt"
    usd_json_file = output_dir / f"{base_filename}.USD.json"
    usd_csv_file = output_dir / f"{base_filename}.USD.csv"

    generate_text_report(
        fy_string,
        fy_start,
        fy_end,
        gains_by_symbol,
        gains_by_symbol_gbp=None,
        fx_metadata=None,
        output_file=str(usd_text_file),
    )
    generate_json_report(
        fy_string,
        fy_start,
        fy_end,
        gains_by_symbol,
        gains_by_symbol_gbp=None,
        fx_metadata=None,
        output_file=str(usd_json_file),
    )
    generate_csv_report(
        gains_by_symbol,
        gains_by_symbol_gbp=None,
        output_file=str(usd_csv_file),
    )

    # Decide whether we can safely generate GBP-converted mirror reports.
    can_generate_gbp = bool(gains_by_symbol_gbp) and fx_metadata is not None
    if can_generate_gbp:
        all_rates_available = fx_metadata.get("all_rates_available", True)
    else:
        all_rates_available = False

    gbp_text_file = None
    gbp_json_file = None
    gbp_csv_file = None

    disposals_report_file = None
    if can_generate_gbp and all_rates_available:
        gbp_text_file = output_dir / f"{base_filename}.USD-GBP.txt"
        gbp_json_file = output_dir / f"{base_filename}.USD-GBP.json"
        gbp_csv_file = output_dir / f"{base_filename}.USD-GBP.csv"

        generate_text_report(
            fy_string,
            fy_start,
            fy_end,
            gains_by_symbol,
            gains_by_symbol_gbp,
            fx_metadata,
            str(gbp_text_file),
        )
        generate_json_report(
            fy_string,
            fy_start,
            fy_end,
            gains_by_symbol,
            gains_by_symbol_gbp,
            fx_metadata,
            str(gbp_json_file),
        )
        generate_csv_report(
            gains_by_symbol,
            gains_by_symbol_gbp,
            str(gbp_csv_file),
        )

        # Chronological disposals report (one row per disposal, Acc. Gains,
        # same format as balance reports)
        if fy_string and taxable_events_detailed:
            disposals_report_file = output_dir / (
                f"FY_{fy_string}_capital_gains_disposals.USD-GBP.txt"
            )
            generate_disposals_report(
                fy_string,
                fy_start,
                fy_end,
                taxable_events_detailed,
                fx_metadata,
                str(disposals_report_file),
            )
    elif can_generate_gbp and not all_rates_available:
        # Informative warning: we had some GBP data but FX coverage is incomplete,
        # so we intentionally skip writing USD-GBP reports.
        missing_dates = fx_metadata.get("missing_rate_dates", [])
        print(
            "Warning: Skipping GBP-converted reports because some FX rates are missing "
            f"for provider {fx_metadata.get('provider')!r}. "
            f"Missing dates (sample): {missing_dates[:10]}",
            file=sys.stderr,
        )

    # Print summary
    total_profit = sum(gains_by_symbol.values())
    total_profit_gbp = sum(gains_by_symbol_gbp.values()) if gains_by_symbol_gbp else None
    print(f"\n{'=' * 80}")
    print(f"Report Summary for {report_title}:")
    print(f"{'=' * 80}")
    print(f"Total Profit/Loss: {format_currency(total_profit)}")
    if total_profit_gbp is not None:
        print(f"Total Profit/Loss (GBP): £{total_profit_gbp:,.2f}")
    print(f"Number of Symbols: {len(gains_by_symbol)}")
    print("Reports generated:")
    print(f"  - {usd_text_file}")
    print(f"  - {usd_json_file}")
    print(f"  - {usd_csv_file}")
    if gbp_text_file and gbp_json_file and gbp_csv_file:
        print(f"  - {gbp_text_file}")
        print(f"  - {gbp_json_file}")
        print(f"  - {gbp_csv_file}")
    if disposals_report_file:
        print(f"  - {disposals_report_file}")


if __name__ == "__main__":
    main()
