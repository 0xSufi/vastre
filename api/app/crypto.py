"""Crypto top-ups: asset/network catalogue, quoting, and a provider seam.

Ported from the kicad-web bridge (`bridge/src/payments.ts`), keeping its two
load-bearing decisions:

  * The user picks an **asset** first and a **network** underneath it. USDC on
    Ethereum, Base and Solana is one asset with three settlement rails, not
    three assets. Single-rail assets skip the second step.

  * Nothing here trusts the client. An invoice is a *request to pay*; only a
    provider confirmation may move money, and the credit is applied exactly
    once per invoice id. The browser cannot mint credit.
"""
import datetime as dt
import secrets
from decimal import ROUND_CEILING, Decimal

# ---------------------------------------------------------------- catalogue --
# Order matters: this is the order the picker renders.
ASSETS = [
    {
        "id": "BTC", "label": "Bitcoin", "stable": False,
        "networks": [
            {"id": "lightning", "label": "Lightning", "confirmations": 0, "eta_minutes": 1, "fee_usd": 0.01},
            {"id": "bitcoin", "label": "Bitcoin", "confirmations": 2, "eta_minutes": 20, "fee_usd": 1.50},
        ],
    },
    {
        "id": "ETH", "label": "Ethereum", "stable": False,
        "networks": [
            {"id": "ethereum", "label": "Ethereum", "confirmations": 12, "eta_minutes": 3, "fee_usd": 1.20},
            {"id": "arbitrum", "label": "Arbitrum", "confirmations": 1, "eta_minutes": 1, "fee_usd": 0.05},
            {"id": "base", "label": "Base", "confirmations": 1, "eta_minutes": 1, "fee_usd": 0.03},
        ],
    },
    {
        "id": "USDC", "label": "USD Coin", "stable": True,
        "networks": [
            {"id": "ethereum", "label": "Ethereum", "confirmations": 12, "eta_minutes": 3, "fee_usd": 2.00},
            {"id": "arbitrum", "label": "Arbitrum", "confirmations": 1, "eta_minutes": 1, "fee_usd": 0.05},
            {"id": "base", "label": "Base", "confirmations": 1, "eta_minutes": 1, "fee_usd": 0.03},
            {"id": "polygon", "label": "Polygon", "confirmations": 30, "eta_minutes": 2, "fee_usd": 0.01},
            {"id": "solana", "label": "Solana", "confirmations": 1, "eta_minutes": 1, "fee_usd": 0.01},
        ],
    },
    {
        "id": "USDT", "label": "Tether", "stable": True,
        "networks": [
            {"id": "ethereum", "label": "Ethereum", "confirmations": 12, "eta_minutes": 3, "fee_usd": 2.00},
            {"id": "tron", "label": "Tron", "confirmations": 19, "eta_minutes": 2, "fee_usd": 1.00},
            {"id": "arbitrum", "label": "Arbitrum", "confirmations": 1, "eta_minutes": 1, "fee_usd": 0.05},
            {"id": "polygon", "label": "Polygon", "confirmations": 30, "eta_minutes": 2, "fee_usd": 0.01},
            {"id": "solana", "label": "Solana", "confirmations": 1, "eta_minutes": 1, "fee_usd": 0.01},
        ],
    },
    {
        "id": "SOL", "label": "Solana", "stable": False,
        "networks": [{"id": "solana", "label": "Solana", "confirmations": 1, "eta_minutes": 1, "fee_usd": 0.01}],
    },
    {
        "id": "LTC", "label": "Litecoin", "stable": False,
        "networks": [{"id": "litecoin", "label": "Litecoin", "confirmations": 6, "eta_minutes": 15, "fee_usd": 0.02}],
    },
    {
        "id": "DOGE", "label": "Dogecoin", "stable": False,
        "networks": [{"id": "dogecoin", "label": "Dogecoin", "confirmations": 6, "eta_minutes": 6, "fee_usd": 0.05}],
    },
]

ASSET_IDS = [a["id"] for a in ASSETS]


def find_asset(asset_id: str) -> dict | None:
    return next((a for a in ASSETS if a["id"] == asset_id), None)


def find_network(asset: dict, network_id: str) -> dict | None:
    return next((n for n in asset["networks"] if n["id"] == network_id), None)


# -------------------------------------------------------------------- rates --
# A real deployment MUST plug a live source in here: a stale quote is how you
# lose money on a volatile rail. The static table exists so the flow runs
# offline, and carries its own as-of date so staleness is visible rather than
# silently trusted.
STATIC_RATES_AS_OF = "2026-08-14"

