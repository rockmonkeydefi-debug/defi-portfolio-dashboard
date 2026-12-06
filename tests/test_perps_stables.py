"""Perp stablecoins (Landing 98a): _perps_stables_payload_from and
GET /api/trading/perps/stables - the stablecoins on each perps account,
shown at the top of the Perps page. DISPLAY ONLY: Dry powder, the complete
total, the snapshots and Telegram never read it (pinned below).

No network: the route test stubs the venue calls with functions that raise
and the refresh threads with no-ops. Fake wallet addresses and synthetic
numbers only; the TxFlow fixture is read, never regenerated.

web_portfolio spawns a background scheduler on non-__main__ import; we
neutralize threading.Thread.start during import (established pattern).
"""
import copy
import inspect
import json
import os
import re
import threading

import pytest

_orig_start = threading.Thread.start
threading.Thread.start = lambda self, *a, **k: None
try:
    import web_portfolio as wp
finally:
    threading.Thread.start = _orig_start

import portfolio_total

TX_FIX = os.path.join(os.path.dirname(__file__), "fixtures", "txflow", "clearinghouseState.json")
A = "0x" + "a" * 40
B = "0x" + "b" * 40
C = "0x" + "c" * 40
T = "0x" + "d" * 40
CONFIG = {A: {"label": "Alpha"}, B: {"label": "Bravo"}, C: {"label": "Charlie"},
          T: {"label": "Tango", "perp_venues": ["txflow"]}}
VISIBLE = {A.lower(), B.lower(), C.lower()}
NOW = "2026-12-05T20:00:00+00:00"


def hl_wallet(spot=None, perp=0.0, mode="unifiedAccount", positions=None, **extra):
    w = {"perp_account_value": perp, "open_perps": len(positions or []), "spot": spot or [],
         "positions": positions or [], "mode": mode, "open_orders": []}
    w.update(extra)
    return w


def usdc(amount, coin="USDC"):
    return {"coin": coin, "amount": amount, "price": 1.0, "value": amount}


def hl_pos(margin="100", szi="2"):
    return {"coin": "ETH", "szi": szi, "margin_used": margin}


def hl_state(wallets, fetched=NOW, error=None):
    return {"fetched_at": fetched, "wallets": wallets, "error": error}


def tx_fixture():
    with open(TX_FIX) as f:
        return json.load(f)


def tx_total(entries, fetched=NOW, error=None):
    return {"fetched_at": fetched, "error": error, "wallets": entries}


def tx_entry(state, label="Tango", stale=False):
    return {"label": label, "state": state, "fetched_at": NOW, "stale": stale, "error": None}


def build(hl=None, tx=None, visible=VISIBLE):
    return wp._perps_stables_payload_from(hl if hl is not None else hl_state({}), tx, CONFIG, visible)


def one(payload, venue):
    rows = [r for r in payload["rows"] if r["venue"] == venue]
    assert len(rows) == 1
    return rows[0]


# -- Hyperliquid ---------------------------------------------------------

def test_unified_account_balance_is_spot_stables_and_free_is_an_estimate():
    hl = hl_state({A: hl_wallet(spot=[usdc(5000), usdc(250, "USDT0"), {"coin": "HYPE", "amount": 10, "price": 30, "value": 300}],
                                perp=1200, positions=[hl_pos("400"), hl_pos("100", szi="-1")])})
    r = one(build(hl), "Hyperliquid")
    assert r["wallet_label"] == "Alpha"
    assert r["balance"] == 5250                  # USDC + USDT0; HYPE is not a stablecoin; perp is inside spot
    assert r["margin_used"] == 500 and r["free"] == 4750 and r["free_estimate"] is True
    assert r["open_positions"] == 2
    assert [c["coin"] for c in r["coins"]] == ["USDC", "USDT0"]
    assert r["notes"] == [] and r["stale"] is False


def test_portfolio_margin_counts_like_unified():
    r = one(build(hl_state({A: hl_wallet(spot=[usdc(100)], perp=999, mode="portfolioMargin")})), "Hyperliquid")
    assert r["balance"] == 100 and r["free"] == 100


def test_standard_account_adds_perp_account_value():
    hl = hl_state({A: hl_wallet(spot=[usdc(300)], perp=700, mode="disabled", positions=[hl_pos("200")])})
    r = one(build(hl), "Hyperliquid")
    assert r["balance"] == 1000 and r["margin_used"] == 200 and r["free"] == 800
    assert {"coin": "Perp account", "amount": 700} in r["coins"]


