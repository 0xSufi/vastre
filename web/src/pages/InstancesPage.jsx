import React, { useState } from "react";
import { Link } from "react-router-dom";
import { api, usd } from "../lib/api.js";
import { usePoll } from "../lib/account.jsx";

const DOT = {
  running: "dot-run",
  loading: "dot-load",
  stopped: "dot-off",
  exited: "dot-bad",
  unknown: "dot-bad",
  offline: "dot-bad",
};

const WORD = {
  running: "running",
  loading: "starting",
  stopped: "stopped",
  exited: "crashed",
  unknown: "no heartbeat",
  offline: "host offline",
};

/** State as a colour and a shape first, a word second. */
export function StatusPill({ status }) {
  const s = status || "pending";
  return (
    <span className="state">
      <span className={`dot ${DOT[s] || "dot-off"}`} />
      {WORD[s] || s}
    </span>
  );
}

function contractLabel(i) {
  if (i.is_bid) return { text: `bid ${usd(i.bid_price)}`, cls: "p-warn" };
  if (i.is_reserved)
    return { text: `reserved −${Math.round(i.reserved_discount * 100)}%`, cls: "p-accent" };
  return { text: "on-demand", cls: "p-mute" };
}

export default function InstancesPage() {
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);
  const { data, error: loadError, reload } = usePoll(() => api.instances(), 2000);
  const rows = data?.instances || [];

  const burn = rows
    .filter((i) => i.actual_status === "running")
    .reduce((a, i) => a + Number(i.dph_total || 0), 0);
  const spent = rows.reduce((a, i) => a + Number(i.cost_total || 0), 0);

  async function act(id, fn) {
    setBusy(id);
    setError(null);
    try {
      await fn();
      await reload();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(null);
    }
  }

  return (
    <>
      <h1>Instances</h1>
      <p className="sub">
        Storage bills while an instance exists, running or not. Destroy it to
        stop every charge.
      </p>

      {(error || loadError) && <div className="err">{error || loadError}</div>}

      <div className="stat-row">
        <div className="stat">
          <div className="l">Active</div>
          <div className="v">{rows.filter((i) => i.actual_status === "running").length}</div>
        </div>
        <div className="stat">
          <div className="l">Burn rate</div>
          <div className="v" style={{ color: burn > 0 ? "var(--warn)" : undefined }}>
            {usd(burn)}<span style={{ fontSize: 13, color: "var(--ink-3)" }}>/hr</span>
          </div>
        </div>
        <div className="stat">
          <div className="l">Spent on these</div>
          <div className="v">{usd(spent, 6)}</div>
        </div>
      </div>

      <h2>Rentals</h2>
      <div className="panel scroll">
        <table>
          <thead>
            <tr>
              <th>State</th>
              <th>Hardware</th>
              <th>Running</th>
              <th>Contract</th>
              <th className="num">Rate</th>
              <th className="num">Spent</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {rows.map((i) => {
              const c = contractLabel(i);
              return (
                <tr key={i.id}>
                  <td><StatusPill status={i.actual_status} /></td>
                  <td>
                    <div className="gpu-cell">
                      <Link to={`/instances/${i.id}`} className="gpu-name">
                        {i.gpu_name} ×{i.num_gpus}
                      </Link>
                      <span className="gpu-sub">instance {i.id}</span>
                    </div>
                  </td>
                  <td>
                    <div className="gpu-cell">
                      <span style={{ fontSize: 12.5 }}>{i.label || i.image}</span>
                      <span className="gpu-sub">{i.image}</span>
                    </div>
                  </td>
                  <td><span className={`pill ${c.cls}`}>{c.text}</span></td>
                  <td className="num">
                    <div className="price">{usd(i.dph_total)}</div>
                    <div className="price-sub">per hour</div>
                  </td>
                  <td className="num mono">{usd(i.cost_total, 6)}</td>
                  <td className="num">
                    <Link className="btn sm" to={`/instances/${i.id}`}>
                      {i.actual_status === "running" ? "Connect" : "Open"}
                    </Link>{" "}
                    {i.intended_status === "running" ? (
                      <button className="sm ghost" disabled={busy === i.id}
                        onClick={() => act(i.id, () => api.manage(i.id, "stopped"))}>Stop</button>
                    ) : (
                      <button className="sm ghost" disabled={busy === i.id}
                        onClick={() => act(i.id, () => api.manage(i.id, "running"))}>Start</button>
                    )}{" "}
                    <button className="sm danger" disabled={busy === i.id}
                      onClick={() => act(i.id, () => api.destroy(i.id))}>Destroy</button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {!rows.length && (
          <div className="empty">
            No rentals yet. Pick a stack and some hardware on the Market page.
          </div>
        )}
      </div>
    </>
  );
}
