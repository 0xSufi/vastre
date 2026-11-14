import React, { useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, usd } from "../lib/api.js";
import { usePoll, useAccount } from "../lib/account.jsx";
import TemplatePicker from "./TemplatePicker.jsx";

const EMPTY = { gpu_name: "", min_vram: "", max_price: "", verified: true };

export default function SearchPage() {
  const [filters, setFilters] = useState(EMPTY);
  const [applied, setApplied] = useState(EMPTY);
  const [renting, setRenting] = useState(null);
  const [template, setTemplate] = useState(null);
  const [error, setError] = useState(null);
  const nav = useNavigate();
  const { refresh } = useAccount();

  const query = {};
  if (applied.gpu_name) query.gpu_name = { eq: applied.gpu_name };
  if (applied.min_vram) query.gpu_ram = { gte: Number(applied.min_vram) };
  if (applied.max_price) query.dph_total = { lte: Number(applied.max_price) };
  if (applied.verified) query.verified = { eq: true };
  // A template constrains which machines can run it at all.
  Object.assign(query, template?.extra_filters || {});

  const { data: tData } = usePoll(() => api.templates(), 0, []);
  const templates = tData?.templates || [];

  const { data, error: loadError, reload } = usePoll(
    () => api.offers(query),
    5000,
    [JSON.stringify(applied), JSON.stringify(template?.extra_filters || {}), template?.id]
  );
  const offers = data?.offers || [];

  async function rent(offer) {
    if (!template) {
      setError("Choose a template first — it decides what actually runs.");
      return;
    }
    setRenting(offer.id);
    setError(null);
    try {
      const res = await api.createInstance({
        machine_id: offer.machine_id,
        num_gpus: offer.num_gpus,
        template_id: template.id,
        disk_gb: template.recommended_disk_gb,
        label: `${template.name} on ${offer.gpu_name}`,
      });
      await refresh();
      nav(`/instances/${res.new_contract}`);
    } catch (e) {
      setError(e.message);
    } finally {
      setRenting(null);
    }
  }

  return (
    <>
      <h1>Search</h1>
      <p className="sub">
        Offers are synthesised from spare capacity on online machines. Ranked by
        DLPerf per dollar.
      </p>

      {(error || loadError) && <div className="err">{error || loadError}</div>}

      <TemplatePicker
        templates={templates}
        selected={template}
        onSelect={setTemplate}
        onClear={() => setTemplate(null)}
      />

      <div className="card">
        <div className="row">
          <div className="field">
            <label>GPU name</label>
            <input
              placeholder="any"
              value={filters.gpu_name}
              onChange={(e) => setFilters({ ...filters, gpu_name: e.target.value })}
            />
          </div>
          <div className="field">
            <label>Min VRAM (GB)</label>
            <input
              type="number"
              placeholder="any"
              style={{ width: 120 }}
              value={filters.min_vram}
              onChange={(e) => setFilters({ ...filters, min_vram: e.target.value })}
            />
          </div>
          <div className="field">
            <label>Max $/hr</label>
            <input
              type="number"
              step="0.01"
              placeholder="any"
              style={{ width: 120 }}
              value={filters.max_price}
              onChange={(e) => setFilters({ ...filters, max_price: e.target.value })}
            />
          </div>
          <div className="field">
            <label>Verified only</label>
            <select
              value={String(filters.verified)}
              onChange={(e) => setFilters({ ...filters, verified: e.target.value === "true" })}
            >
              <option value="true">yes</option>
              <option value="false">no</option>
            </select>
          </div>
          <button onClick={() => { setApplied(filters); reload(); }}>Apply</button>
          <button className="ghost" onClick={() => { setFilters(EMPTY); setApplied(EMPTY); }}>
            Reset
          </button>
        </div>
      </div>

      <div className="card scroll">
        <table>
          <thead>
            <tr>
              <th>Offer</th>
              <th>GPU</th>
              <th className="num">N</th>
              <th className="num">VRAM</th>
              <th className="num">DLPerf</th>
              <th className="num">$/hr</th>
              <th className="num">Perf/$</th>
              <th>Location</th>
              <th>Status</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {offers.map((o) => (
              <tr key={o.id}>
                <td>{o.id}</td>
                <td>{o.gpu_name}</td>
                <td className="num">{o.num_gpus}</td>
                <td className="num">{(o.gpu_ram / 1024).toFixed(0)} GB</td>
                <td className="num">{o.dlperf.toFixed(1)}</td>
                <td className="num">{usd(o.dph_total)}</td>
                <td className="num">{o.dlperf_per_dphtotal.toFixed(1)}</td>
                <td>{o.geolocation || "-"}</td>
                <td>
                  <span className={`pill ${o.verified ? "p-ok" : "p-warn"}`}>
                    {o.verified ? "verified" : "unverified"}
                  </span>
                </td>
                <td className="num">
                  <button
                    className="sm"
                    disabled={renting === o.id || !template}
                    title={template ? "" : "Choose a template first"}
                    onClick={() => rent(o)}
                  >
                    {renting === o.id ? "renting…" : "Rent"}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {!offers.length && (
          <div className="empty">
            No offers. A machine needs to be online, listed, and have spare GPUs.
          </div>
        )}
      </div>
    </>
  );
}
