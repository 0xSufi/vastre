import React, { useState } from "react";
import { admin } from "../../lib/api.js";
import { usePoll } from "../../lib/account.jsx";
import ReasonDialog from "./ReasonDialog.jsx";
import { fmtTs } from "./TenantsTab.jsx";

/** Who has the keys, and who gave them out. */
export default function AccessTab({ readOnly, me }) {
  const { data, error, reload } = usePoll(() => admin.grants(), 10000, []);
  const [dialog, setDialog] = useState(null);
  const [email, setEmail] = useState("");
  const [write, setWrite] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState(null);

  const run = async (fn) => {
    setBusy(true);
    setFailure(null);
    try {
      await fn();
      setDialog(null);
      setEmail("");
      setWrite(false);
      reload();
    } catch (e) {
      setFailure(e.message);
    } finally {
      setBusy(false);
    }
  };

  if (error) return <div className="err">{error}</div>;

  const grants = data?.grants || [];
  const liveWriters = grants.filter((g) => g.live && !g.read_only).length;

  return (
    <>
      <div className="panel admin-section">
        <h3 className="admin-h3">Admin grants</h3>
        <p className="sub">
          Admin is a grant rather than a flag, so revoking it leaves the history
          of who gave it out intact. New grants can only look; write access is
          given deliberately.
        </p>
        <div className="scroll">
          <table className="table">
            <thead>
              <tr>
                <th>Account</th>
                <th>Access</th>
                <th>State</th>
                <th>Granted</th>
                <th>Note</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {grants.map((g) => (
                <tr key={g.id} className={g.live ? "" : "row-faded"}>
                  <td className="mono">
                    {g.email}
                    {g.email === me?.email ? (
                      <span className="admin-you">you</span>
                    ) : null}
                  </td>
                  <td>
                    <span className={g.read_only ? "pill p-mute" : "pill p-warn"}>
                      {g.read_only ? "read-only" : "write"}
                    </span>
                  </td>
                  <td>
                    {g.live ? (
                      <span className="pill p-ok">live</span>
                    ) : (
                      <span className="pill p-stop">revoked</span>
                    )}
                  </td>
                  <td className="admin-dim">
                    {fmtTs(g.created_at)}
                    {g.granted_by == null ? " · bootstrap" : ""}
                  </td>
                  <td className="admin-dim">{g.note}</td>
                  <td className="admin-actions">
                    {!readOnly && g.live ? (
                      <button
                        className="sm danger"
                        disabled={!g.read_only && liveWriters <= 1}
                        title={
                          !g.read_only && liveWriters <= 1
                            ? "The last write-capable admin cannot be revoked — the surface would become unreachable"
                            : undefined
                        }
                        onClick={() => setDialog({ kind: "revoke", grant: g })}
                      >
                        Revoke
                      </button>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {readOnly ? null : (
        <div className="panel admin-section">
          <h3 className="admin-h3">Grant admin</h3>
          <div className="row">
            <label className="field">
              <span className="modal-label">Existing account email</span>
              <input
                className="admin-search"
                placeholder="operator@example.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </label>
            <label className="check">
              <input
                type="checkbox"
                checked={write}
                onChange={(e) => setWrite(e.target.checked)}
              />
              Allow mutations
            </label>
            <button
              className="primary"
              disabled={!email.trim()}
              onClick={() => setDialog({ kind: "grant" })}
            >
              Grant
            </button>
          </div>
          <p className="modal-hint">
            The account must already exist. Admin is granted to someone, never
            created alongside them.
          </p>
        </div>
      )}

      {dialog?.kind === "grant" ? (
        <ReasonDialog
          title={`Give ${email} ${write ? "write" : "read-only"} admin?`}
          verb="Grant admin"
          danger={write}
          busy={busy}
          error={failure}
          onCancel={() => setDialog(null)}
          onConfirm={(reason) =>
            run(() => admin.grant({ email: email.trim(), read_only: !write, reason }))
          }
        >
          <p className="modal-body">
            {write
              ? "They will be able to see every tenant's balance, take machines off the market, adjust credit, and destroy anyone's rental."
              : "They will be able to see every tenant's balance and everything running on the platform, and change nothing."}
          </p>
        </ReasonDialog>
      ) : null}

      {dialog?.kind === "revoke" ? (
        <ReasonDialog
          title={`Revoke admin from ${dialog.grant.email}?`}
          verb="Revoke"
          danger
          busy={busy}
          error={failure}
          onCancel={() => setDialog(null)}
          onConfirm={(reason) => run(() => admin.revokeGrant(dialog.grant.user_id, reason))}
        >
          <p className="modal-body">
            The grant is marked revoked rather than deleted, so the record of who
            granted it and when survives.
          </p>
        </ReasonDialog>
      ) : null}
    </>
  );
}
