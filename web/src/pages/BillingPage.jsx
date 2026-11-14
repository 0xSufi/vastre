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
      <p className="sub">Prepaid credit, burned per second. Charges stop the instant it reaches zero.</p>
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
      <div className="card scroll">
        <table>
          <thead><tr><th>When</th><th>Kind</th><th>Party</th><th className="num">Amount</th><th>Instance</th><th>Note</th></tr></thead>
          <tbody>
            {entries.slice(0, 60).map((e, idx) => (
              <tr key={idx}>
                <td>{new Date(e.ts).toLocaleTimeString()}</td>
                <td>{e.kind}</td>
                <td>{e.party}</td>
                <td className="num" style={{ color: e.amount < 0 ? "var(--stop)" : "var(--ok)" }}>
                  {e.amount >= 0 ? "+" : ""}{e.amount.toFixed(8)}
                </td>
                <td>{e.instance_id ?? "-"}</td>
                <td>{e.note}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {!entries.length && <div className="empty">No ledger entries yet.</div>}
      </div>
    </>
  );
}
