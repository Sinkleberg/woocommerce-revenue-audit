"""Render a self-contained audit report. The browser needs no scripts or requests."""
from html import escape as esc

from audit import signed_usd, usd


def metric(label, amount, description):
    return (f'<section class="metric"><p>{esc(label)}</p>'
            f'<strong>{esc(usd(amount))}</strong><small>{esc(description)}</small></section>')


def money_cell(amount, signed=False):
    return f'<td class="money">{esc(signed_usd(amount) if signed else usd(amount))}</td>'


def items_block(items):
    if not items:
        return "Item detail unavailable"
    return ", ".join(f"{esc(sku)} {esc(usd(amount))}" for sku, amount in items.items())


def source_line(entry):
    window = "in period" if entry["in_window"] else "outside period"
    identifier = f'Order {esc(entry["order_id"])}'
    if entry["refund_id"]:
        identifier += f' / Refund {esc(entry["refund_id"])}'
    gross = esc(usd(entry["gross_cents"]))
    comparable = esc(usd(entry["merchandise_cents"]))
    timestamp = esc(entry["timestamp_utc"])
    return (f'<p><span class="filename">{esc(entry["file"])}</span> · {identifier} · {timestamp} '
            f'({window}) · Gross {gross} · Merchandise {comparable}</p>'
            f'<p class="muted">{items_block(entry["items_cents"])}</p>')


def event_line(event):
    window = "in period" if event["in_window"] else "outside period"
    return (f'<p><span class="filename">{esc(event["file"])}</span> · {esc(event["event_id"])} · '
            f'{esc(event["timestamp_utc"])} ({window}) · {esc(usd(event["amount_cents"]))}</p>'
            f'<p class="muted">{items_block(event["items_cents"])}</p>')


def detail_row(row):
    state = {"review": "Needs review", "explained": "Explained", "matched": "Matched"}[row["state"]]
    store = source_line(row["store_source"]) if row["store_source"] else ""
    events = "".join(event_line(event) for event in row["included_events"] + row["outside_events"])
    amount = esc(signed_usd(row["adjustment_cents"]))
    head = (f'<span>{esc(row["reference"])}</span><span>{esc(row["label"])}</span>'
            f'<span class="status {row["state"]}">{state}</span><span class="money">{amount}</span>')
    return (f'<details><summary>{head}</summary><div class="detail">'
            f'<p>{esc(row["evidence_note"])}.</p>'
            f'<p>Store merchandise <b>{esc(usd(row["store_merchandise_cents"]))}</b> · '
            f'Analytics <b>{esc(usd(row["analytics_cents"]))}</b></p>{store}{events}</div></details>')


def render_html(report):
    totals = report["totals"]
    period = report["period"]
    currency = esc(period["currency"])
    utc_offset = esc(period["fixed_utc_offset"])
    dates = f'{esc(period["start_local"])} to {esc(period["end_local_exclusive"])}'
    utc_dates = f'{esc(period["start_utc"])} ≤ timestamp &lt; {esc(period["end_utc_exclusive"])}'
    review_rows = totals["review_rows"]
    basis = esc(signed_usd(totals["shipping_and_tax_basis_cents"]))
    net_gap = esc(signed_usd(totals["merchandise_gap_cents"]))
    cards = "".join([
        metric("Store gross, net of refunds", totals["store_gross_net_cents"], "Includes shipping and tax"),
        metric("Analytics event net", totals["analytics_raw_net_cents"], "Purchase values less refund values"),
        metric("Raw gap (store less analytics)", totals["raw_gap_cents"], "Before aligning both measurements"),
    ])
    bridge = "".join(f'<tr><th scope="row">{esc(group["label"])}</th><td class="count">{group["rows"]}</td>'
                     f'{money_cell(group["adjustment_cents"], signed=True)}</tr>' for group in report["bridge"])
    basis_rows = "".join(
        f'<tr><th scope="row">Order {esc(line["order_id"])}'
        + (f' / Refund {esc(line["refund_id"])}' if line["refund_id"] else "")
        + f'</th><td>{esc(line["timestamp_utc"])}</td>'
        + money_cell(line["gross_cents"]) + money_cell(line["merchandise_cents"])
        + money_cell(line["adjustment_cents"], signed=True) + '</tr>'
        for line in report["basis_sources"]
    )
    details = "".join(detail_row(row) for row in report["details"])
    counted = (f'{totals["store_paid_orders"]} paid orders · {totals["store_refunds"]} store refunds · '
               f'{totals["analytics_events"]} analytics events')
    footer = ("The inputs are original fictional exports. The analytics format is normalized for this audit. "
              "All values are USD. The fixed offset is valid only for periods with one offset. "
              "Missing records and conflicting events need source review.")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>WooCommerce revenue audit</title>
