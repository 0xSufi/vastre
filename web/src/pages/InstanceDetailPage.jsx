import React from "react";
import { useParams, Link } from "react-router-dom";
import { api, usd } from "../lib/api.js";
import { usePoll } from "../lib/account.jsx";
import { StatusPill } from "./InstancesPage.jsx";

export default function InstanceDetailPage() {
  const { id } = useParams();
  const { data, error } = usePoll(() => api.instance(id), 2000, [id]);
  const { data: chargeData } = usePoll(() => api.charges(id), 4000, [id]);
  const inst = data?.instances;
  const charges = chargeData?.charges || [];

  const totals = charges.reduce((acc, c) => {
    acc[c.party] = (acc[c.party] || 0) + c.amount;
    return acc;
  }, {});
  const sum = Object.values(totals).reduce((a, b) => a + b, 0);

  if (error) return <div className="err">{error}</div>;
  if (!inst) return <div className="empty">Loading…</div>;

  return (
    <>
      <h1>Instance {inst.id} <StatusPill status={inst.actual_status} /></h1>
      <p className="sub"><Link to="/instances">&larr; all instances</Link></p>
      {inst.status_msg && <div className="err">{inst.status_msg}</div>}

      <div className="stat-row">
        <div className="stat"><div className="l">Rate (locked)</div><div className="v">{usd(inst.dph_total)}/hr</div></div>
        <div className="stat"><div className="l">Compute</div><div className="v">{usd(inst.cost_compute, 8)}</div></div>
        <div className="stat"><div className="l">Storage</div><div className="v">{usd(inst.cost_storage, 8)}</div></div>
        <div className="stat"><div className="l">Total spent</div><div className="v">{usd(inst.cost_total, 8)}</div></div>
      </div>

      <h2>Configuration</h2>
      <div className="card">
        <div className="kv">
          <div>Image</div><div>{inst.image}</div>
          <div>GPU</div><div>{inst.gpu_name} x{inst.num_gpus} (index {JSON.stringify(inst.gpu_idxs)})</div>
          <div>Disk</div><div>{inst.disk_gb} GB</div>
          <div>Intended state</div><div>{inst.intended_status}</div>
          <div>Created</div><div>{inst.created_at}</div>
          <div>Started</div><div>{inst.started_at || "-"}</div>
        </div>
      </div>

      <h2>Ports</h2>
      <div className="card scroll">
        <table>
          <thead><tr><th>Internal</th><th>External</th><th>Reachable at</th></tr></thead>
          <tbody>
            {Object.entries(inst.port_map || {}).map(([k, v]) => (
              <tr key={k}><td>{k}</td><td>{v}</td><td>{inst.ssh_host}:{v}</td></tr>
            ))}
          </tbody>
        </table>
        {!Object.keys(inst.port_map || {}).length && (
          <div className="empty">No ports mapped yet. The agent assigns them at launch.</div>
        )}
      </div>

      <h2>Ledger</h2>
      <div className="card">
        <div className="kv">
          <div>Rows</div><div>{charges.length}</div>
          <div>Renter</div><div>{usd(totals.renter || 0, 8)}</div>
          <div>Host</div><div>{usd(totals.host || 0, 8)}</div>
          <div>Platform</div><div>{usd(totals.platform || 0, 8)}</div>
          <div>Sum</div>
          <div>
            {usd(sum, 8)}{" "}
            <span className={`pill ${Math.abs(sum) < 1e-8 ? "p-ok" : "p-stop"}`}>
              {Math.abs(sum) < 1e-8 ? "balanced" : "imbalance"}
            </span>
          </div>
        </div>
      </div>
    </>
  );
}
