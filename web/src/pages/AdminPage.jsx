import React, { useState } from "react";
import { admin, usd } from "../lib/api.js";
import { usePoll } from "../lib/account.jsx";
import { useAdmin } from "../lib/admin.jsx";
import FleetTab from "./admin/FleetTab.jsx";
import TenantsTab from "./admin/TenantsTab.jsx";
import InstancesTab from "./admin/InstancesTab.jsx";
import AuditTab from "./admin/AuditTab.jsx";
import AccessTab from "./admin/AccessTab.jsx";

const TABS = [
  ["overview", "Overview"],
  ["instances", "Rentals"],
  ["fleet", "Fleet"],
  ["tenants", "Tenants"],
  ["audit", "Audit log"],
  ["access", "Access"],
];

export default function AdminPage() {
  const { grant, checked } = useAdmin();
  const [tab, setTab] = useState("overview");

  // The API 404s this whole surface for a normal key, and the console honours
  // that: no explanation, no "you are not an admin", nothing that confirms
  // there was anything here to find.
  if (!checked) return <div className="empty">…</div>;
  if (!grant) {
    return (
      <>
        <h1 className="h1">Not found</h1>
        <p className="sub">There is nothing at this address.</p>
      </>
    );
  }

  const readOnly = grant.grant.read_only;

  return (
    <>
      <div className="admin-head">
        <div>
          <h1 className="h1">Operations</h1>
          <p className="sub">
            Signed in as {grant.email}.{" "}
            {readOnly
              ? "This grant is read-only: everything here is visible and nothing is changeable."
              : "This grant can change things. Every change is recorded against your account with the reason you give."}
          </p>
        </div>
        {readOnly ? <span className="pill p-mute">read-only</span> : null}
      </div>

      <nav className="tabs">
        {TABS.map(([id, label]) => (
          <button
            key={id}
            className={tab === id ? "tab tab-on" : "tab"}
            onClick={() => setTab(id)}
          >
            {label}
          </button>
        ))}
      </nav>

      {tab === "overview" && <Overview onJump={setTab} />}
      {tab === "instances" && <InstancesTab readOnly={readOnly} />}
      {tab === "fleet" && <FleetTab readOnly={readOnly} />}
      {tab === "tenants" && <TenantsTab readOnly={readOnly} />}
      {tab === "audit" && <AuditTab />}
      {tab === "access" && <AccessTab readOnly={readOnly} me={grant} />}
    </>
  );
}

/** Is anything wrong right now, and what is the platform doing. */
function Overview({ onJump }) {
  const stats = usePoll(() => admin.stats(), 4000, []);
  const integrity = usePoll(() => admin.integrity(), 15000, []);
  const idle = usePoll(() => admin.idle(), 8000, []);
  const orphans = usePoll(() => admin.orphans(), 8000, []);

  const s = stats.data;
  const knownIdle = idle.data?.known_idle || 0;
  const orphanCount = orphans.data?.count || 0;
  const bad = integrity.data && !integrity.data.balanced;

  return (
    <>
      {/* Attention first. An operator opens this page to find out whether
          something needs them, not to read a dashboard. */}
      {bad || knownIdle > 0 || orphanCount > 0 ? (
        <div className="panel attention">
          <h3 className="admin-h3">Needs attention</h3>
          <ul className="attention-list">
            {bad ? (
              <li className="sev-critical">
                <b>The ledger does not balance.</b>{" "}
                {Object.keys(integrity.data.imbalanced).length} instance(s) have
                entries that do not sum to zero. Every charge should write a
                renter debit, a host credit and a platform remainder.
              </li>
            ) : null}
            {orphanCount > 0 ? (
              <li className="sev-critical">
                <b>{orphanCount} rental(s) billing with nothing behind them.</b>{" "}
                <button className="linkish" onClick={() => onJump("instances")}>
                  Look at them →
                </button>
              </li>
            ) : null}
            {knownIdle > 0 ? (
              <li className="sev-warn">
                <b>
                  {knownIdle} rental{knownIdle === 1 ? " has" : "s have"} done
                  nothing on the GPU for over{" "}
                  {Math.round((idle.data?.idle_for_seconds || 1200) / 60)} minutes.
                </b>{" "}
                {idle.data?.wasted_total
                  ? `${usd(idle.data.wasted_total, 2)} spent on an idle GPU so far. `
                  : ""}
                <button className="linkish" onClick={() => onJump("instances")}>
                  Check them →
                </button>
              </li>
            ) : null}
          </ul>
        </div>
      ) : (
        <div className="panel all-clear">
          Nothing needs attention. The ledger balances
          {integrity.data ? ` across ${integrity.data.instances_checked} instances` : ""},
          every rental has a host answering for it, and no GPU is sitting
          quiet while someone pays for it.
        </div>
      )}

      {stats.error ? <div className="err">{stats.error}</div> : null}

      {s ? (
        <>
          <div className="stat-row admin-section">
            <Stat label="Gross volume" value={usd(s.gmv, 2)} note="all time" />
            <Stat
              label="Platform take"
              value={usd(s.platform_take, 2)}
              note={`${s.take_pct}% of volume`}
            />
            <Stat
              label="Burning now"
              value={`${usd(s.burn_rate_hourly, 4)}/hr`}
              note={`${s.active_rentals} active rental${s.active_rentals === 1 ? "" : "s"}`}
            />
            <Stat
              label="GPUs rented"
              value={`${s.gpus_rented} / ${s.gpus_online}`}
              note={`${s.machines_online} of ${s.machines_total} machines online`}
            />
          </div>

          <div className="stat-row">
            <Stat label="Accounts" value={s.users} />
            <Stat label="Volumes" value={s.volumes} />
            <Stat
              label="Ledger"
              value={integrity.data ? (integrity.data.balanced ? "balanced" : "broken") : "…"}
              note={
                integrity.data
                  ? `${integrity.data.instances_checked} instances checked`
                  : undefined
              }
              tone={integrity.data ? (integrity.data.balanced ? "ok" : "bad") : undefined}
            />
            <Stat
              label="Unmonitored"
              value={idle.data?.no_telemetry ?? "…"}
              note="rentals reporting no GPU utilisation"
            />
          </div>
        </>
      ) : null}
    </>
  );
}

function Stat({ label, value, note, tone }) {
  return (
    <div className={tone ? `stat stat-${tone}` : "stat"}>
      <div className="l">{label}</div>
      <div className="v">{value}</div>
      {note ? <div className="n">{note}</div> : null}
    </div>
  );
}
