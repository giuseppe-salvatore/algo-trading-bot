# Tests for Tax Report

This directory contains tests to ensure the tax-report processing pipeline works correctly.

## Running Tests

From the repository root after `just prepare` and `just install`:

```bash
just test
just test -k fiscal_year
```

The suite uses synthetic trades and stubbed exchange rates. For offline
report generation, run `just test-analyze` first, then
`just test-balance TEST_POS_OPEN` or `just test-fiscal-report 2023-24`.
Reports go into `data/trading/alpaca/test/reports/`.

## Test Coverage

### test_analyze_events.py
- Tests event reconciliation when prices are the same
- Tests event reconciliation when prices differ (weighted average)
- Tests that `cum_qty` is correctly used instead of individual `qty` values
- **Critical bug fix**: Ensures partial fills are correctly reconciled to use `cum_qty` from fill events

### test_balance_tracker.py
- Tests LONG->SHORT position conversion (splits into close/open events)
- Tests SHORT->LONG position conversion (splits into close/open events)
- Tests quantity verification across events
- Tests that `cum_qty` values are correctly handled
- Tests symbol name change handling (consolidates events from old and new symbol names)

### test_integration.py
- Tests the full pipeline from raw events -> analyzed -> balance tracking
- Tests quantity consistency across the entire pipeline
- Verifies that the bug fix works end-to-end

### test_integration_scenarios.py
- Exercises the test fixture pipeline, splits, and fractional positions.

### test_fiscal_year_report.py
- Checks year boundaries, disposals, empty inputs, and offline configuration.

## Known Issues Fixed

### Bug: Missing Shares in Partial Fills
**Issue**: When multiple partial fills with the same `order_id` and price were reconciled, the code was using the `qty` from the fill event (e.g., 9) instead of the `cum_qty` (e.g., 20), resulting in missing shares.

**Example**:
- 4 events: 8 + 1 + 2 + 9 shares (partial fills + fill)
- Fill event has `qty: 9` but `cum_qty: 20`
- Old code: Used `qty: 9` ❌
- New code: Uses `cum_qty: 20` ✅

**Fix**: Updated `reconcile_events()` in `analyze_events.py` to use `cum_qty` from fill events when all prices are the same.

## Adding New Tests

When adding new functionality or fixing bugs:

1. Add a test case that reproduces the issue
2. Verify the test fails before the fix
3. Implement the fix
4. Verify the test passes
5. Add edge cases if applicable

