# WooCommerce revenue reconciliation

A local portfolio audit for a fictional store. It reconciles nine WooCommerce-shaped orders, three refund responses and 14 normalized analytics events. Open the [offline report](evidence/audit.html) to trace each adjustment to an order ID, refund ID or analytics event ID.

![January revenue bridge and order evidence](evidence/revenue-audit.png)

## January 2026 result

| Measure | USD |
| --- | ---: |
| WooCommerce paid orders less refunds, including shipping and tax | $738.72 |
| Raw analytics purchase values less refund values | $808.00 |
| Raw gap, store less analytics | -$69.28 |
| WooCommerce net merchandise on the analytics measurement basis | $630.00 |
| Net merchandise gap before adding back shipping and tax | -$178.00 |
| Shipping and tax difference after refunds | +$108.72 |
| Unallocated after the bridge | $0.00 |

The bridge quantifies the difference. **Six rows still need review**, including a missing purchase event, a purchase with missing item detail, conflicting values for one order, and a refund event without a refund ID.

**Portfolio example.** My portfolio includes an offline WooCommerce-to-analytics revenue audit that traces refunds, duplicate events and reporting cutoffs to the exact order or event.

## Five-minute check

1. Open [audit.html](evidence/audit.html). Add the **-$178.00** merchandise gap and **+$108.72** measurement difference. The result is the **-$69.28** raw gap.
2. Open the order 5101 rows. Purchase events EV-101 and EV-102 are both $120.00. EV-102 contributes a **-$120.00** duplicate adjustment. Refund 8101 and its analytics event EV-111 occur one second apart across the cutoff. Only the **$30.00 merchandise credit** is in the January bridge.
3. Expand order 5104. WooCommerce shows $95.00 in merchandise. EV-104 shows $90.00 with no item detail. The **+$5.00** difference is measured and remains open for review.
4. Compare order 5105. EV-105 lands at 04:59:59Z on February 1, still January locally. The store payment lands at 05:00:00Z, outside January. The timing difference is **-$60.00**.

## Reproduce

Requires Python 3.11 or later and the standard library. Tested locally on Python 3.13 and 3.14. Run from this directory.

~~~text
python -B audit.py
python -B -m unittest -v
~~~

The run replaces `evidence/audit.json` and `evidence/audit.html` with deterministic content. It does not edit the input files. The tests confirm an identical rerun and unchanged results when source records arrive in a different order. They also inject wrong values into two events while preserving the grand total, then check both affected orders.

## Source shape and rules

- `fixtures/woo-orders.json` models an order listing with `id`, monetary totals, `line_items`, `date_paid_gmt` and refund references. `fixtures/woo-refunds.json` wraps each order's refund response with the order ID from its route. It uses positive refund `amount` and negative refunded line amounts. The order's linked refund total must tie to the detailed response. Include complete refund responses for linked refunds and the original paid orders even when the original sale predates the audit.
- `fixtures/analytics-events.json` is a normalized example, with decimal-string values, explicit timestamps, a stable event ID, a transaction ID, an optional refund ID and optional merchandise line values. It is a separate input format. The audit does not import a native GA4 export.
- The January window starts at 00:00 on January 1 and excludes 00:00 on February 1 at a fixed UTC-05:00. The shop metric uses payment time for orders and refund creation time for credits. It compares signed merchandise after discounts, excluding shipping and tax, to analytics event values. Gross store net is reconciled separately. IDs are matched by their exported values, with no inference from amount or timing alone.
- Identical in-window purchase events with the same transaction ID, value and item amounts are counted in the raw analytics total, then the extra event amounts are shown separately in the bridge. Conflicting events and events without stable join keys remain visible for review. An absent record or missing item list gives no evidence about the tracking failure's cause.
- The sample supports USD only, a fixed offset and itemized merchandise refunds. Nonzero fees, shipping refunds and inconsistent store totals are outside this supported input contract. Taxes are compared as supplied, without inferring accounting treatment. Periods that cross a daylight-saving change need a different cutoff approach.

The fixture and verification ran entirely offline. The exercise provides no live store access, tag validation, attribution or client history. Built with Codex assistance.