<style>
:root {{
  color-scheme: light;
  --canvas: #f1f5f4;
  --ink: #182d37;
  --teal: #137469;
  --muted: #47606c;
  --line: #dce6e5;
  --amber: #7c4029;
  --scale: 'Segoe UI', Arial, sans-serif;
}}
* {{ box-sizing: border-box; }}
body {{ margin:0; font:16px/1.55 var(--scale); background:var(--canvas); color:var(--ink); }}
main {{ max-width:1120px; padding:24px; margin:auto; }}
.hero {{ padding:28px 34px 30px; border-radius:20px; background:#142e3c; color:white; }}
.hero p {{ margin:5px 0; color:#c9e5de; }}
.hero .context {{ font-size:14px; font-weight:650; letter-spacing:.04em; }}
h1 {{ font-size:clamp(28px, 5vw, 42px); line-height:1.12; margin:8px 0 14px; }}
h2 {{ font-size:23px; letter-spacing:-.02em; margin:0 0 6px; }}
h3 {{ margin:0; font-size:18px; }}
.metrics {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:13px; margin:17px 0; }}
.metric,.panel {{ border:1px solid var(--line); background:white; border-radius:14px; }}
.metric {{ padding:17px 19px; }}
.metric p {{ margin:0; color:var(--muted); font-size:14px; font-weight:650; }}
.metric strong {{ display:block; font-size:31px; letter-spacing:-.025em; font-variant-numeric:tabular-nums; }}
.metric small {{ color:var(--muted); font-size:13px; }}
.panel {{ padding:20px; margin-bottom:16px; }}
.sub {{ color:var(--muted); margin:0 0 14px; font-size:14px; }}
.bridge {{ display:grid; grid-template-columns:minmax(0,1.6fr) minmax(0,1fr); gap:22px; }}
table {{ border-collapse:collapse; width:100%; text-align:left; }}
th,td {{ padding:8px 9px; border-bottom:1px solid var(--line); }}
thead th {{ font-size:13px; color:var(--muted); border-bottom:2px solid var(--line); }}
tbody th {{ font-weight:600; }}
thead th:last-child,.money,.count {{ text-align:right; }}
.money {{ font-variant-numeric:tabular-nums; white-space:nowrap; }}
.count {{ color:var(--muted); }}
tfoot th,tfoot td {{ background:#e4f3ee; color:#164a43; border:0; font-weight:700; }}
.callout {{ padding:17px; background:#eaf4f1; border-left:3px solid var(--teal); border-radius:8px; }}
.callout + .callout {{ margin-top:12px; background:#fbf2e9; border-left-color:#aa6847; }}
.callout p {{ margin:5px 0 0; font-size:14px; }}
details {{ border-bottom:1px solid var(--line); }}
summary {{ cursor:pointer; padding:9px 6px; }}
details > summary {{ list-style-position:inside; }}
.detail-list summary {{ display:grid; grid-template-columns:1fr 1.45fr 112px 90px; gap:10px; align-items:center; }}
.detail-list summary span:first-child::before {{ content:'›'; font-weight:800; color:var(--teal); margin-right:7px; }}
.detail-list details[open] summary span:first-child::before {{ content:'⌄'; }}
.detail {{ padding:0 12px 11px; border-left:2px solid var(--line); margin-left:16px; overflow-wrap:anywhere; }}
.detail p {{ margin:6px 0 0; font-size:14px; }}
.status {{ font-size:13px; padding:2px 6px; border-radius:4px; color:#245953; background:#e7f3ef; justify-self:start; }}
.status.review {{ color:var(--amber); background:#f8ebe2; }}
.status.matched {{ background:#edf1f2; color:var(--muted); }}
.filename {{ color:var(--teal); font-weight:650; }}
.muted,footer {{ color:var(--muted); }}
.scroll {{ overflow-x:auto; }}
footer {{ font-size:13px; margin:13px 0 22px; }}
@media (max-width:680px) {{
  main {{ padding:12px; }} .metrics,.bridge {{ grid-template-columns:1fr; }}
  .hero {{ padding:20px; }} .metric {{ padding:11px 16px; }}
  .detail-list summary {{ grid-template-columns:1fr 1fr; }} .detail-list summary .money {{ text-align:right; }}
}}
</style>
</head>
<body>
<main>
<header class="hero">
<p class="context">Fictional store audit</p>
<h1>WooCommerce revenue reconciliation</h1>
<p>{dates} (end exclusive), UTC{utc_offset} · {currency}</p>
</header>
<div class="metrics">{cards}</div>
<section class="panel">
<h2>Revenue bridge</h2>
<p class="sub">Start at analytics net. Add signed adjustments to reach store gross net.</p>
<div class="bridge">
<div class="scroll">
<table aria-label="Signed revenue bridge">
<thead><tr><th scope="col">Adjustment</th><th scope="col" class="count">Rows</th><th scope="col">Amount</th></tr></thead>
<tbody>{bridge}
<tr><th scope="row">Merchandise gap</th><td></td><td class="money">{net_gap}</td></tr>
<tr><th scope="row">Shipping and tax, net of refunds</th><td></td><td class="money">{basis}</td></tr>
</tbody>
<tfoot><tr><th scope="row">Raw gap accounted for</th><td></td>{money_cell(totals["raw_gap_cents"], signed=True)}</tr></tfoot>
</table></div>
<div>
<div class="callout"><h3>{esc(usd(totals["unallocated_cents"]))} unallocated</h3>
<p>Store merchandise net is <strong>{esc(usd(totals["store_merchandise_net_cents"]))}</strong> before shipping and tax.</p></div>
<div class="callout"><h3>{review_rows} rows need review</h3>
<p>The bridge accounts for the amounts. Missing source records, missing items and conflicting event values remain open.</p></div>
<p class="sub" style="margin-top:12px">{counted}</p>
</div>
</div>
</section>
<section class="panel detail-list">
<h2>Order and event evidence</h2>
<p class="sub">Expand a row for source IDs, timestamps and amounts. Window in UTC is {utc_dates}.</p>
{details}
</section>
<section class="panel">
<details>
<summary>Shipping and tax by paid order or refund ID</summary>
<div class="scroll"><table aria-label="Shipping and tax by source record">
<thead><tr><th scope="col">Source</th><th scope="col">UTC timestamp</th><th scope="col">Gross net</th><th scope="col">Merchandise</th><th scope="col">Difference</th></tr></thead>
<tbody>{basis_rows}</tbody></table></div>
</details>
</section>
<footer>{footer}</footer>
</main>
</body>
</html>
"""
