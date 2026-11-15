import React, { useState } from "react";
import { admin } from "../../lib/api.js";
import { usePoll } from "../../lib/account.jsx";
import { fmtTs } from "./TenantsTab.jsx";

/**
 * What operators have done.
 *
 * Readable by read-only admins on purpose: oversight that only the powerful
 * can perform is not oversight.
 */
export default function AuditTab() {
  const [filter, setFilter] = useState("");
  const { data, error } = usePoll(() => admin.audit("?limit=300"), 8000, []);
  const [open, setOpen] = useState(null);

  if (error) return <div className="err">{error}</div>;

  const entries = (data?.entries || []).filter((e) => {
    if (!filter) return true;
    const hay = `${e.actor} ${e.action} ${e.target} ${e.reason}`.toLowerCase();
    return hay.includes(filter.toLowerCase());
  });

  return (
    <>
      <div className="filter-bar">
        <input
          className="admin-search"
          placeholder="Filter by actor, action, target or reason…"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        />
        <span className="spacer" />
        <span className="admin-count">{entries.length} entries</span>
      </div>

      <div className="panel scroll">
        <table className="table">
          <thead>
            <tr>
              <th>When</th>
              <th>Who</th>
              <th>Did what</th>
              <th>To</th>
              <th>Why</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {entries.map((e) => (
              <tr key={e.id}>
                <td className="admin-dim">{fmtTs(e.ts)}</td>
                <td className="mono">{e.actor}</td>
                <td>
                  <span className={`pill ${actionPill(e.action)}`}>{e.action}</span>
                </td>
                <td className="mono admin-dim">{e.target || "—"}</td>
                <td className="audit-reason">{e.reason || <i>none given</i>}</td>
                <td className="admin-actions">
                  {e.before || e.after ? (
                    <button className="sm ghost" onClick={() => setOpen(e)}>
                      Detail
                    </button>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {entries.length === 0 ? (
          <div className="empty">
            {filter ? `Nothing matches “${filter}”.` : "No admin action has been taken yet."}
          </div>
        ) : null}
      </div>

      {open ? (
        <div className="modal-scrim" onMouseDown={(e) => e.target === e.currentTarget && setOpen(null)}>
          <div className="modal modal-wide">
            <h3 className="modal-title">{open.action}</h3>
            <div className="kv">
              <div>When</div>
              <div>{fmtTs(open.ts)}</div>
              <div>Actor</div>
              <div>{open.actor}</div>
              <div>Target</div>
              <div>{open.target || "—"}</div>
              <div>Reason</div>
              <div>{open.reason || "none given"}</div>
              {open.detail ? (
                <>
                  <div>Note</div>
                  <div>{open.detail}</div>
                </>
              ) : null}
            </div>
            <div className="diff">
              <div>
                <h4 className="admin-h4">Before</h4>
                <pre>{JSON.stringify(open.before, null, 2) || "—"}</pre>
              </div>
              <div>
                <h4 className="admin-h4">After</h4>
                <pre>{JSON.stringify(open.after, null, 2) || "—"}</pre>
              </div>
            </div>
            <div className="modal-actions">
              <button className="ghost" onClick={() => setOpen(null)}>
                Close
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </>
  );
}

const actionPill = (a) =>
  a?.endsWith(".destroy") || a?.endsWith(".delete")
    ? "p-stop"
    : a?.startsWith("grant.")
      ? "p-accent"
      : "p-warn";
