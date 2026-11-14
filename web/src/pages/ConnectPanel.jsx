import React, { useState } from "react";
import { api } from "../lib/api.js";
import { usePoll } from "../lib/account.jsx";

function Copy({ value }) {
  const [done, setDone] = useState(false);
  return (
    <button
      className="sm ghost copy"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(value);
          setDone(true);
          setTimeout(() => setDone(false), 1400);
        } catch {
          setDone(false);
        }
      }}
    >
      {done ? "Copied" : "Copy"}
    </button>
  );
}

/** How you actually get in. A port table is not a connection. */
export default function ConnectPanel({ instanceId }) {
  const { data, error } = usePoll(() => api.connect(instanceId), 4000, [instanceId]);
  if (error) return <div className="err">{error}</div>;
  if (!data) return <div className="empty">Loading connection details…</div>;

  const { ready, note, warming_up, ssh_command, ssh_command_with_tunnel, apps, launch_mode } =
    data;

  return (
    <>
      {note && <div className="err warn-note">{note}</div>}

      {ssh_command && (
        <div className="card">
          <div className="connect-label">SSH</div>
          <div className="connect-row">
            <code className="connect-cmd">{ssh_command}</code>
            <Copy value={ssh_command} />
          </div>
          {ssh_command_with_tunnel && (
            <>
              <div className="connect-label" style={{ marginTop: 14 }}>
                SSH with a port tunnel — opens the web app on your own machine
              </div>
              <div className="connect-row">
                <code className="connect-cmd">{ssh_command_with_tunnel}</code>
                <Copy value={ssh_command_with_tunnel} />
              </div>
            </>
          )}
          <p className="sub" style={{ margin: "12px 0 0" }}>
            Key-based auth only. Add your public key to the instance before it
            starts; password login is disabled.
          </p>
        </div>
      )}

      {apps.length > 0 && (
        <div className="card">
          <div className="connect-label">
            Open in the browser{warming_up ? " — still starting up" : ""}
          </div>
          <div className="applist">
            {apps.map((a) => (
              <div className="approw" key={a.internal_port}>
                <div>
                  <div className="appname">{a.name}</div>
                  <div className="appport">
                    {a.internal_port} &rarr; {a.external_port}
                  </div>
                </div>
                <div className="approw-actions">
                  <Copy value={a.url} />
                  <a
                    className="btn sm"
                    href={a.url}
                    target="_blank"
                    rel="noreferrer noopener"
                  >
                    Open
                  </a>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {!ssh_command && !apps.length && ready && (
        <div className="card">
          <div className="empty">
            This template runs in <strong>{launch_mode}</strong> mode and exposes
            no ports, so there is nothing to connect to. Check the logs instead.
          </div>
        </div>
      )}
    </>
  );
}
