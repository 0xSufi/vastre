"""Crypto top-up: quoting, the catalogue, and the settlement state machine.

Ported alongside the payment layer from the kicad-web bridge. The tests that
matter are the ones about money: quotes must never round down, and credit must
be applied exactly once per invoice no matter how often a provider reports it.
"""
import datetime as dt
import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app import crypto  # noqa: E402


# ------------------------------------------------------------------ quoting --
def test_quote_never_rounds_down():
    """Rounding down leaves every invoice short, which reads as underpaid."""
    # 1 USD of BTC at 118000 is 0.00000847457…; at 8dp that must ceil.
    q = crypto.quote_amount(Decimal("1"), Decimal("118000"), "BTC")
    assert Decimal(q) * Decimal("118000") >= Decimal("1")
    assert q == "0.00000848"


def test_stables_quote_at_parity():
    assert crypto.quote_amount(Decimal("50"), Decimal("1"), "USDC") == "50.00"
    assert crypto.quote_amount(Decimal("12.34"), Decimal("1"), "USDT") == "12.34"


@pytest.mark.parametrize(
    "asset,dp", [("BTC", 8), ("ETH", 6), ("SOL", 4), ("LTC", 6), ("DOGE", 2), ("USDC", 2)]
)
def test_each_asset_quotes_at_its_own_precision(asset, dp):
    q = crypto.quote_amount(Decimal("100"), crypto.usd_per_unit(asset), asset)
    assert len(q.split(".")[1]) == dp


def test_a_non_positive_rate_is_rejected_rather_than_emitting_infinity():
    with pytest.raises(ValueError):
        crypto.quote_amount(Decimal("10"), Decimal("0"), "BTC")
    with pytest.raises(ValueError):
        crypto.quote_amount(Decimal("10"), Decimal("-1"), "BTC")


def test_covering_amount_is_always_at_least_the_usd_asked_for():
    for asset in crypto.ASSET_IDS:
        rate = crypto.usd_per_unit(asset)
        for usd in ("1", "7.77", "50", "999.99"):
            q = Decimal(crypto.quote_amount(Decimal(usd), rate, asset))
            assert q * rate >= Decimal(usd), f"{asset} at ${usd} would be underpaid"


# ---------------------------------------------------------------- catalogue --
def test_every_asset_has_at_least_one_rail():
    assert crypto.ASSETS
    for a in crypto.ASSETS:
        assert a["networks"], f"{a['id']} has no network"


def test_every_asset_has_a_rate():
    for a in crypto.ASSETS:
        assert crypto.usd_per_unit(a["id"]) > 0


def test_stablecoins_are_marked_and_priced_at_one():
    for a in crypto.ASSETS:
        if a["stable"]:
            assert crypto.usd_per_unit(a["id"]) == 1


def test_usdc_is_one_asset_with_several_rails():
    """The picker's whole premise: rails are not separate assets."""
    usdc = crypto.find_asset("USDC")
    rails = {n["id"] for n in usdc["networks"]}
    assert {"ethereum", "base", "solana"} <= rails


def test_unknown_asset_and_network_resolve_to_none():
    assert crypto.find_asset("DOGECOIN2") is None
    assert crypto.find_network(crypto.find_asset("SOL"), "ethereum") is None


# --------------------------------------------------------------- deep links --
def test_wallet_uris_match_their_rail():
    assert crypto.payment_uri("BTC", "bitcoin", "bc1qx", "0.001").startswith("bitcoin:")
    assert crypto.payment_uri("LTC", "litecoin", "ltc1", "1.0").startswith("litecoin:")
    assert crypto.payment_uri("SOL", "solana", "So1", "5").startswith("solana:")
    assert crypto.payment_uri("ETH", "ethereum", "0xab", "0.5").startswith("ethereum:")


def test_lightning_invoice_is_its_own_uri():
    """A bolt11 string is already a payment request; wrapping it breaks wallets."""
    bolt = "lnbc1abcdefmockinvoice"
    assert crypto.payment_uri("BTC", "lightning", bolt, "0.001") == bolt


def test_erc20_uri_carries_the_token():
    uri = crypto.payment_uri("USDC", "ethereum", "0xabc", "50.00")
    assert "token=USDC" in uri


# ---------------------------------------------------------- state machine ---
class FakeInvoice:
    """Minimal stand-in with the fields the provider touches."""

    def __init__(self, required=1, ttl_minutes=15):
        now = dt.datetime.now(dt.timezone.utc)
        self.id = "inv_test"
        self.created_at = now
        self.expires_at = now + dt.timedelta(minutes=ttl_minutes)
        self.status = "pending"
        self.confirmations = 0
        self.required_confirmations = required
        self.txid = None
        self.received_amount = None
        self.amount_asset = "50.00"


def at(inv, seconds):
    return inv.created_at + dt.timedelta(seconds=seconds)


def test_invoice_progresses_pending_to_paid():
    p = crypto.MockProvider(paid_after_seconds=20, confirm_every_seconds=3)
    inv = FakeInvoice(required=1)

    p.advance(inv, at(inv, 5))
    assert inv.status == "pending"
    p.advance(inv, at(inv, 21))
    assert inv.status == "detected"
    p.advance(inv, at(inv, 24))
    assert inv.status == "paid"
    assert inv.confirmations == 1
    assert inv.txid


def test_multi_confirmation_rail_waits_for_all_of_them():
    p = crypto.MockProvider(paid_after_seconds=10, confirm_every_seconds=3)
    inv = FakeInvoice(required=6)
    p.advance(inv, at(inv, 16))
    assert inv.status == "confirming" and inv.confirmations < 6
    p.advance(inv, at(inv, 40))
    assert inv.status == "paid" and inv.confirmations == 6


def test_unpaid_invoice_expires():
    p = crypto.MockProvider(paid_after_seconds=99999)
    inv = FakeInvoice(ttl_minutes=1)
    p.advance(inv, at(inv, 120))
    assert inv.status == "expired"


def test_a_paid_invoice_is_terminal():
    """Once paid, nothing may move it back — that would re-open crediting."""
    p = crypto.MockProvider(paid_after_seconds=5, confirm_every_seconds=1)
    inv = FakeInvoice(required=1)
    p.advance(inv, at(inv, 10))
    assert inv.status == "paid"
    p.advance(inv, at(inv, 100000))
    assert inv.status == "paid"


def test_cancelled_invoice_is_terminal():
    p = crypto.MockProvider(paid_after_seconds=1)
    inv = FakeInvoice()
    inv.status = "cancelled"
    p.advance(inv, at(inv, 500))
    assert inv.status == "cancelled"


def test_addresses_look_like_their_chain():
    assert crypto.mock_address("BTC", "bitcoin", "seed123").startswith("bc1q")
    assert crypto.mock_address("BTC", "lightning", "seed123").startswith("lnbc1")
    assert crypto.mock_address("USDC", "ethereum", "seed123").startswith("0x")
    assert len(crypto.mock_address("USDC", "ethereum", "seed123")) == 42


def test_invoice_ids_are_unique():
    ids = {crypto.new_invoice_id() for _ in range(200)}
    assert len(ids) == 200
