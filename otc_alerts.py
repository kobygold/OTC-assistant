"""
otc_alerts.py - Price and volume alerts (no Qt: the app and the main server both use it).

An alert is kept in the shared data, per account: alerts/<account>/<id> =
  {"id", "ticker", "field": "last" | "bid" | "ask" | "volume", "cond": "ge" | "le" | "gt" | "lt",
   "value": a price, or for "volume" a ratio to the 30-day average volume (2.0: twice the average),
   "avg_volume": that average (the app reads it from its daily candles when the alert is made),
   "state": "active" | "triggered", "created", "by", and once fired "triggered_at", "triggered_value"}

The main server checks the active ones against the live Level 1 quotes (LAST_PRICE, BID_PRICE, ASK_PRICE,
TOTAL_VOLUME: today's volume so far), in the regular session only; one that fires is marked triggered
(once: compare-and-set) and its account's phones are told (Telegram), the apps beep.
"""

from otc_trade import fmt_price

PREFIX = "alerts/"
VOLUME_DAYS = 30            # the volume alert's average: the last 30 market days (today left out)
FIELDS = {"last": ("Last", "LAST_PRICE"), "bid": ("Bid", "BID_PRICE"), "ask": ("Ask", "ASK_PRICE"),
          "volume": ("Volume", "TOTAL_VOLUME")}
CONDS = {"ge": ("At or above", "≥"), "le": ("At or below", "≤"), "gt": ("Above", ">"), "lt": ("Below", "<")}


def threshold(a):
    """The number the live value is compared with: the price, or the volume (ratio x average)."""
    if a.get("field") == "volume":
        return (a.get("value") or 0) * (a.get("avg_volume") or 0)
    return a.get("value") or 0


def met(cond, now, level):
    return {"ge": now >= level - 1e-12, "le": now <= level + 1e-12, "gt": now > level + 1e-12,
            "lt": now < level - 1e-12}.get(cond, False)


def check(a, q):
    """Whether the active alert fires on the quote q (Level 1 fields): (True / False, the value now)."""
    if not isinstance(a, dict) or a.get("state") != "active" or a.get("field") not in FIELDS:
        return False, None
    now = q.get(FIELDS[a["field"]][1])
    if now is None or (a["field"] != "volume" and not now):
        return False, now
    if a["field"] == "volume" and not a.get("avg_volume"):
        return False, now
    return met(a.get("cond"), float(now), threshold(a)), now


def value_text(a, value=None):
    """The alert's value as shown: 0.0012, or 2.0x (the volume's ratio)."""
    v = a.get("value") if value is None else value
    return f"{v:.1f}x" if a.get("field") == "volume" else fmt_price(v)


def describe(a):
    """'Ask ≥ 0.0012', 'Volume ≥ 2.0x the 30-day average'."""
    name, sign = FIELDS.get(a.get("field"), ("?", ""))[0], CONDS.get(a.get("cond"), ("", "?"))[1]
    text = f"{name} {sign} {value_text(a)}"
    return text + (f" the {VOLUME_DAYS}-day average" if a.get("field") == "volume" else "")


def fired_text(a, now, account=""):
    """The phone's message of an alert that fired."""
    t = a.get("ticker", "?")
    acct = f" (account ...{account})" if account else ""
    if a.get("field") == "volume":
        avg = a.get("avg_volume") or 0
        ratio = f" = {now / avg:.1f}x" if avg else ""
        return (f"🔔 {t}: volume {CONDS[a['cond']][0].lower()} {value_text(a)} the {VOLUME_DAYS}-day average{acct}\n"
                f"Today so far: {int(now):,}{ratio} (average {int(avg):,})")
    return f"🔔 {t}: {FIELDS[a['field']][0]} {CONDS[a['cond']][0].lower()} {fmt_price(a['value'])}{acct}\nNow: {fmt_price(now)}"


# ---- the ATM trades' safety net (checked by the main server, on each quote and book) ----
# netwarn/<account>/<trade id> = {"ticker", "net", "shares", "told": [kinds], "texts": [the latest], "at"}: a trade's
# warnings told, once each for its safety net and stocks (a new safety net - a buy / sell order or its update - or
# another amount of stocks: they can come again)
NET_PREFIX = "netwarn/"
NET_VOLUME_X = 1.2          # the bids at the safety net or above: at least this many times our stocks
NET_HOLD_S = 5.0            # a low volume must last this long (a market maker refreshing its bid isn't a warning)


def net_owned(e):
    """(the ATM trade's safety net, its stocks owned) while it owns some, else None."""
    if not isinstance(e, dict) or e.get("state") not in ("buy_open", "bought", "sell_open"):
        return None
    shares = max(0, int(e.get("filled") or 0) - int(e.get("sold") or 0))
    net = e.get("safety-net")
    return (float(net), shares) if net and shares > 0 else None


def net_volume(bids, net):
    """The bids' size at the safety net or above (bids: [(market maker, price, size, ...)])."""
    return sum(int(r[2] or 0) for r in bids if r[1] is not None and r[1] >= net - 1e-12)


def net_warnings(e, bid, bids):
    """[(kind, text)] of the ATM trade's safety-net warnings now: "price" (the Bid at the safety net or below),
    "volume" (the bids there and above at most NET_VOLUME_X x our stocks) or "under" (less than our stocks)."""
    owned = net_owned(e)
    if owned is None:
        return []
    net, shares = owned
    t = e.get("ticker", "?")
    out = []
    if bid and bid <= net + 1e-12:
        out.append(("price", f"{t}: Bid price ({fmt_price(bid)}) reached our Safety-Net price ({fmt_price(net)}) - "
                             f"consider selling at a minimal loss on the Safety-Net"))
    if bids:
        vol = net_volume(bids, net)
        if vol < shares:
            out.append(("under", f"{t}: Safety-Net volume ({vol:,}) is less than our stocks ({shares:,}) - "
                                 f"consider selling to minimize loss"))
        elif vol <= NET_VOLUME_X * shares:
            out.append(("volume", f"{t}: Safety-Net volume ({vol:,}) is less than x{NET_VOLUME_X:g} of our stocks "
                                  f"({shares:,}) - consider selling at minimal loss"))
    return out