@pytest.mark.parametrize("mode", [None, "somethingNew"])
def test_unknown_mode_shows_spot_only_with_a_note_and_no_free(mode):
    r = one(build(hl_state({A: hl_wallet(spot=[usdc(300)], perp=700, mode=mode)})), "Hyperliquid")
    assert r["balance"] == 300 and r["free"] is None
    assert len(r["notes"]) == 1 and "$700.00 not included" in r["notes"][0]


def test_free_never_below_zero():
    r = one(build(hl_state({A: hl_wallet(spot=[usdc(50)], positions=[hl_pos("80")])})), "Hyperliquid")
    assert r["free"] == 0


def test_hidden_wallet_and_empty_wallet_are_left_out():
    hl = hl_state({A: hl_wallet(spot=[usdc(10)]),
                   B: hl_wallet(spot=[{"coin": "HYPE", "amount": 5, "price": 30, "value": 150}]),   # no stables, no perps
                   C: hl_wallet(spot=[usdc(20)])})
    labels = [r["wallet_label"] for r in build(hl, visible={A.lower()})["rows"]]
    assert labels == ["Alpha"]
    labels = [r["wallet_label"] for r in build(hl)["rows"]]
    assert labels == ["Alpha", "Charlie"]


def test_odd_numbers_are_skipped_not_counted():
    hl = hl_state({A: hl_wallet(spot=[usdc("abc"), usdc(float("nan")), usdc(-5), usdc(40), "junk"],
                                positions=[hl_pos("xyz"), "junk", hl_pos("10", szi="0")])})
    r = one(build(hl), "Hyperliquid")
    assert r["balance"] == 40 and r["margin_used"] == 0 and r["open_positions"] == 1


def test_stale_wallet_is_flagged():
    r = one(build(hl_state({A: hl_wallet(spot=[usdc(10)], stale=True, error="boom")})), "Hyperliquid")
    assert r["stale"] is True and any("Last refresh failed" in n for n in r["notes"])


@pytest.mark.parametrize("state,status", [
    ({"fetched_at": None, "wallets": {}, "error": None}, "loading"),
    ({"fetched_at": None, "wallets": {}, "error": "every wallet failed: " + A + ": HTTP 500"}, "error"),
])
def test_hl_venue_status_and_error_without_address(state, status):
    p = build(state)
    assert p["rows"] == []
    v = p["venues"][0]
    assert v["venue"] == "Hyperliquid" and v["status"] == status
    if status == "error":
        assert A not in v["error"] and "Alpha" in v["error"]


# -- TxFlow --------------------------------------------------------------

def test_txflow_from_recorded_reading():
    st = tx_fixture()
    r = one(build(tx=tx_total([tx_entry(st)])), "TxFlow")
    acct = float(st["marginSummary"]["accountValue"])
    used = float(st["marginSummary"]["totalMarginUsed"])
    assert r["balance"] == round(acct, 6) and r["margin_used"] == round(used, 6)
    assert r["free"] == round(float(st["withdrawable"]), 6) and r["free_estimate"] is False
    assert abs(r["free"] - (acct - used)) < 0.01      # TxFlow's own figure matches on the recording
    assert r["open_positions"] == 1 and r["wallet_label"] == "Tango"
    assert r["notes"] == []


def test_txflow_without_withdrawable_estimates_free():
    st = tx_fixture()
    del st["withdrawable"]
    r = one(build(tx=tx_total([tx_entry(st)])), "TxFlow")
    assert r["free_estimate"] is True
    assert r["free"] == round(float(st["marginSummary"]["accountValue"]) - float(st["marginSummary"]["totalMarginUsed"]), 6)


def test_txflow_withdraw_hold_is_a_note_not_balance():
    st = tx_fixture()
    st["accountValuePlusWithdrawHold"] = str(float(st["marginSummary"]["accountValue"]) + 125)
    r = one(build(tx=tx_total([tx_entry(st)])), "TxFlow")
    assert r["balance"] == round(float(st["marginSummary"]["accountValue"]), 6)
    assert r["notes"] == ["$125.00 held for a pending withdrawal (not in Balance)"]


def test_txflow_unread_and_odd_answers_are_not_counted():
    st = tx_fixture()
    st["marginSummary"] = {"accountValue": "n/a"}
    p = build(tx=tx_total([tx_entry(None, "One"), tx_entry(st, "Two")]))
    by = {r["wallet_label"]: r for r in p["rows"]}
    assert by["One"]["balance"] is None and by["One"]["notes"] == ["No TxFlow reading yet"]
    assert by["Two"]["balance"] is None and "No account value" in by["Two"]["notes"][0]
    assert p["totals"]["balance"] is None


