import React, { useState } from "react";
import { getKey, setKey } from "../lib/api.js";
import { useAccount } from "../lib/account.jsx";

export default function KeyPage() {
  const [value, setValue] = useState(getKey());
  const [saved, setSaved] = useState(false);
  const { me, error, refresh } = useAccount();

  function save() {
    setKey(value.trim());
    setSaved(true);
    refresh();
    setTimeout(() => setSaved(false), 1500);
  }

  return (
    <>
      <h1>API key</h1>
      <p className="sub">The console and CLI use the same bearer token. It is stored in this browser only.</p>
      {error && <div className="err">{error}</div>}
      <div className="card">
        <div className="row">
          <div className="field" style={{ flex: 1, minWidth: 340 }}>
            <label>Key</label>
            <input value={value} onChange={(e) => setValue(e.target.value)} placeholder="vk_…" />
          </div>
          <button onClick={save}>{saved ? "Saved" : "Save"}</button>
        </div>
      </div>
      {me && (
        <div className="card">
          <div className="kv">
            <div>Email</div><div>{me.email}</div>
            <div>Account</div><div>{me.is_host ? "host + renter" : "renter"}</div>
            <div>Credit</div><div>${Number(me.credit).toFixed(8)}</div>
            <div>Earnings</div><div>${Number(me.earnings).toFixed(8)}</div>
          </div>
        </div>
      )}
    </>
  );
}
