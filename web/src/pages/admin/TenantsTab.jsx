import React, { useState } from "react";
import { admin, usd } from "../../lib/api.js";
import { usePoll } from "../../lib/account.jsx";
import ReasonDialog from "./ReasonDialog.jsx";

/** Accounts, what they are spending, and whether their books add up. */
export default function TenantsTab({ readOnly }) {
  const [q, setQ] = useState("");
  const { data, error, reload } = usePoll(() => admin.users(q), 8000, [q]);
  const [openId, setOpenId] = useState(null);

  if (error) return <div className="err">{error}</div>;

  return (
    <>
      <div className="filter-bar">
        <input
          className="admin-search"
          placeholder="Search by email…"
          value={q}
          onChange={(e) => setQ(e.target.value)}
        />
        <span className="spacer" />
        <span className="admin-count">{data ? `${data.count} accounts` : "…"}</span>
      </div>

      <div className="panel scroll">
        <table className="table">
          <thead>
            <tr>
              <th>Account</th>
              <th />
              <th className="num">Credit</th>
              <th className="num">Earnings</th>
              <th className="num">Renting</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {(data?.users || []).map((u) => (
              <tr key={u.id}>
                <td className="mono">{u.email}</td>
                <td>{u.is_host ? <span className="pill p-accent">host</span> : null}</td>
                <td className="num">{usd(u.credit, 4)}</td>
                <td className="num">{usd(u.earnings, 4)}</td>
                <td className="num">{u.live_instances || ""}</td>
                <td className="admin-actions">
                  <button className="sm ghost" onClick={() => setOpenId(u.id)}>
                    Open
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {data && data.users.length === 0 ? (
          <div className="empty">No account matches “{q}”.</div>
        ) : null}
      </div>

      {openId ? (
        <TenantDetail
          userId={openId}
          readOnly={readOnly}
          onClose={() => setOpenId(null)}
          onChanged={reload}
        />
      ) : null}
    </>
  );
}

function TenantDetail({ userId, readOnly, onClose, onChanged }) {
  const { data, error, reload } = usePoll(() => admin.user(userId), 5000, [userId]);
  const [adjusting, setAdjusting] = useState(false);
  const [amount, setAmount] = useState("");
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState(null);

  const apply = async (reason) => {
    setBusy(true);
    setFailure(null);
    try {
      await admin.adjustCredit(userId, amount, reason);
      setAdjusting(false);
      setAmount("");
      reload();
      onChanged();
    } catch (e) {
      setFailure(e.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="drawer-scrim" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <aside className="drawer">
        <header className="drawer-head">
          <h3>{data?.email || `Account ${userId}`}</h3>
          <button className="sm ghost" onClick={onClose}>
            Close
          </button>
        </header>

        {error ? <div className="err">{error}</div> : null}
        {!data ? (
          <div className="empty">Loading…</div>
        ) : (
          <>
            <div className="stat-row">
              <div className="stat">
                <div className="l">Credit</div>
                <div className="v">{usd(data.credit, 4)}</div>
              </div>
              <div className="stat">
                <div className="l">Burning</div>
                <div className="v">{usd(data.burn_rate_hourly, 4)}/hr</div>
              </div>
              <div className="stat">
                <div className="l">Lifetime spend</div>
                <div className="v">{usd(data.lifetime_spend, 2)}</div>
              </div>
            </div>

            {/* Showing the arithmetic beats asserting it: an operator can see
                that topups plus adjustments minus spend really is the balance. */}
            <div className={data.credit_reconciles ? "recon ok" : "recon bad"}>
              {data.credit_reconciles ? (
                <>
                  Balance reconciles: {usd(data.lifetime_topups, 2)} in
                  {data.lifetime_adjustments ? ` ${data.lifetime_adjustments > 0 ? "+" : "−"} ${usd(Math.abs(data.lifetime_adjustments), 2)} adjusted` : ""}{" "}
                  − {usd(data.lifetime_spend, 2)} spent = {usd(data.credit, 2)}
                </>
              ) : (
                <>
                  Balance does not reconcile against the ledger. Credit is{" "}
                  {usd(data.credit, 6)} but the entries account for{" "}
                  {usd(
                    data.lifetime_topups + data.lifetime_adjustments - data.lifetime_spend,
                    6
                  )}
                  .
                </>
              )}
            </div>

            <div className="kv admin-section">
              <div>Live instances</div>
              <div>{data.live_instances}</div>
              <div>Machines hosted</div>
              <div>{data.machines_hosted}</div>
              <div>Lifetime earned</div>
              <div>{usd(data.lifetime_earned, 4)}</div>
            </div>

            {readOnly ? null : (
              <div className="admin-section">
                <div className="row">
                  <label className="field">
                    <span className="modal-label">Adjust credit (USD)</span>
                    <input
                      className="admin-search"
                      placeholder="-5.00 or 12.50"
                      value={amount}
                      onChange={(e) => setAmount(e.target.value)}
                    />
                  </label>
                  <button
                    className="ghost"
                    disabled={!amount.trim()}
                    onClick={() => setAdjusting(true)}
                  >
                    Adjust
                  </button>
                </div>
                <p className="modal-hint">
                  Posted to the ledger as an adjustment, so it moves the balance
                  without counting as revenue.
                </p>
              </div>
            )}

            <h4 className="admin-h4">Recent ledger</h4>
            <div className="scroll">
              <table className="table table-tight">
                <tbody>
                  {(data.recent_ledger || []).map((e) => (
                    <tr key={e.id}>
                      <td className="admin-dim">{fmtTs(e.ts)}</td>
                      <td>
                        <span className="pill p-mute">{e.kind}</span>
                      </td>
                      <td className="admin-dim">
                        {e.instance_id ? `instance #${e.instance_id}` : e.note}
                      </td>
                      <td className={e.amount < 0 ? "num neg" : "num pos"}>
                        {e.amount < 0 ? "−" : "+"}
                        {usd(Math.abs(e.amount), 6).slice(1)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {(data.recent_ledger || []).length === 0 ? (
              <div className="empty">No ledger entries.</div>
            ) : null}
          </>
        )}

        {adjusting ? (
          <ReasonDialog
            title={`Adjust ${data?.email} by ${amount}?`}
            verb="Apply"
            danger={Number(amount) < 0}
            busy={busy}
            error={failure}
            onCancel={() => setAdjusting(false)}
            onConfirm={apply}
          >
            <p className="modal-body">
              {Number(amount) < 0
                ? "This takes money off a tenant's balance."
                : "This puts money onto a tenant's balance that nobody paid for."}
            </p>
          </ReasonDialog>
        ) : null}
      </aside>
    </div>
  );
}

export function fmtTs(ts) {
  if (!ts) return "—";
  return new Date(ts).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}
