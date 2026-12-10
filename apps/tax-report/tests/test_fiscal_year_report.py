"""Fiscal year report regressions using synthetic trades and exchange rates."""

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from fiscal_year_report import (
    calculate_fy_gains_per_symbol,
    generate_disposals_report,
    main,
    parse_fy_date_range,
)
from fx_utils import GBPConversionInfo

FIXTURES = Path(__file__).resolve().parents[3] / "data" / "trading" / "alpaca" / "test"


def test_empty_input_and_explicit_exchange_rate_opt_out():
    with TemporaryDirectory() as directory:
        scratch = Path(directory)
        source = scratch / "empty.json"
        source.write_text("[]")
        gains, converted, events, metadata, rows = calculate_fy_gains_per_symbol(
            None, None, str(source)
        )
        assert (gains, converted, events, rows) == ({}, {}, [], [])
        assert metadata["all_rates_available"] is True
        assert metadata["dates_used"] == metadata["missing_rate_dates"] == []

        for path in (source, FIXTURES / "taxable_activities.json"):
            output = scratch / path.stem
            args = [
                "fiscal_year_report.py",
                "--input",
                str(path),
                "--splits",
                str(FIXTURES / "splits.json"),
                "--name-changes",
                str(FIXTURES / "name_changes.json"),
                "--output-dir",
                str(output),
                "--fx-provider",
                "",
            ]
            with (
                patch.object(sys, "argv", args),
                patch("fiscal_year_report.get_default_provider") as default_provider,
                patch("fiscal_year_report.get_gbp_conversion_info") as get_rate,
            ):
                try:
                    main()
                except SystemExit as exc:
                    assert exc.code == 0 and path == source
                default_provider.assert_not_called()
                get_rate.assert_not_called()
            if path == source:
                assert not list(output.iterdir())
            else:
                assert (output / "all_time_capital_gains_report.USD.json").is_file()
                assert not list(output.glob("*USD-GBP*"))


def test_cost_basis_trail_and_reversals_at_tax_year_boundary():
    fy_start, fy_end = parse_fy_date_range("2024-25")
    symbol = "TEST_FY_TRAIL"

    def stub_rate(*, transaction_time, **_):
        return GBPConversionInfo(0.8, "stub", transaction_time[:10], "USD", "GBP")

    events = json.loads((FIXTURES / "taxable_activities.json").read_text())
    with TemporaryDirectory() as directory:
        source = Path(directory) / "trail.json"
        source.write_text(json.dumps([event for event in events if event["symbol"] == symbol]))
        with patch("fiscal_year_report.get_gbp_conversion_info", side_effect=stub_rate) as get_rate:
            gains, converted, disposals, metadata, rows = calculate_fy_gains_per_symbol(
                fy_start,
                fy_end,
                str(source),
                str(FIXTURES / "splits.json"),
                str(FIXTURES / "name_changes.json"),
                fx_provider="stub",
            )
    assert gains == {symbol: 8.0}
    assert converted == {symbol: 6.4}
    assert len(disposals) == get_rate.call_count == 2
    assert metadata["dates_used"] == ["2024-04-06", "2024-04-07"]

    rows = [row for row in rows if row["symbol"] == symbol]
    assert len(rows) == 5
    assert [row["profit"] for row in rows] == [None, 2, 9, 4, 4]
    assert [row["profit_gbp"] for row in rows] == [None, None, None, 3.2, 3.2]
    assert [row["position_after"] for row in rows] == [4, 3, -2, 1, -1]
    assert [row["status"] for row in rows] == [
        "opened",
        "updated",
        "reversed",
        "reversed",
        "reversed",
    ]

    with TemporaryDirectory() as directory:
        output = Path(directory) / "disposals.txt"
        generate_disposals_report("2024-25", fy_start, fy_end, rows, metadata, str(output))
        full = output.read_text()
        printable = output.with_stem("disposals_printable").read_text()
        for report in (full, printable):
            assert "Trade Value (USD)" in report
            assert "Total Profit/Loss (USD): $8.00" in report
            assert "Total Profit/Loss (GBP): £6.40" in report
            assert "Total Operations: 5 (Disposals: 2)" in report
        assert "reversed" in full
        assert "Position" not in printable


def test_report_displays_small_open_position():
    fy_start, fy_end = parse_fy_date_range("2023-24")
    _, _, _, metadata, rows = calculate_fy_gains_per_symbol(
        fy_start, fy_end, str(FIXTURES / "taxable_activities.json")
    )
    rows = [row for row in rows if row["symbol"] == "TEST_DECIMAL_REMAINDER"]
    with TemporaryDirectory() as directory:
        output = Path(directory) / "disposals.txt"
        generate_disposals_report("2023-24", fy_start, fy_end, rows, metadata, str(output))
        assert "0.000000001" in output.read_text()


if __name__ == "__main__":
    test_empty_input_and_explicit_exchange_rate_opt_out()
    test_cost_basis_trail_and_reversals_at_tax_year_boundary()
    test_report_displays_small_open_position()
    print("All fiscal year report tests passed.")
