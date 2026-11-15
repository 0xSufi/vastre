import React, { useState } from "react";
import { admin, usd } from "../../lib/api.js";
import { usePoll } from "../../lib/account.jsx";
import ReasonDialog from "./ReasonDialog.jsx";
import { fmtAgo } from "./FleetTab.jsx";

/** Rentals that are costing someone money for nothing. */
export default function InstancesTab({ readOnly }) {
  const idle = usePoll(() => admin.idle(), 5000, []);
  const orphans = usePoll(() => admin.orphans(), 5000, []);
  const all = usePoll(() => admin.instances(), 5000, []);
  const [dialog, setDialog] = useState(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState(null);

  const reloadAll = () => {
    idle.reload();
    orphans.reload();
    all.reload();
  };

  /** Destroy is two calls: the first is refused and carries the settlement. */
  const askDestroy = async (inst) => {
    setFailure(null);
    try {
      const settlement = await admin.settlement(inst.id);
      setDialog({ kind: "destroy", inst, settlement });
    } catch (e) {
      setFailure(e.message);
    }
  };

  const run = async (fn) => {
    setBusy(true);
    setFailure(null);
    try {
      await fn();
      setDialog(null);
      reloadAll();
    } catch (e) {
      setFailure(e.message);
    } finally {
      setBusy(false);
    }
  };

  const rows = idle.data?.instances || [];
  const orphanRows = orphans.data?.instances || [];
  const live = (all.data?.instances || []).filter((i) => !i.destroyed_at);

  return (
    <>
      {failure && !dialog ? <div className="err">{failure}</div> : null}

      {orphanRows.length > 0 ? (
        <div className="panel admin-section">
          <h3 className="admin-h3">Billing with nothing behind it</h3>
          <p className="sub">
            Contracts still charging while no host is answering for them. A
            renter is paying for storage on a container that may not exist.
          </p>
          <div className="scroll">
            <table className="table table-tight">
              <tbody>
                {orphanRows.map((o) => (
                  <tr key={o.instance_id}>
                    <td>
                      <span className={`pill ${sevPill(o.severity)}`}>
                        {o.severity}
                      </span>
                    </td>
                    <td className="mono">#{o.instance_id}</td>
                    <td>{o.why}</td>
                    <td className="admin-dim">
                      {o.hostname || "—"}
                      {o.age_seconds != null ? ` · ${fmtAgo(o.age_seconds)}` : ""}
                    </td>
                    <td className="num">{usd(o.spent, 4)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : null}

      <div className="panel admin-section">
        <h3 className="admin-h3">Quiet GPUs</h3>
        <p className="sub">
          The meter charges a sleeping GPU exactly like a saturated one, and
          nothing else in the product surfaces that.
          {idle.data ? (
            <>
              {" "}
              Flagged after {Math.round(idle.data.idle_for_seconds / 60)} minutes
              of <i>continuous</i> idleness at or below {idle.data.threshold_pct}%
              — any GPU work at all resets the clock, so a long install never
              qualifies no matter how long it runs.
              {idle.data.no_telemetry > 0 ? (
                <>
                  {" "}
                  <span className="warn-inline">
                    {idle.data.no_telemetry} report no utilisation at all
                  </span>{" "}
                  — unknown, not idle.
                </>
              ) : null}
            </>
          ) : null}{" "}
          Rows without a confirmed idle stretch are shown as <b>quiet</b> rather
          than idle: worth watching, not worth acting on.
        </p>
        <div className="scroll">
          <table className="table">
            <thead>
              <tr>
                <th>Instance</th>
                <th>Renter</th>
                <th>Machine</th>
                <th className="num">Uptime</th>
                <th className="num">GPU</th>
                <th className="num">Idle for</th>
                <th className="num">Wasted</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.instance_id} className={r.known_idle ? "row-alert" : ""}>
                  <td>
                    <div className="gpu-cell">
                      <span className="gpu-name">#{r.instance_id}</span>
                      <span className="gpu-sub">{r.label || r.image}</span>
                    </div>
                  </td>
                  <td className="mono admin-dim">{r.renter}</td>
                  <td className="admin-dim">
                    {r.gpu_name} · {r.hostname}
                  </td>
                  <td className="num">{fmtDur(r.running_seconds)}</td>
                  <td className="num">
                    <UtilCell row={r} />
                  </td>
                  <td className="num">
                    {r.known_idle ? (
                      fmtDur(r.idle_seconds)
                    ) : (
                      <span className="pill p-warn">quiet</span>
                    )}
                  </td>
                  <td className="num">
                    {r.wasted == null ? (
                      <span className="admin-dim">—</span>
                    ) : (
                      <>
                        {usd(r.wasted, 4)}
                        <div className="gpu-sub">{usd(r.cost_per_idle_hour, 3)}/hr</div>
                      </>
                    )}
                  </td>
                  <td className="admin-actions">
                    {readOnly ? null : (
                      <>
                        <button
                          className="sm ghost"
                          onClick={() =>
                            setDialog({ kind: "stop", inst: { id: r.instance_id } })
                          }
                        >
                          Stop
                        </button>
                        <button
                          className="sm danger"
                          onClick={() => askDestroy({ id: r.instance_id })}
                        >
                          Destroy
                        </button>
                      </>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {rows.length === 0 ? (
          <div className="empty">
            Every rented GPU is doing something.
          </div>
        ) : null}
      </div>

      <div className="panel admin-section">
        <h3 className="admin-h3">All live rentals ({live.length})</h3>
        <div className="scroll">
          <table className="table table-tight">
            <tbody>
              {live.map((i) => (
                <tr key={i.id}>
                  <td className="mono">#{i.id}</td>
                  <td>
                    <span className={`pill ${statusPill(i.status)}`}>
                      {i.status || "no status"}
                    </span>
                  </td>
                  <td className="admin-dim">{i.renter}</td>
                  <td className="admin-dim">
                    {i.gpu_name} · {i.hostname}
                  </td>
                  <td className="admin-dim">{i.label || i.image}</td>
                  <td className="num">{usd(i.dph, 3)}/hr</td>
                  <td className="num">{usd(i.spent, 4)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {live.length === 0 ? <div className="empty">Nothing is rented.</div> : null}
      </div>

      {dialog?.kind === "stop" ? (
        <ReasonDialog
          title={`Stop instance ${dialog.inst.id}?`}
          verb="Stop it"
          busy={busy}
          error={failure}
          onCancel={() => setDialog(null)}
          onConfirm={(reason) => run(() => admin.stopInstance(dialog.inst.id, reason))}
        >
          <p className="modal-body">
            Compute stops billing immediately. The disk and everything on it
            survives, and the renter can start it again or copy their work off.
          </p>
        </ReasonDialog>
      ) : null}

      {dialog?.kind === "destroy" ? (
        <ReasonDialog
          title={`Destroy instance ${dialog.inst.id}?`}
          verb="Destroy it"
          danger
          busy={busy}
          error={failure}
          onCancel={() => setDialog(null)}
          onConfirm={(reason) =>
            run(() => admin.destroyInstance(dialog.inst.id, reason, true))
          }
        >
          <Settlement s={dialog.settlement} />
        </ReasonDialog>
      ) : null}
    </>
  );
}

/** What the operator is about to take, shown before they can agree to it. */
function Settlement({ s }) {
  return (
    <div className="settlement">
      <p className="modal-body">
        This ends someone else's rental. They are not asked.
      </p>
      <div className="kv">
        <div>Renter</div>
        <div>{s.renter}</div>
        <div>Running</div>
        <div>{s.machine}</div>
        <div>Workload</div>
        <div>{s.label || s.image}</div>
        <div>Uptime</div>
        <div>{fmtDur(s.running_seconds)}</div>
        <div>Billed so far</div>
        <div>{usd(s.spent_so_far, 6)}</div>
        <div>Refund to renter</div>
        <div>{usd(s.reserved_refund, 6)}</div>
        <div>Frees</div>
        <div>{s.frees_gpus} GPU</div>
      </div>
      {s.container_data_lost ? (
        <div className="warn-note">
          Everything written inside the container is lost. No volume is
          attached, so there is nothing to survive this.
        </div>
      ) : (
        <div className="modal-body">
          Volume #{s.volume_kept} stays and keeps its contents.
        </div>
      )}
    </div>
  );
}

function UtilCell({ row }) {
  if (row.gpu_util_pct == null) {
    return (
      <span className="pill p-mute" title="The agent has not reported utilisation">
        unknown
      </span>
    );
  }
  const idle = row.known_idle;
  return (
    <span className={idle ? "util util-idle" : "util"}>
      {row.gpu_util_pct.toFixed(0)}%
      {idle && row.holds_gpu_memory ? (
        <span className="util-note" title="A process is holding GPU memory but doing no work — paused or blocked, not absent">
          held
        </span>
      ) : null}
    </span>
  );
}

const sevPill = (s) =>
  s === "critical" ? "p-stop" : s === "warn" ? "p-warn" : "p-mute";

const statusPill = (s) =>
  s === "running" ? "p-ok" : s === "loading" ? "p-warn" : s ? "p-mute" : "p-stop";

export function fmtDur(seconds) {
  if (seconds == null) return "—";
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (h > 48) return `${Math.floor(h / 24)}d ${h % 24}h`;
  return h > 0 ? `${h}h ${m}m` : `${m}m`;
}
