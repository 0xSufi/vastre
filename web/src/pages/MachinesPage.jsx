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
      <h1>Machines</h1>
      <p className="sub">Your hosted hardware. A machine must be online and verified before it earns.</p>
      {(error || loadError) && <div className="err">{error || loadError}</div>}

      <div className="card scroll">
        <table>
          <thead>
            <tr>
              <th>ID</th><th>Host</th><th>GPU</th><th className="num">DLPerf</th>
              <th className="num">Used</th><th>State</th><th className="num">$/GPU-hr</th><th />
            </tr>
          </thead>
          <tbody>
            {rows.map((m) => (
              <tr key={m.id}>
                <td>{m.id}</td>
                <td>{m.hostname}<div style={{ color: "var(--ink-3)" }}>{m.geolocation}</div></td>
                <td>{m.gpu_name} x{m.num_gpus}<div style={{ color: "var(--ink-3)" }}>
                  {(m.gpu_ram_mb / 1024).toFixed(0)}GB · CUDA {m.cuda_max_good}</div></td>
                <td className="num">{Number(m.dlperf).toFixed(1)}</td>
                <td className="num">{m.gpus_rented}/{m.num_gpus}</td>
                <td>
                  <span className={`pill ${m.online ? "p-ok" : "p-stop"}`}>{m.online ? "online" : "offline"}</span>{" "}
                  <span className={`pill ${m.verified ? "p-ok" : "p-warn"}`}>{m.verified ? "verified" : "unverified"}</span>{" "}
                  <span className={`pill ${m.listed ? "p-ok" : "p-mute"}`}>{m.listed ? "listed" : "unlisted"}</span>
                  {(m.unmet_requirements || []).map((r) => (
                    <div key={r} style={{ color: "var(--warn)", marginTop: 4 }}>{r}</div>
                  ))}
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
        {!rows.length && <div className="empty">No machines. Run the agent with a host API key.</div>}
      </div>
    </>
  );
}
