import React, { useState } from "react";
import { api, getKey, setKey } from "../lib/api.js";
import { useAccount } from "../lib/account.jsx";

export default function KeyPage() {
  const [value, setValue] = useState(getKey());
  const [email, setEmail] = useState("");
  const [asHost, setAsHost] = useState(false);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const { me, error: accountError, refresh } = useAccount();

  function save(key) {
    const k = (key ?? value).trim();
    setKey(k);
    setValue(k);
    setSaved(true);
    refresh();
    setTimeout(() => setSaved(false), 1600);
  }

  async function createAccount(e) {
    e.preventDefault();
    if (!email.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const acct = await api.createAccount(email.trim(), asHost);
      save(acct.api_key);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <h1>API key</h1>
      <p className="sub">
        The console and the CLI use the same bearer token. It is stored in this
        browser only, and never sent anywhere except this control plane.
      </p>

      {error && <div className="err">{error}</div>}
      {!getKey() && !error && (
        <div className="err" style={{ background: "rgba(224,179,65,.10)", borderColor: "rgba(224,179,65,.4)", color: "#ffdb8a" }}>
          No key is set, so anything beyond browsing offers will fail. Create an
          account below, or paste a key you already have.
        </div>
      )}

      <h2>Create an account</h2>
      <div className="card">
        <form className="row" onSubmit={createAccount}>
          <div className="field" style={{ flex: 1, minWidth: 260 }}>
            <label>Email</label>
            <input
              type="email"
              placeholder="you@example.com"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </div>
          <div className="field">
            <label>Account type</label>
            <select value={String(asHost)} onChange={(e) => setAsHost(e.target.value === "true")}>
              <option value="false">Renter</option>
              <option value="true">Host (can list machines)</option>
            </select>
          </div>
          <button type="submit" disabled={busy || !email.trim()}>
            {busy ? "Creating…" : "Create and sign in"}
          </button>
        </form>
        <p className="sub" style={{ margin: "12px 0 0" }}>
          Signup is open and unauthenticated, as it is on the backend. Using an
          email that already exists returns that account's existing key.
        </p>
      </div>

      <h2>Use an existing key</h2>
      <div className="card">
        <div className="row">
          <div className="field" style={{ flex: 1, minWidth: 340 }}>
            <label>Key</label>
            <input
              value={value}
              onChange={(e) => setValue(e.target.value)}
              placeholder="vk_…"
              spellCheck={false}
            />
          </div>
          <button onClick={() => save()} disabled={!value.trim()}>
            {saved ? "Saved" : "Save"}
          </button>
          {getKey() && (
            <button
              className="ghost"
              onClick={() => {
                setKey("");
                setValue("");
                refresh();
              }}
            >
              Sign out
            </button>
          )}
        </div>
      </div>

      {me && (
        <>
          <h2>Signed in</h2>
          <div className="card">
            <div className="kv">
              <div>Email</div>
              <div>{me.email}</div>
              <div>Account</div>
              <div>{me.is_host ? "host + renter" : "renter"}</div>
              <div>Credit</div>
              <div>${Number(me.credit).toFixed(8)}</div>
              <div>Earnings</div>
              <div>${Number(me.earnings).toFixed(8)}</div>
            </div>
          </div>
        </>
      )}
      {getKey() && !me && accountError && <div className="err">{accountError}</div>}
    </>
  );
}