def test_txflow_loading_and_none():
    p = build(tx=tx_total([], fetched=None))
    assert p["venues"][1] == {"venue": "TxFlow", "status": "loading", "as_of": None, "error": None}
    p = build(tx=None)
    assert [v["venue"] for v in p["venues"]] == ["Hyperliquid"]


# -- Totals --------------------------------------------------------------

def test_totals_add_both_venues_and_skip_none():
    hl = hl_state({A: hl_wallet(spot=[usdc(1000)], positions=[hl_pos("100")]),
                   C: hl_wallet(spot=[usdc(50)], perp=10, mode=None)})        # free None
    st = tx_fixture()
    p = build(hl, tx_total([tx_entry(st)]))
    acct = float(st["marginSummary"]["accountValue"])
    assert p["totals"]["balance"] == round(1050 + acct, 6)
    assert p["totals"]["free"] == round(900 + float(st["withdrawable"]), 6)
    assert p["totals"]["margin_used"] == round(100 + float(st["marginSummary"]["totalMarginUsed"]), 6)


def test_no_address_anywhere_in_the_payload():
    hl = hl_state({A: hl_wallet(spot=[usdc(10)]), C: hl_wallet(spot=[usdc(10)])}, error="x " + C)
    text = json.dumps(build(hl, tx_total([tx_entry(tx_fixture())])))
    assert not re.search(r'0x[0-9a-fA-F]{40}', text)


def test_inputs_are_not_changed():
    hl = hl_state({A: hl_wallet(spot=[usdc(10)], positions=[hl_pos()])})
    tx = tx_total([tx_entry(tx_fixture())])
    before = copy.deepcopy((hl, tx))
    build(hl, tx)
    assert (hl, tx) == before


# -- Route ---------------------------------------------------------------

@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(wp, "load_wallet_config", lambda: copy.deepcopy(CONFIG))
    monkeypatch.setattr(wp, "get_wallet_addresses", lambda: [A, C])
    monkeypatch.setattr(wp, "_spawn_hl_accounts_refresh_thread", lambda *a, **k: None)
    monkeypatch.setattr(wp, "_spawn_txflow_refresh_thread", lambda *a, **k: None)
    def boom(*a, **k):
        raise AssertionError("no venue call on the request path")
    monkeypatch.setattr(wp, "_hl_post", boom)
    monkeypatch.setattr(wp, "_txflow_post", boom)
    monkeypatch.setattr(wp, "_HL_ACCOUNTS_CACHE",
                        hl_state({A: hl_wallet(spot=[usdc(2000)], positions=[hl_pos("300")]),
                                  B: hl_wallet(spot=[usdc(99)])}))
    monkeypatch.setattr(wp, "_TXFLOW_CACHE", {"fetched_at": NOW, "error": None,
                                              "wallets": {T: {"state": tx_fixture(), "fetched_at": NOW}}})
    monkeypatch.setattr(wp, "get_password_hash", lambda: "x")
    wp.app.config["TESTING"] = True
    c = wp.app.test_client()
    with c.session_transaction() as s:
        s["authenticated"] = True
    return c


def test_route_reads_caches_only(client):
    resp = client.get("/api/trading/perps/stables")
    assert resp.status_code == 200
    body = resp.get_json()
    labels = [(r["venue"], r["wallet_label"]) for r in body["rows"]]
    assert labels == [("Hyperliquid", "Alpha"), ("TxFlow", "Tango")]     # Bravo is not a visible wallet
    assert body["rows"][0]["free"] == 1700
    assert not re.search(r'0x[0-9a-fA-F]{40}', resp.get_data(as_text=True))


def test_route_hides_a_hidden_txflow_wallet(client, monkeypatch):
    cfg = copy.deepcopy(CONFIG)
    cfg[T]["hidden"] = True
    monkeypatch.setattr(wp, "load_wallet_config", lambda: cfg)
    resp = client.get("/api/trading/perps/stables")
    body = resp.get_json()
    assert [r["venue"] for r in body["rows"]] == ["Hyperliquid"]
    assert [v["venue"] for v in body["venues"]] == ["Hyperliquid"]


# -- Display only: nothing that counts money reads it ---------------------

def test_dry_powder_total_snapshots_and_telegram_never_read_it():
    src = inspect.getsource(wp)
    names = ("_perps_stables_payload_from", "/api/trading/perps/stables")
    hits = [m.start() for n in names for m in re.finditer(re.escape(n), src)]
    # every mention sits inside the Landing 98a block itself
    start = src.index("# -- Perp stablecoins, display only (Landing 98a")
    end = src.index("@app.route('/api/wallets', methods=['GET'])")
    assert hits and all(start <= h < end for h in hits)
    assert "perps_stables" not in inspect.getsource(portfolio_total)