STATIC_RATES: dict[str, Decimal] = {
    "BTC": Decimal("118000"),
    "ETH": Decimal("4200"),
    "SOL": Decimal("210"),
    "LTC": Decimal("95"),
    "DOGE": Decimal("0.24"),
    "USDC": Decimal("1"),
    "USDT": Decimal("1"),
}

# Decimal places a wallet will accept for each asset.
DECIMALS = {"BTC": 8, "ETH": 6, "SOL": 4, "LTC": 6, "DOGE": 2, "USDC": 2, "USDT": 2}


def usd_per_unit(asset_id: str) -> Decimal:
    rate = STATIC_RATES.get(asset_id)
    if not rate or rate <= 0:
        raise ValueError(f"no usable rate for {asset_id}")
    return rate


def quote_amount(usd: Decimal, rate_usd: Decimal, asset_id: str) -> str:
    """Convert USD to the asset's own units, rounding **up**.

    Rounding down would leave every invoice a fraction short, which the
    provider reports as `underpaid` and a human then has to reconcile.
    """
    if rate_usd <= 0:
        raise ValueError("rate must be positive")
    dp = DECIMALS.get(asset_id, 8)
    units = Decimal(usd) / rate_usd
    quantum = Decimal(1).scaleb(-dp)
    return str(units.quantize(quantum, rounding=ROUND_CEILING))


def payment_uri(asset_id: str, network: str, address: str, amount: str) -> str:
    """Wallet deep link for the chosen rail."""
    if asset_id == "BTC" and network == "lightning":
        return address  # bolt11 invoice is itself the URI
    if asset_id == "BTC":
        return f"bitcoin:{address}?amount={amount}"
    if asset_id == "LTC":
        return f"litecoin:{address}?amount={amount}"
    if asset_id == "DOGE":
        return f"dogecoin:{address}?amount={amount}"
    if asset_id == "SOL" or network == "solana":
        return f"solana:{address}?amount={amount}&spl-token={asset_id}"
    if asset_id == "ETH":
        return f"ethereum:{address}?value={amount}"
    return f"ethereum:{address}?value={amount}&token={asset_id}"  # ERC-20


# ----------------------------------------------------------------- provider --
INVOICE_TTL_MINUTES = 15

# pending    address issued, nothing seen
# detected   tx seen, not yet in a block
# confirming included, below the confirmation bar
# paid       credited
# underpaid  received less than due; needs a human
# expired / cancelled
TERMINAL = ("paid", "expired", "cancelled", "underpaid")


def mock_address(asset_id: str, network: str, seed: str) -> str:
    tail = "".join(c for c in seed if c.isalnum())[-16:].ljust(16, "0")
    if asset_id == "BTC" and network == "lightning":
        return f"lnbc1{tail}mockinvoice"
    if asset_id == "BTC":
        return f"bc1q{tail}mock"
    if asset_id == "LTC":
        return f"ltc1q{tail}mock"
    if asset_id == "DOGE":
        return f"D{tail}mockaddress"
    if network == "solana" or asset_id == "SOL":
        return f"So1{tail}MockSolAddr"
    return "0x" + tail.ljust(40, "0")[:40]


def new_invoice_id() -> str:
    return f"inv_{secrets.token_hex(8)}"


class MockProvider:
    """Deterministic provider that runs the real state machine on a clock.

    It exists so the whole flow — quote, address, countdown, confirmation
    steps, credit release — is exercisable with no payment credentials. Swap it
    for a real provider by implementing `advance` against chain data; nothing
    above this class knows the difference.
    """

    name = "mock"

    def __init__(self, paid_after_seconds: int = 20, confirm_every_seconds: int = 3):
        self.paid_after = paid_after_seconds
        self.confirm_every = confirm_every_seconds

    def advance(self, inv, now: dt.datetime) -> None:
        """Move one invoice to where its age says it should be."""
        if inv.status in TERMINAL:
            return
        created = inv.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=dt.timezone.utc)
        expires = inv.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=dt.timezone.utc)

        age = (now - created).total_seconds()
        if now > expires and age < self.paid_after:
            inv.status = "expired"
            return
        if age < self.paid_after:
            return

        need = max(1, inv.required_confirmations)
        done = int((age - self.paid_after) // self.confirm_every)
        inv.confirmations = min(need, done)
        inv.txid = inv.txid or f"mocktx_{inv.id}"
        inv.received_amount = inv.received_amount or inv.amount_asset
        if inv.confirmations >= need:
            inv.status = "paid"
        elif inv.confirmations > 0:
            inv.status = "confirming"
        else:
            inv.status = "detected"
