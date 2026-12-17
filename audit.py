"""Reconcile a fictional WooCommerce export against normalized analytics events."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
UTC = timezone.utc
GROUPS = {
    "duplicate_purchase": ("Repeated purchase", "Identical in-period purchase evidence"),
    "period_boundary": ("Period boundary", "Same ID and value across the local reporting cutoff"),
    "missing_purchase": ("Store purchase without event", "No matching analytics event in this export"),
    "missing_refund": ("Store refund without event", "No matching analytics event in this export"),
    "missing_items": ("Missing item detail", "Cannot attribute the difference to products"),
    "item_discrepancy": ("Item or value discrepancy", "Order-level match needs line-level review"),
    "conflicting_events": ("Conflicting event values", "No canonical event selected"),
    "overlapping_refunds": ("Repeated refund event", "Review before counting a refund more than once"),
    "unpaid_purchase": ("Payment not recorded", "Purchase event exists, but no store payment timestamp"),
    "missing_store": ("Event without store record", "Order or refund ID absent from supplied store records"),
    "unlinked_event": ("Event without a traceable ID", "Order ID or refund ID missing"),
    "neighboring_events": ("Event timing needs review", "Matching ID outside the window with inconsistent evidence"),
    "matched": ("Matched", "In-period signed merchandise and supplied SKU amounts match"),
}


class InputError(ValueError):
    """A source record falls outside the supported audit contract."""


def require(condition, message):
    if not condition:
        raise InputError(message)


def obj(value, label):
    require(isinstance(value, dict), f"{label} must be an object")
    return value


def array(value, label):
    require(isinstance(value, list), f"{label} must be a list")
    return value


def token(value, label):
    require(isinstance(value, str) and value and value == value.strip(), f"{label} must be a nonblank string")
    return value


def woo_id(value, label):
    require(type(value) is int and value > 0, f"{label} must be a positive integer")
    return str(value)


def event_key_id(value, label):
    if value is None:
        return None
    require(isinstance(value, str) and re.fullmatch(r"[0-9]+", value), f"{label} must be a decimal ID string")
    return value


def cents(value, label, signed=False):
    pattern = r"-?[0-9]+\.[0-9]{2}" if signed else r"[0-9]+\.[0-9]{2}"
    require(isinstance(value, str) and re.fullmatch(pattern, value),
            f"{label} must be a decimal currency string with exactly two fractional digits")
    return int(value.replace(".", ""))


def timestamp(value, label, woo=False):
    raw = token(value, label)
    shape = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?"
    zone = r"(?:Z|\+00:00)?" if woo else r"(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)"
    require(re.fullmatch(shape + zone, raw), f"{label} has an unsupported timestamp or timezone")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as error:
        raise InputError(f"{label} has an invalid date or time") from error
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def iso(instant):
    return instant.isoformat().replace("+00:00", "Z")


def check_currency(actual, expected, label):
    require(actual == expected, f"{label} currency must be {expected}. Mixed currency is unsupported")


@dataclass(frozen=True)
class Window:
    start: date
    end: date
    offset_text: str
    tz: timezone
    currency: str

    @classmethod
    def from_json(cls, value):
        cfg = obj(value, "window")
        raw_offset = token(cfg.get("utc_offset"), "window.utc_offset")
        match = re.fullmatch(r"([+-])(\d{2}):(\d{2})", raw_offset)
        require(match, "window.utc_offset must be an explicit fixed offset, e.g. -05:00")
        sign, hours, minutes = match.groups()
        hours, minutes = int(hours), int(minutes)
        require(0 <= hours <= 14 and 0 <= minutes < 60 and (hours < 14 or minutes == 0),
                "window.utc_offset is out of range")
        offset = timedelta(hours=hours, minutes=minutes)
        if sign == "-":
            offset = -offset
        utc_offset = timezone(offset)
        period_dates = []
        for field in ("start", "end"):
            raw = token(cfg.get(field), f"window.{field}")
            require(re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw), f"window.{field} must use YYYY-MM-DD")
            try:
                period_dates.append(date.fromisoformat(raw))
            except ValueError as error:
                raise InputError(f"window.{field} is not a valid date") from error
        start, end = period_dates
        require(start < end, "window start must be before end")
        require(cfg.get("currency") == "USD", "Only USD is supported by this demonstration")
        return cls(start, end, raw_offset, utc_offset, "USD")

    @property
    def first(self):
        return datetime.combine(self.start, time.min, self.tz).astimezone(UTC)

    @property
    def last(self):
        return datetime.combine(self.end, time.min, self.tz).astimezone(UTC)

    def includes(self, instant):
        return self.first <= instant < self.last

    def evidence(self):
        return {"start_local": str(self.start), "end_local_exclusive": str(self.end),
                "fixed_utc_offset": self.offset_text, "start_utc": iso(self.first),
                "end_utc_exclusive": iso(self.last), "currency": self.currency}


@dataclass(frozen=True, order=True)
class Key:
    kind: str
    order_id: str
    refund_id: str = ""

    @property
    def display(self):
        return f"Order {self.order_id}" + (f" / Refund {self.refund_id}" if self.refund_id else "")


@dataclass(frozen=True)
class StoreEntry:
    key: Key
    at: datetime
    merchandise: int
    gross: int
    items: tuple

    @property
    def origin(self):
        return "woo-orders.json" if self.key.kind == "purchase" else "woo-refunds.json"


@dataclass(frozen=True)
class AnalyticsEvent:
    uid: str
    kind: str
    order_id: str | None
    refund_id: str | None
    at: datetime
    amount: int
    items: tuple

    @property
    def key(self):
        if self.order_id is None or (self.kind == "refund" and self.refund_id is None):
            return None
        return Key(self.kind, self.order_id, self.refund_id or "")

    @property
    def signature(self):
        return self.amount, self.items


def item_tuple(values):
    return tuple(sorted(values.items()))


def woo_items(raw_items, label, refund=False):
    details = Counter()
    taxes = 0
    rows = array(raw_items, f"{label}.line_items")
    require(rows, f"{label} requires itemized merchandise lines")
    for index, payload in enumerate(rows, 1):
        field = f"{label} line {index}"
        line = obj(payload, field)
        sku = token(line.get("sku"), f"{field}.sku")
        amount = cents(line.get("total"), f"{field}.total", signed=refund)
        tax = cents(line.get("total_tax"), f"{field}.total_tax", signed=refund)
        if refund:
            require(amount <= 0 and tax <= 0, f"{field} must use negative WooCommerce refund line amounts")
            amount, tax = -amount, -tax
        details[sku] += amount
        taxes += tax
    return item_tuple(details), sum(details.values()), taxes


def parse_store(raw_orders, raw_refunds, window):
    entries = {}
    orders_seen = {}
    links = {}
    paid_orders = {}

    for payload in array(raw_orders, "orders"):
        order = obj(payload, "order")
        order_id = woo_id(order.get("id"), "order.id")
        label = f"Order {order_id}"
        require(order_id not in orders_seen, f"Duplicate {label.lower()} ID")
        orders_seen[order_id] = token(order.get("status"), f"{label}.status")
        check_currency(order.get("currency"), window.currency, label)
        require(not array(order.get("fee_lines", []), f"{label}.fee_lines"), f"{label} contains unsupported fees")
        items, net, item_tax = woo_items(order.get("line_items"), label)
        shipping = cents(order.get("shipping_total"), f"{label}.shipping_total")
        shipping_tax = cents(order.get("shipping_tax"), f"{label}.shipping_tax")
        tax = cents(order.get("total_tax"), f"{label}.total_tax")
        gross = cents(order.get("total"), f"{label}.total")
        require(tax == item_tax + shipping_tax and gross == net + shipping + tax,
                f"{label} total does not reconcile to merchandise, shipping and tax")
        if "cart_tax" in order:
            require(cents(order["cart_tax"], f"{label}.cart_tax") == item_tax, f"{label} cart tax does not tie")
        require("date_paid_gmt" in order, f"{label}.date_paid_gmt is required (null for unpaid)")
        if order["date_paid_gmt"] is not None:
            at = timestamp(order["date_paid_gmt"], f"{label}.date_paid_gmt", woo=True)
            key = Key("purchase", order_id)
            paid_orders[order_id] = entries[key] = StoreEntry(key, at, net, gross, items)
        for payload_link in array(order.get("refunds"), f"{label}.refunds"):
            link = obj(payload_link, f"{label} refund link")
            refund_id = woo_id(link.get("id"), f"{label}.refund.id")
            require(refund_id not in links, f"Duplicate refund link {refund_id}")
            total = cents(link.get("total"), f"{label} refund {refund_id}.total", signed=True)
            require(total < 0, f"{label} refund link {refund_id} must be negative")
            links[refund_id] = (order_id, -total)

    refund_ids = set()
    returned_merchandise = Counter()
    returned_gross = Counter()
    for payload in array(raw_refunds, "refunds"):
        wrapper = obj(payload, "refund wrapper")
        order_id = woo_id(wrapper.get("order_id"), "refund wrapper.order_id")
        refund = obj(wrapper.get("response"), "refund response")
        refund_id = woo_id(refund.get("id"), "refund.id")
        label = f"Refund {refund_id} for order {order_id}"
        require(refund_id not in refund_ids, f"Duplicate refund ID {refund_id}")
        refund_ids.add(refund_id)
        original = paid_orders.get(order_id)
        require(original is not None, f"{label} needs the referenced paid order, including prior-period orders")
        if "currency" in refund:
            check_currency(refund["currency"], window.currency, label)
        for collection in ("fee_lines", "shipping_lines"):
            require(not array(refund.get(collection, []), f"{label}.{collection}"),
                    f"{label} includes unsupported fee or shipping adjustments")
        gross = cents(refund.get("amount"), f"{label}.amount")
        require(gross > 0 and links.get(refund_id) == (order_id, gross),
                f"{label} does not tie to the order refund link")
        at = timestamp(refund.get("date_created_gmt"), f"{label}.date_created_gmt", woo=True)
        require(at >= original.at, f"{label} predates payment")
        items, net, tax = woo_items(refund.get("line_items"), label, refund=True)
        require(gross == net + tax, f"{label} is not a supported itemized merchandise and tax refund")
        original_items = dict(original.items)
        for sku, amount in items:
            returned_merchandise[order_id, sku] += amount
            require(sku in original_items and returned_merchandise[order_id, sku] <= original_items[sku],
                    f"{label} does not tie to merchandise sold for SKU {sku}")
        returned_gross[order_id] += gross
        require(returned_gross[order_id] <= original.gross, f"{label} exceeds the order's paid amount")
        key = Key("refund", order_id, refund_id)
        entries[key] = StoreEntry(key, at, -net, -gross, items)

    require(refund_ids == set(links), "Missing detailed WooCommerce refund responses for one or more linked refund IDs")
    return entries, orders_seen


def parse_events(raw_events, window):
    events = {}
    for payload in array(raw_events, "analytics events"):
        raw = obj(payload, "analytics event")
        uid = token(raw.get("event_id"), "analytics.event_id")
        label = f"Analytics event {uid}"
        require(uid not in events, f"Duplicate analytics event ID {uid}")
        kind = raw.get("event_name")
        require(kind in ("purchase", "refund"), f"{label} has an unsupported event_name")
        check_currency(raw.get("currency"), window.currency, label)
        magnitude = cents(raw.get("value"), f"{label}.value")
        order_id = event_key_id(raw.get("transaction_id"), f"{label}.transaction_id")
        refund_id = event_key_id(raw.get("refund_id"), f"{label}.refund_id")
        require(kind == "refund" or refund_id is None, f"{label} is a purchase with a refund ID")
        at = timestamp(raw.get("event_timestamp"), f"{label}.event_timestamp")
        items = Counter()
        for payload_item in array(raw.get("items", []), f"{label}.items"):
            line = obj(payload_item, f"{label} item")
            item = token(line.get("item_id"), f"{label}.item_id")
            items[item] += cents(line.get("line_value"), f"{label}.{item}.line_value")
        events[uid] = AnalyticsEvent(uid, kind, order_id, refund_id, at,
                                    magnitude if kind == "purchase" else -magnitude, item_tuple(items))
    return events


def store_evidence(entry, window):
    return {"file": entry.origin, "order_id": entry.key.order_id, "refund_id": entry.key.refund_id or None,
            "timestamp_utc": iso(entry.at), "in_window": window.includes(entry.at), "gross_cents": entry.gross,
            "merchandise_cents": entry.merchandise, "items_cents": dict(entry.items)}


def event_evidence(event, window):
    return {"file": "analytics-events.json", "event_id": event.uid, "timestamp_utc": iso(event.at),
            "in_window": window.includes(event.at), "amount_cents": event.amount, "items_cents": dict(event.items)}


def audit_row(ref, key, reason, state, entry, selected, outside, window):
    store = entry.merchandise if entry is not None and window.includes(entry.at) else 0
    analytics = sum(event.amount for event in selected)
    return {"reference": ref, "order_id": key.order_id if key else None,
            "refund_id": (key.refund_id or None) if key else None, "reason": reason,
            "label": GROUPS[reason][0], "evidence_note": GROUPS[reason][1], "state": state,
            "store_merchandise_cents": store, "analytics_cents": analytics,
            "adjustment_cents": store - analytics,
            "store_source": store_evidence(entry, window) if entry is not None else None,
            "included_events": [event_evidence(e, window) for e in selected],
            "outside_events": [event_evidence(e, window) for e in outside]}


def compare_key(key, entry, events, known_orders, window):
    ordered = sorted(events, key=lambda event: (event.at, event.uid))
    inside = [event for event in ordered if window.includes(event.at)]
    outside = [event for event in ordered if not window.includes(event.at)]
    store_inside = entry is not None and window.includes(entry.at)
    if not inside and not store_inside:
        return []

    def row(reason, state, *, source=entry, selected=inside, other=outside):
        return audit_row(key.display, key, reason, state, source, selected, other, window)

    if len({event.signature for event in inside}) > 1:
        return [row("conflicting_events", "review")]
    if key.kind == "refund" and len(inside) > 1:
        return [row("overlapping_refunds", "review")]

    rows = []
    if len(inside) > 1:
        rows.append(row("duplicate_purchase", "explained", source=None, selected=inside[1:], other=[]))
    candidate = inside[:1]
    if not store_inside:
        if entry is not None:
            same = candidate[0].amount == entry.merchandise
            reason, state = ("period_boundary", "explained") if same else ("neighboring_events", "review")
        else:
            reason = "unpaid_purchase" if key.kind == "purchase" and key.order_id in known_orders else "missing_store"
            state = "review"
    elif not candidate:
        if outside:
            same = len(outside) == 1 and outside[0].amount == entry.merchandise
            reason, state = ("period_boundary", "explained") if same else ("neighboring_events", "review")
        else:
            reason, state = f"missing_{key.kind}", "review"
    elif not candidate[0].items:
        reason, state = "missing_items", "review"
    elif candidate[0].items != entry.items or candidate[0].amount != entry.merchandise:
        reason, state = "item_discrepancy", "review"
    else:
        reason, state = "matched", "matched"
    rows.append(row(reason, state, selected=candidate))
    return rows


def reconcile(window_config, raw_orders, raw_refunds, raw_events):
    window = Window.from_json(window_config)
    store, order_statuses = parse_store(raw_orders, raw_refunds, window)
    analytics = parse_events(raw_events, window)
    by_key = defaultdict(list)
    rows = []
    for uid, event in sorted(analytics.items()):
        if event.key is not None:
            by_key[event.key].append(event)
        elif window.includes(event.at):
            ref = f"Order {event.order_id} / {uid}" if event.order_id else uid
            row = audit_row(ref, None, "unlinked_event", "review", None, [event], [], window)
            row["order_id"], row["refund_id"] = event.order_id, event.refund_id
            rows.append(row)

    for key in sorted(store.keys() | by_key.keys()):
        rows.extend(compare_key(key, store.get(key), by_key[key], order_statuses, window))
    rows.sort(key=lambda row: (row["order_id"] or "", row["refund_id"] or "", row["reason"],
                               tuple(event["event_id"] for event in row["included_events"])))

    in_store = [entry for _, entry in sorted(store.items()) if window.includes(entry.at)]
    in_analytics = [event for _, event in sorted(analytics.items()) if window.includes(event.at)]
    woo_gross = sum(entry.gross for entry in in_store)
    woo_net = sum(entry.merchandise for entry in in_store)
    raw_analytics = sum(event.amount for event in in_analytics)
    assigned_events = Counter(event["event_id"] for row in rows for event in row["included_events"])
    require(assigned_events == Counter(event.uid for event in in_analytics), "Every in-window event must be counted once")
    require(sum(row["store_merchandise_cents"] for row in rows) == woo_net, "WooCommerce row total does not tie")
    require(sum(row["analytics_cents"] for row in rows) == raw_analytics, "Analytics row total does not tie")
    basis = woo_gross - woo_net
    bridge = [{"reason": reason, "label": label, "rows": len(matched),
               "adjustment_cents": sum(row["adjustment_cents"] for row in matched)}
              for reason, (label, _) in GROUPS.items() if reason != "matched"
              if (matched := [row for row in rows if row["reason"] == reason])]
    residual = woo_gross - raw_analytics - basis - sum(row["adjustment_cents"] for row in bridge)
    require(not residual, "Signed bridge does not reconcile to the raw gap")
    return {"period": window.evidence(),
            "totals": {"store_gross_net_cents": woo_gross, "store_merchandise_net_cents": woo_net,
                       "analytics_raw_net_cents": raw_analytics, "raw_gap_cents": woo_gross - raw_analytics,
                       "merchandise_gap_cents": woo_net - raw_analytics, "shipping_and_tax_basis_cents": basis,
                       "unallocated_cents": residual, "store_paid_orders": sum(e.key.kind == "purchase" for e in in_store),
                       "store_refunds": sum(e.key.kind == "refund" for e in in_store), "analytics_events": len(in_analytics),
                       "review_rows": sum(row["state"] == "review" for row in rows)},
            "bridge": bridge, "details": rows,
            "basis_sources": [store_evidence(entry, window) | {"adjustment_cents": entry.gross - entry.merchandise}
                              for entry in in_store]}


def usd(value):
    sign = "-" if value < 0 else ""
    absolute = abs(value)
    return f"{sign}$" + f"{absolute // 100:,}.{absolute % 100:02d}"


def signed_usd(value):
    return ("+" if value > 0 else "") + usd(value)


def read_inputs(source):
    names = ("window.json", "woo-orders.json", "woo-refunds.json", "analytics-events.json")
    return [json.loads((source / name).read_text(encoding="utf-8-sig")) for name in names]


def run(source, output):
    report = reconcile(*read_inputs(source))
    from report import render_html
    markup = render_html(report)
    output.mkdir(parents=True, exist_ok=True)
    for name, content in [("audit.json", json.dumps(report, ensure_ascii=False, indent=2) + "\n"), ("audit.html", markup)]:
        (output / name).write_text(content, encoding="utf-8", newline="\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=HERE / "fixtures", help="Directory of the four JSON exports")
    parser.add_argument("--output", type=Path, default=HERE / "evidence", help="Directory for the offline report and audit JSON")
    args = parser.parse_args()
    try:
        filed = run(args.input, args.output)
    except (InputError, OSError, json.JSONDecodeError) as error:
        parser.exit(2, f"Audit stopped: {error}\n")
    totals = filed["totals"]
    print(f"Audit reconciled. Raw gap {usd(totals['raw_gap_cents'])}. "
          f"Unallocated {usd(totals['unallocated_cents'])}. {totals['review_rows']} rows need review.")
