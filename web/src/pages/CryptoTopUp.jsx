import React, { useState } from "react";
import { api, usd } from "../lib/api.js";
import { usePoll, useAccount } from "../lib/account.jsx";

const STATUS_PILL = {
  pending: "p-mute",
  detected: "p-warn",
  confirming: "p-warn",
  paid: "p-ok",
  underpaid: "p-stop",
  expired: "p-stop",
  cancelled: "p-mute",
};

const STATUS_TEXT = {
  pending: "Waiting for your transfer",
  detected: "Transaction seen, waiting for a block",
  confirming: "Confirming",
  paid: "Paid and credited",
  underpaid: "Less than the amount due arrived — contact support",
  expired: "Expired. Rates move, so a new quote is needed",
  cancelled: "Cancelled",
};

function Copy({ value, label = "Copy" }) {
  const [done, setDone] = useState(false);
  return (
    <button
      className="sm ghost copy"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(value);
          setDone(true);
          setTimeout(() => setDone(false), 1400);
        } catch {
          setDone(false);
        }
      }}
    >
      {done ? "Copied" : label}
    </button>
  );
}

function mmss(s) {
  const m = Math.floor((s || 0) / 60);
  return `${m}:${String((s || 0) % 60).padStart(2, "0")}`;
}

/** Open invoice: what to send, where, and how far along it is. */
function InvoiceView({ invoice, onDone }) {
  const { refresh } = useAccount();
  const { data } = usePoll(() => api.cryptoInvoice(invoice.id), 3000, [invoice.id]);
  const inv = data?.invoice || invoice;
  const done = ["paid", "expired", "cancelled"].includes(inv.status);

  React.useEffect(() => {
    if (inv.status === "paid") refresh();
  }, [inv.status, refresh]);

  return (
    <div className="card">
      <div className="row" style={{ justifyContent: "space-between", alignItems: "center" }}>
        <div>
          <span className={`pill ${STATUS_PILL[inv.status] || "p-mute"}`}>{inv.status}</span>{" "}
          <span style={{ color: "var(--ink-2)", fontSize: 13 }}>
            {STATUS_TEXT[inv.status]}
          </span>
        </div>
        {!done && (
          <span className="appport">expires in {mmss(inv.seconds_remaining)}</span>
        )}
      </div>

      {inv.status !== "paid" && inv.status !== "expired" && (
        <>
          <div className="connect-label" style={{ marginTop: 16 }}>
            Send exactly
          </div>
          <div className="connect-row">
            <code className="connect-cmd amount-due">
              {inv.amount_asset} {inv.asset}
            </code>
            <Copy value={inv.amount_asset} />
          </div>

          <div className="connect-label" style={{ marginTop: 14 }}>
            To this {inv.network} address
          </div>
          <div className="connect-row">
            <code className="connect-cmd">{inv.address}</code>
            <Copy value={inv.address} />
          </div>

          <div className="connect-row" style={{ marginTop: 10 }}>
            <a className="btn sm" href={inv.uri}>
              Open in wallet
            </a>
            <Copy value={inv.uri} label="Copy link" />
          </div>
        </>
      )}

      {(inv.status === "confirming" || inv.status === "detected") && (
        <div className="conf-bar" style={{ marginTop: 16 }}>
          {Array.from({ length: Math.max(1, inv.required_confirmations) }).map((_, i) => (
            <i key={i} className={i < inv.confirmations ? "on" : ""} />
          ))}
          <span className="appport" style={{ marginLeft: 8 }}>
            {inv.confirmations}/{inv.required_confirmations} confirmations
          </span>
        </div>
      )}

      {inv.status === "paid" && (
        <p className="sub" style={{ margin: "12px 0 0" }}>
          {usd(inv.amount_usd, 2)} added. Transaction{" "}
          <code>{(inv.txid || "").slice(0, 24)}</code>.
        </p>
      )}

      <div className="row" style={{ marginTop: 16 }}>
        {done ? (
          <button className="ghost" onClick={onDone}>
            Done
          </button>
        ) : (
          <button
            className="ghost"
            onClick={async () => {
              await api.cancelCryptoInvoice(inv.id);
              onDone();
            }}
          >
            Cancel
          </button>
        )}
      </div>
    </div>
  );
}

/** Asset first, then the network underneath it. USDC on Base and USDC on
 *  Solana are one asset with two rails, not two assets. */
export default function CryptoTopUp() {
  const [amount, setAmount] = useState("50");
  const [assetId, setAssetId] = useState("USDC");
  const [networkId, setNetworkId] = useState(null);
  const [invoice, setInvoice] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  const { data } = usePoll(() => api.cryptoAssets(), 0, []);
  const assets = data?.assets || [];
  const asset = assets.find((a) => a.id === assetId);
  const networks = asset?.networks || [];
  const network = networks.find((n) => n.id === networkId) || networks[0];

  async function create() {
    setBusy(true);
    setError(null);
    try {
      const res = await api.createCryptoInvoice({
        amount_usd: Number(amount),
        asset: assetId,
        network: network.id,
      });
      setInvoice(res.invoice);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  if (invoice) {
    return (
      <>
        <h2>Crypto top-up</h2>
        <InvoiceView invoice={invoice} onDone={() => setInvoice(null)} />
      </>
    );
  }

  return (
    <>
      <h2>Crypto top-up</h2>
      {error && <div className="err">{error}</div>}

      <div className="card">
        <div className="row" style={{ marginBottom: 16 }}>
          <div className="field">
            <label>Amount (USD)</label>
            <input
              value={amount}
              onChange={(e) => setAmount(e.target.value)}
              style={{ width: 120 }}
            />
          </div>
          <div className="quick-amounts">
            {[25, 50, 100, 250].map((v) => (
              <button key={v} className="sm ghost" onClick={() => setAmount(String(v))}>
                ${v}
              </button>
            ))}
          </div>
        </div>

        <div className="connect-label">1 — Pay with</div>
        <div className="asset-grid">
          {assets.map((a) => (
            <button
              key={a.id}
              className={`asset-card${a.id === assetId ? " sel" : ""}`}
              onClick={() => {
                setAssetId(a.id);
                setNetworkId(null);
              }}
            >
              <span className="asset-id">{a.id}</span>
              <span className="asset-label">{a.label}</span>
              {a.stable && <span className="pill p-ok">stable</span>}
            </button>
          ))}
        </div>

        {networks.length > 1 && (
          <>
            <div className="connect-label" style={{ marginTop: 18 }}>
              2 — Network
            </div>
            <div className="net-grid">
              {networks.map((n) => (
                <button
                  key={n.id}
                  className={`net-card${n.id === network?.id ? " sel" : ""}`}
                  onClick={() => setNetworkId(n.id)}
                >
                  <span className="net-label">{n.label}</span>
                  <span className="net-meta">
                    ~{n.eta_minutes} min · {n.confirmations} conf · fee ~${n.fee_usd}
                  </span>
                </button>
              ))}
            </div>
          </>
        )}

        <div className="row" style={{ marginTop: 18 }}>
          <button onClick={create} disabled={busy || !network || !Number(amount)}>
            {busy ? "Quoting…" : `Pay ${usd(Number(amount) || 0, 2)} in ${assetId}`}
          </button>
          {network && (
            <span className="appport">
              settles in about {network.eta_minutes} min
            </span>
          )}
        </div>

        {data && !data.rates_are_live && (
          <p className="sub" style={{ margin: "14px 0 0", color: "var(--warn)" }}>
            Rates are a static table as of {data.rates_as_of}, not a live feed.
            Quotes are locked for 15 minutes.
          </p>
        )}
      </div>
    </>
  );
}
