import React, { useState } from "react";
import { admin, usd } from "../../lib/api.js";
import { usePoll } from "../../lib/account.jsx";
import ReasonDialog from "./ReasonDialog.jsx";

/** Every machine, and — the point of the page — why each one is not selling. */
export default function FleetTab({ readOnly }) {
  const { data, error, reload } = usePoll(() => admin.machines(), 5000, []);
  const ghosts = usePoll(() => admin.ghosts(), 15000, []);
  const [dialog, setDialog] = useState(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState(null);
  const [onlyBlocked, setOnlyBlocked] = useState(false);

  const run = async (fn) => {
    setBusy(true);
    setFailure(null);
    try {
      await fn();
      setDialog(null);
      reload();
      ghosts.reload();
    } catch (e) {
      setFailure(e.message);
    } finally {
      setBusy(false);
    }
  };

  if (error) return <div className="err">{error}</div>;
  if (!data) return <div className="empty">Loading the fleet…</div>;

  // A row that has never been heard from and holds nothing is noise on this
  // page; the ghost panel below is where those belong.
  const interesting = data.machines.filter(
    (m) => m.online || m.gpus_rented > 0 || m.listed
  );
  const shown = onlyBlocked ? interesting.filter((m) => !m.sellable) : interesting;
  const blocked = interesting.filter((m) => !m.sellable).length;
  const online = interesting.filter((m) => m.online).length;

  return (
    <>
      <div className="filter-bar">
        <span className="admin-count">
          <b>{online}</b> online
          {" · "}
          {interesting.length - online} listed but not answering
          {" · "}
          {data.count} rows in total
          {blocked > 0 ? (
            <>
              {" · "}
              <span className="warn-inline">{blocked} not sellable</span>
            </>
          ) : null}
        </span>
        <span className="spacer" />
        <label className="check">
          <input
            type="checkbox"
            checked={onlyBlocked}
            onChange={(e) => setOnlyBlocked(e.target.checked)}
          />
          Only show blocked
        </label>
      </div>

      <div className="panel scroll">
        <table className="table">
          <thead>
            <tr>
              <th>Machine</th>
              <th>Host</th>
              <th className="num">GPUs</th>
              <th className="num">Price</th>
              <th>Market status</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {shown.map((m) => (
              <tr key={m.id}>
                <td>
                  <div className="gpu-cell">
                    <span className="gpu-name">{m.gpu_name}</span>
                    <span className="gpu-sub">
                      #{m.id} · {m.hostname || "unnamed"}
                      {m.geolocation ? ` · ${m.geolocation}` : ""}
                    </span>
                  </div>
                </td>
                <td className="mono admin-dim">{m.host}</td>
                <td className="num">
                  {m.gpus_rented}/{m.num_gpus}
                </td>
                <td className="num">{usd(m.dph_base, 3)}</td>
                <td>
                  {m.sellable ? (
                    <span className="pill p-ok">on the market</span>
                  ) : (
                    // Every failing check, not just the first: they occur
                    // together and fixing one at a time wastes a round trip.
                    <ul className="blocked-list">
                      {m.blocked_by.map((b, i) => (
                        <li key={i}>{b}</li>
                      ))}
                    </ul>
                  )}
                </td>
                <td className="admin-actions">
                  {readOnly ? null : (
                    <>
                      <button
                        className="sm ghost"
                        onClick={() =>
                          setDialog({
                            kind: "flags",
                            machine: m,
                            payload: { listed: !m.listed },
                            title: m.listed
                              ? `Take machine ${m.id} off the market?`
                              : `Put machine ${m.id} back on the market?`,
                            verb: m.listed ? "Unlist" : "List",
                          })
                        }
                      >
                        {m.listed ? "Unlist" : "List"}
                      </button>
                      {m.verified ? (
                        <button
                          className="sm ghost"
                          onClick={() =>
                            setDialog({
                              kind: "flags",
                              machine: m,
                              payload: { verified: false },
                              title: `Revoke verification for machine ${m.id}?`,
                              verb: "Unverify",
                            })
                          }
                        >
                          Unverify
                        </button>
                      ) : null}
                    </>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {shown.length === 0 ? (
          <div className="empty">
            {onlyBlocked ? "Every live machine is sellable." : "No live machines."}
          </div>
        ) : null}
      </div>

      <GhostPanel
        groups={ghosts.data?.groups || []}
        readOnly={readOnly}
        onRetire={(m) =>
          setDialog({
            kind: "retire",
            machine: m,
            title: `Retire machine row ${m.machine_id}?`,
            verb: "Retire",
          })
        }
      />

      {dialog ? (
        <ReasonDialog
          title={dialog.title}
          verb={dialog.verb}
          danger={dialog.kind === "retire"}
          busy={busy}
          error={failure}
          onCancel={() => {
            setDialog(null);
            setFailure(null);
          }}
          onConfirm={(reason) =>
            run(() =>
              dialog.kind === "retire"
                ? admin.retireMachine(dialog.machine.machine_id, reason)
                : admin.setFlags(dialog.machine.id, { ...dialog.payload, reason })
            )
          }
        >
          {dialog.kind === "retire" ? (
            <p className="modal-body">
              A row with billing history is kept and neutralised — unlisted,
              unverified, and its daemon key rotated so a stale agent cannot
              revive it. A row that never carried a rental is deleted.
            </p>
          ) : null}
        </ReasonDialog>
      ) : null}
    </>
  );
}

/** Duplicate rows for one physical box. */
function GhostPanel({ groups, readOnly, onRetire }) {
  if (groups.length === 0) return null;
  return (
    <div className="panel admin-section">
      <h3 className="admin-h3">Duplicate machine rows</h3>
      <p className="sub">
        One physical box registered more than once. The most recently seen row
        is the live one; the rest are left over from an agent that lost its
        state directory and registered again.
      </p>
      {groups.map((g) => (
        <div key={`${g.host_id}-${g.hostname}`} className="ghost-group">
          <div className="ghost-head">
            <b>{g.hostname}</b>
            <span className="admin-dim">
              {g.count} rows · keeping #{g.keep}
            </span>
          </div>
          <div className="scroll">
            <table className="table table-tight">
              <tbody>
                {g.duplicates.map((d) => (
                  <tr key={d.machine_id}>
                    <td className="mono">#{d.machine_id}</td>
                    <td>
                      {d.machine_id === g.keep ? (
                        <span className="pill p-ok">live</span>
                      ) : d.retirable ? (
                        <span className="pill p-mute">stale</span>
                      ) : (
                        <span className="pill p-warn">in use</span>
                      )}
                    </td>
                    <td className="admin-dim">
                      {d.last_seen_seconds == null
                        ? "never seen"
                        : `last seen ${fmtAgo(d.last_seen_seconds)}`}
                      {d.gpus_rented > 0 ? ` · ${d.gpus_rented} GPU rented` : ""}
                    </td>
                    <td className="admin-actions">
                      {!readOnly && d.retirable ? (
                        <button className="sm ghost" onClick={() => onRetire(d)}>
                          Retire
                        </button>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ))}
    </div>
  );
}

export function fmtAgo(seconds) {
  if (seconds == null) return "never";
  if (seconds < 90) return `${Math.round(seconds)}s ago`;
  if (seconds < 5400) return `${Math.round(seconds / 60)}m ago`;
  if (seconds < 172800) return `${Math.round(seconds / 3600)}h ago`;
  return `${Math.round(seconds / 86400)}d ago`;
}
