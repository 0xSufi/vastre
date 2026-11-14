import React, { useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, usd } from "../lib/api.js";
import { usePoll, useAccount } from "../lib/account.jsx";

const EMPTY = { gpu_name: "", min_vram: "", max_price: "", verified: true };

const MODE_LABEL = { jupyter: "Jupyter + SSH", ssh: "SSH", entrypoint: "Entrypoint" };

/** The stack is one decision. It gets a strip, not a wall of boxes — the
 *  hardware you are choosing it for deserves the visual weight. */
function TemplateStrip({ templates, selected, onSelect, onClear }) {
  if (selected) {
    return (
      <div className="tpl-chosen">
        <span className={`pill mode-${selected.launch_mode}`}>
          {MODE_LABEL[selected.launch_mode]}
        </span>
        <div style={{ flex: 1, minWidth: 180 }}>
          <div className="tpl-name">{selected.name}</div>
          <div className="tpl-img">{selected.image}</div>
        </div>
        <span className="pill p-mute">{selected.recommended_disk_gb} GB disk</span>
        {selected.extra_filters && Object.keys(selected.extra_filters).length > 0 && (
          <span className="pill p-warn">filters hardware</span>
        )}
        <button className="sm ghost" onClick={onClear}>
          Change
        </button>
      </div>
    );
  }
  return (
    <>
      <h2 style={{ marginTop: 0 }}>1 — What are you running?</h2>
      <div className="tpl-strip">
        {templates.map((t) => (
          <button key={t.id} className="tpl-chip" onClick={() => onSelect(t)}>
            <span className={`pill mode-${t.launch_mode}`}>
              {MODE_LABEL[t.launch_mode]}
            </span>
            <span className="tpl-name">{t.name}</span>
            <span className="tpl-desc">{t.description}</span>
            <span className="tpl-img">{t.image}</span>
          </button>
        ))}
      </div>
    </>
  );
}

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
  const bestPerf = Math.max(1, ...offers.map((o) => o.dlperf_per_dphtotal || 0));

  async function rent(offer) {
    if (!template) {
      setError("Choose what to run first — it decides the image and how you connect.");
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
      <h1>Market</h1>
      <p className="sub">
        Live offers from online machines, ranked by deep-learning performance per
        dollar. Prices are set by hosts and move with supply.
      </p>

      {(error || loadError) && <div className="err">{error || loadError}</div>}

      <TemplateStrip
        templates={templates}
        selected={template}
        onSelect={setTemplate}
        onClear={() => setTemplate(null)}
      />

      <h2>{template ? "2 — Pick the hardware" : "Available now"}</h2>

      <div className="filter-bar">
        <div className="field">
          <label>GPU</label>
          <input
            placeholder="any"
            style={{ width: 150 }}
            value={filters.gpu_name}
            onChange={(e) => setFilters({ ...filters, gpu_name: e.target.value })}
          />
        </div>
        <div className="field">
          <label>Min VRAM</label>
          <input
            type="number"
            placeholder="GB"
            style={{ width: 92 }}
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
            style={{ width: 92 }}
            value={filters.max_price}
            onChange={(e) => setFilters({ ...filters, max_price: e.target.value })}
          />
        </div>
        <div className="field">
          <label>Verified</label>
          <select
            value={String(filters.verified)}
            onChange={(e) => setFilters({ ...filters, verified: e.target.value === "true" })}
          >
            <option value="true">only</option>
            <option value="false">include all</option>
          </select>
        </div>
        <button onClick={() => { setApplied(filters); reload(); }}>Apply</button>
        <button className="ghost" onClick={() => { setFilters(EMPTY); setApplied(EMPTY); }}>
          Reset
        </button>
        <span className="spacer" />
        <span className="appport">
          {offers.length} offer{offers.length === 1 ? "" : "s"}
        </span>
      </div>

      <div className="panel scroll">
        <table>
          <thead>
            <tr>
              <th />
              <th>GPU</th>
              <th className="num">VRAM</th>
              <th className="num">DLPerf</th>
              <th className="num">Price</th>
              <th className="num">Value</th>
              <th>Location</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {offers.map((o, i) => (
              <tr key={o.id}>
                <td className="rank">{i + 1}</td>
                <td>
                  <div className="gpu-cell">
                    <span className="gpu-name">
                      {o.num_gpus > 1 && `${o.num_gpus}× `}
                      {o.gpu_name}
                    </span>
                    <span className="gpu-sub">
                      machine {o.machine_id} · CUDA {o.cuda_max_good}
                      {!o.verified && " · unverified"}
                    </span>
                  </div>
                </td>
                <td className="num">{(o.gpu_ram / 1024).toFixed(0)} GB</td>
                <td className="num">{o.dlperf.toFixed(1)}</td>
                <td className="num">
                  <div className="price">{usd(o.dph_total)}</div>
                  <div className="price-sub">per hour</div>
                </td>
                <td>
                  <div className="perf-cell">
                    <div className="perf-bar">
                      <i style={{ width: `${(o.dlperf_per_dphtotal / bestPerf) * 100}%` }} />
                    </div>
                    <span className="perf-val">{o.dlperf_per_dphtotal.toFixed(0)}</span>
                  </div>
                </td>
                <td>
                  <div className="state">
                    <span className={`dot ${o.verified ? "dot-run" : "dot-load"}`} />
                    {o.geolocation || "unknown"}
                  </div>
                </td>
                <td className="num">
                  <button
                    className="sm"
                    disabled={renting === o.id || !template}
                    title={template ? "" : "Choose what to run first"}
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
            Nothing available. A machine has to be online, verified and listed,
            with a GPU free.
          </div>
        )}
      </div>
    </>
  );
}
