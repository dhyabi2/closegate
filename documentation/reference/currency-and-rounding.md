---
title: closegate currency and rounding contract
description: How closegate handles money — Decimal everywhere, strings on the wire, banker's rounding by default, boundary-only quantization, and a per-currency precision registry.
---

# Currency and rounding

<div class="answer-box" markdown>
**closegate codifies money as `decimal.Decimal` server-side and strings on the wire — never floats.** Construction is from strings only, rounding happens at boundaries (presentation, persistence, external handoff), and the default mode is `ROUND_HALF_EVEN` (banker's) with `ROUND_HALF_UP` available for IRS-style reports. Per-currency precision comes from ISO 4217 plus an extensible crypto registry.
</div>

This page is the single-page contract for engineers and controllers who want to verify everything closegate codifies about money types, precision, and rounding.

## The core rules

1. **No floats.** Every monetary value is `decimal.Decimal` server-side
   and a `string` on the wire. SQLite stores amounts as `TEXT` (canonical
   Decimal string), never `REAL`. The frontend wraps amounts in Dinero.js
   v2 backed by big.js — no JavaScript `number` for money.
2. **Construct from strings only.** `Decimal("0.1")` is exact;
   `Decimal(0.1)` is already inexact at construction. The
   `closegate_policy.money.to_decimal()` helper rejects `float` inputs at
   the type system level.
3. **Boundary-only rounding.** Round at the boundary (presentation,
   persistence, external handoff) — never mid-calculation. Internal
   arithmetic stays at full Decimal precision.
4. **Default mode: `ROUND_HALF_EVEN`** (banker's). GAAP-aligned and
   unbiased over large N.
5. **IRS reports: `ROUND_HALF_UP`** (Pub 17 convention). closegate exposes
   `Money.quantize(places, mode="half_up")` as the adapter.
6. **Per-currency precision** from ISO 4217 + an extensible crypto
   registry.

## The currency registry

Built-in:

| Code | Exponent | Kind |
|---|---|---|
| USD | 2 | fiat |
| EUR | 2 | fiat |
| GBP | 2 | fiat |
| JPY | **0** | fiat |
| KWD, BHD, JOD | **3** | fiat |
| INR, CNY, MXN, BRL, KRW (0), CAD, AUD, CHF, SGD, HKD | 2 (or 0 for KRW) | fiat |
| BTC | 8 | crypto |
| ETH | 18 | crypto |
| USDC, USDT | 6 | crypto |
| XNO | 30 | crypto |

Extend at runtime:

```python
from closegate_policy.money import register_currency

register_currency("XYZ", exponent=4, kind="fiat", name="Test Currency")
register_currency("MYINT", exponent=2, kind="internal", name="Internal Token")
```

Idempotent: re-registering with identical fields is allowed; conflicts
raise.

## The `Money` type

```python
from closegate_policy.money import Money

# Construct from string (preferred)
m = Money("21196.16", "USD")

# Or from int (cents-as-Decimal-conversion is implicit)
m = Money(100, "USD")

# Or from minor units (cents)
m = Money.from_minor(2119616, "USD")     # 21196.16 USD

# Never from float — TypeError
m = Money(21196.16, "USD")              # raises
```

### Arithmetic preserves precision

```python
Money("0.1", "USD") + Money("0.2", "USD")        # Decimal("0.3"), not 0.30000000000000004
Money("10.00", "USD") * 3                         # Decimal("30.00")
Money("10.00", "USD") - Money("3.00", "USD")     # Decimal("7.00")
abs(Money("-5.00", "USD"))                        # Decimal("5.00")
```

Cross-currency arithmetic raises:

```python
Money("1.00", "USD") + Money("1.00", "EUR")     # ValueError: Cannot add USD with EUR
```

This is enforced; convert first via FX.

### Rounding modes — when to use which

```python
# GAAP default: banker's rounding. Unbiased over many transactions.
m.quantize_to_currency()                  # uses ROUND_HALF_EVEN

# IRS reports: half-up. Pub 17 convention.
m.quantize(0, mode="half_up")             # whole dollars, 2.5 → 3, 3.5 → 4

# Banker's at arbitrary precision
m.quantize(4, mode="half_even")
```

The boundary-only rule means: arithmetic returns full-precision Decimal;
you call `quantize` once when persisting or rendering. Internal sums of
already-rounded values accumulate error and are forbidden by lint.

### IRS Pub 17 critical rule

If you're producing IRS-form output, **sum at full precision, then round
the total**. Never sum already-rounded line items. closegate's
`quantize_to_currency()` is a presentation-only operation; persisted
amounts stay at the precision you computed them.

## Sales tax: per-line vs invoice-total rounding

Per-line vs invoice-total rounding diverges up to 3¢ per invoice. The
choice is **stateful per filer** — your state auditor expects you to
have made the choice once and applied it consistently. closegate's
sales-tax workflow (M3) persists which mode was used on every invoice.

For now: declare in your `policy.yaml`:

```yaml
tax:
  rounding_mode: "per_line"    # or "invoice_total"
  decimal_places: 2
```

## SQLite storage

```sql
-- Always TEXT, never REAL
amount_text  TEXT NOT NULL,
currency     CHAR(3) NOT NULL
```

closegate's `closegate_engine.store.repos._to_decimal()` coerces on
read; `str(Money.amount)` writes on insert. INTEGER (minor units) is
*not* recommended for canonical storage — fails for ETH at 18dp above
~9.2 ETH in int64.

## Wire format

JSON wire format is **always string for money**:

```json
{"amount": "21196.16", "currency": "USD"}
```

Pydantic 2 serializes `Decimal` as string by default — do not override
with `ser_json_decimal='float'`.

## Frontend

```typescript
// web/src/types.ts
export type Amount = string;     // always a string from the API

// web/src/lib/format.ts
import { dinero, toDecimal, type Currency } from 'dinero.js';
import { USD, EUR } from '@dinero.js/currencies';
```

Use `dinero.js` v2 (backed by `big.js`) for arithmetic; render via
`Intl.NumberFormat` only at the render boundary.

## FX conversion

closegate's reference workflow uses a fixed FX rate (the
`CLOSEGATE_FIXED_FX_EUR_USD` env var) for demos. Production deployments
should:

1. Inject a daily FX feed via the M3 ingestion adapters.
2. Book at mid-market; treat the bid/ask spread as a transaction cost.
3. Round at presentation only — never mid-conversion.

Big-4 consensus: ASC 830 (foreign-currency translation) is rate-
selection guidance, not rounding guidance; consistency + materiality
govern.

## Lint enforcement

closegate's test suite runs with the `decimal.FloatOperation` trap
enabled. Any code path that coerces float ↔ Decimal raises in tests.
The custom `closegate-lint` rule (M0.4 follow-up) extends this to a
ruff-style pre-commit hook that fails on:

- `float` type annotations in any module under `closegate_policy/` or
  `closegate_engine/domain/`
- `datetime.utcnow()` anywhere (deprecated; banned)
- Naive datetime construction (no `tzinfo`)
- `round()` used on a `Decimal` (must be `quantize` with explicit mode)
- SQLite schema with `REAL` column type for any column matching
  `*amount*`, `*price*`, `*rate*`

## Where to go next

- [Timezone and calendar](timezone-and-calendar.md) — the other half of the correctness story
- [policy.yaml reference](policy-yaml-reference.md) — where you declare materiality and rounding rules
- [What we automate](../concepts/what-we-automate.md) — how the tier model uses these
