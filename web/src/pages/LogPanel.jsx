import React from "react";
import { api } from "../lib/api.js";
import { usePoll } from "../lib/account.jsx";

/** Container output. Pulled through the heartbeat, not streamed: the control
 *  plane has no inbound path to a host, so the first view is usually empty and
 *  fills in a few seconds later. */
export default function LogPanel({ instanceId }) {
  const { data, error } = usePoll(() => api.logs(instanceId), 5000, [instanceId]);
  if (error) return <div className="err">{error}</div>;

  const text = data?.logs || "";
  const age = data?.age_seconds;

  return (
    <div className="card">
      <div className="connect-label">
        Output
        {age != null && ` — captured ${Math.round(age)}s ago`}
        {data?.pending && " — refreshing…"}
      </div>
      {text ? (
        <pre className="logbox">{text}</pre>
      ) : (
        <div className="empty">
          {data?.pending
            ? "Asking the host for output…"
            : "No output yet. This container has not written anything."}
        </div>
      )}
    </div>
  );
}
