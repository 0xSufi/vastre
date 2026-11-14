import React, { useState } from "react";
import { api, usd } from "../lib/api.js";
import { usePoll, useAccount } from "../lib/account.jsx";
import CryptoTopUp from "./CryptoTopUp.jsx";

export default function BillingPage() {
  const [amount, setAmount] = useState("25.00");
  const [error, setError] = useState(null);
  const { refresh } = useAccount();
  const { data, error: loadError, reload } = usePoll(() => api.billing(), 2000);

  async function topUp() {
    setError(null);
    try {
      await api.addCredit(Number(amount));
      await Promise.all([reload(), refresh()]);
    } catch (e) { setError(e.message); }
  }

  const entries = data?.entries || [];
  return (
    <>
      <h1>Billing</h1>
      <p className="sub">
        Credit is prepaid and burned by the second. Everything stops the instant
        it reaches zero — there is no overdraft.
      </p>
      {(error || loadError) && <div className="err">{error || loadError}</div>}

      <div className="stat-row">
        <div className="stat"><div className="l">Credit</div><div className="v">{usd(data?.credit, 6)}</div></div>
        <div className="stat"><div className="l">Recent spend</div><div className="v">{usd(data?.recent_spend, 6)}</div></div>
        <div className="stat"><div className="l">Host earnings</div><div className="v">{usd(data?.earnings, 6)}</div></div>
      </div>

      <h2>Card top-up</h2>
      <div className="card">
        <div className="row">
          <div className="field">
            <label>Amount (Stripe test mode)</label>
            <input value={amount} onChange={(e) => setAmount(e.target.value)} style={{ width: 140 }} />
          </div>
          <button onClick={topUp}>Add credit</button>
        </div>
      </div>

      <CryptoTopUp />

      <h2>Ledger</h2>
      <div className="panel">
        {entries.slice(0, 40).map((e, idx) => (
          <div className="ledger-row" key={idx}>
            <span className="ledger-time">{new Date(e.ts).toLocaleTimeString()}</span>
            <span>
              {e.kind}
              {e.instance_id ? ` · instance ${e.instance_id}` : ""}
              <span className="appport" style={{ display: "block" }}>{e.note}</span>
            </span>
            <span className={`ledger-amt ${e.amount >= 0 ? "amt-pos" : "amt-neg"}`}>
              {e.amount >= 0 ? "+" : "−"}{Math.abs(e.amount).toFixed(8)}
            </span>
          </div>
        ))}
        {!entries.length && <div className="empty">Nothing billed yet.</div>}
      </div>
    </>
  );
}
