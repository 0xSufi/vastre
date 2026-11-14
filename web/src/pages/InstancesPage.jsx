import React, { useState } from "react";
import { Link } from "react-router-dom";
import { api, usd } from "../lib/api.js";
import { usePoll } from "../lib/account.jsx";

const STATUS_PILL = {
  running: "p-ok",
  loading: "p-warn",
  stopped: "p-mute",
  exited: "p-stop",
  unknown: "p-stop",
  offline: "p-stop",
};

export function StatusPill({ status }) {
  const s = status || "pending";
  return <span className={`pill ${STATUS_PILL[s] || "p-mute"}`}>{s}</span>;
}

export default function InstancesPage() {
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);
  const { data, error: loadError, reload } = usePoll(() => api.instances(), 2000);
  const rows = data?.instances || [];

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
      <p className="sub">Storage bills while an instance exists, running or not. Destroy to stop all charges.</p>
      {(error || loadError) && <div className="err">{error || loadError}</div>}

      <div className="card scroll">
        <table>
          <thead>
            <tr>
              <th>ID</th><th>Status</th><th>GPU</th><th>Image</th>
              <th className="num">$/hr</th><th className="num">Spent</th>
              <th>Ports</th><th />
            </tr>
          </thead>
          <tbody>
            {rows.map((i) => (
              <tr key={i.id}>
                <td><Link to={`/instances/${i.id}`}>{i.id}</Link></td>
                <td><StatusPill status={i.actual_status} /></td>
                <td>{i.gpu_name} x{i.num_gpus}</td>
                <td>{i.image}</td>
                <td className="num">{usd(i.dph_total)}</td>
                <td className="num">{usd(i.cost_total, 8)}</td>
                <td>
                  {Object.entries(i.port_map || {}).map(([k, v]) => (
                    <div key={k}>{k} &rarr; {v}</div>
                  ))}
                </td>
                <td className="num">
                  <Link className="btn sm" to={`/instances/${i.id}`}>
                    {i.actual_status === "running" ? "Connect" : "Details"}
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
            ))}
          </tbody>
        </table>
        {!rows.length && <div className="empty">No instances. Rent one from Search.</div>}
      </div>
    </>
  );
}
