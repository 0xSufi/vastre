import React, { useState } from "react";
import { api, usd } from "../lib/api.js";
import { usePoll } from "../lib/account.jsx";

export default function MachinesPage() {
  const [error, setError] = useState(null);
  const [prices, setPrices] = useState({});
  const { data, error: loadError, reload } = usePoll(() => api.machines(), 3000);
  const rows = data?.machines || [];

  async function list(m) {
    setError(null);
    try {
      await api.listMachine(m.id, {
        dph_base: Number(prices[m.id] ?? m.dph_base ?? 0.1),
        storage_cost: m.storage_cost || 0.1,
        min_gpu: m.min_gpu || 1,
      });
      await reload();
    } catch (e) { setError(e.message); }
  }

  async function unlist(m) {
    setError(null);
    try { await api.unlistMachine(m.id); await reload(); }
    catch (e) { setError(e.message); }
  }

  return (
    <>
      <h1>Fleet</h1>
      <p className="sub">
        Hardware you host. A machine earns only while it is online, verified and
        listed — and it cannot be verified unless it can actually hand a GPU to
        a container.
      </p>
      {(error || loadError) && <div className="err">{error || loadError}</div>}

      <div className="panel scroll">
        <table>
          <thead>
            <tr>
              <th>State</th><th>Host</th><th>GPU</th>
              <th className="num">DLPerf</th><th className="num">In use</th>
              <th className="num">$/GPU-hr</th><th />
            </tr>
          </thead>
          <tbody>
            {rows.map((m) => (
              <tr key={m.id}>
                <td>
                  <div className="state">
                    <span className={`dot ${m.online ? (m.verified ? "dot-run" : "dot-load") : "dot-off"}`} />
                    {m.online ? (m.listed ? "earning" : "idle") : "offline"}
                  </div>
                  <div style={{ marginTop: 6, display: "flex", gap: 5, flexWrap: "wrap" }}>
                    <span className={`pill ${m.verified ? "p-ok" : "p-warn"}`}>
                      {m.verified ? "verified" : "unverified"}
                    </span>
                    {m.listed && <span className="pill p-accent">listed</span>}
                  </div>
                  {(m.unmet_requirements || []).map((r) => (
                    <div key={r} className="appport" style={{ color: "var(--warn)", marginTop: 5, whiteSpace: "normal", maxWidth: 240 }}>{r}</div>
                  ))}
                </td>
                <td>
                  <div className="gpu-cell">
                    <span className="gpu-name">{m.hostname}</span>
                    <span className="gpu-sub">{m.geolocation} · machine {m.id}</span>
                  </div>
                </td>
                <td>
                  <div className="gpu-cell">
                    <span className="gpu-name">{m.gpu_name} ×{m.num_gpus}</span>
                    <span className="gpu-sub">{(m.gpu_ram_mb / 1024).toFixed(0)} GB · CUDA {m.cuda_max_good}</span>
                  </div>
                </td>
                <td className="num">{Number(m.dlperf).toFixed(1)}</td>
                <td className="num">
                  <div className="perf-cell">
                    <div className="perf-bar">
                      <i style={{ width: `${(m.gpus_rented / Math.max(1, m.num_gpus)) * 100}%` }} />
                    </div>
                    <span className="perf-val">{m.gpus_rented}/{m.num_gpus}</span>
                  </div>
                </td>
                <td className="num">
                  <input style={{ width: 90 }} defaultValue={m.dph_base}
                    onChange={(e) => setPrices({ ...prices, [m.id]: e.target.value })} />
                </td>
                <td className="num">
                  <button className="sm" onClick={() => list(m)}>List</button>{" "}
                  <button className="sm ghost" onClick={() => unlist(m)}>Unlist</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {!rows.length && (
          <div className="empty">
            This account hosts no machines. Install the agent on a box with a
            GPU — <code>make fleet-install</code> — using this account's key.
          </div>
        )}
      </div>
    </>
  );
}
