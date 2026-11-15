// Thin API client. The key lives in localStorage; there is no session cookie,
// which keeps the console and the CLI on exactly the same auth path.
const BASE = "";

export function getKey() {
  try {
    return localStorage.getItem("vastre_key") || "";
  } catch {
    return "";
  }
}

export function setKey(k) {
  try {
    localStorage.setItem("vastre_key", k);
  } catch {
    /* private mode */
  }
}

async function req(method, path, body) {
  const res = await fetch(`${BASE}${path}`, {
    method,
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${getKey()}`,
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  let data;
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { detail: text };
  }
  if (!res.ok) {
    // The backend's auth errors are accurate but useless to someone looking at
    // a web page. Say what to actually do about it.
    let message;
    if (res.status === 401) {
      message = getKey()
        ? "That API key was not recognised. Check it on the API key page."
        : "No API key set. Open the API key page to create an account or paste an existing key.";
    } else if (res.status === 403) {
      message = data.detail || "This account is not allowed to do that.";
    } else if (typeof data.detail === "string") {
      message = data.detail;
    } else {
      message = `HTTP ${res.status}`;
    }
    // Some errors carry a structured body the caller needs rather than a
    // sentence — the admin destroy confirmation returns the settlement it
    // wants shown. Stringifying that into the message would lose it.
    const err = new Error(message);
    err.status = res.status;
    err.detail = data.detail;
    throw err;
  }
  return data;
}

export const api = {
  // Open signup, matching the backend. A real deployment would put auth and
  // identity checks in front of this.
  createAccount: (email, isHost) =>
    req(
      "POST",
      `/api/v0/users/?email=${encodeURIComponent(email)}&is_host=${isHost ? "true" : "false"}`
    ),
  me: () => req("GET", "/api/v0/users/current/"),
  addCredit: (amount) => req("POST", "/api/v0/users/current/credit/", { amount }),
  offers: (query) => req("POST", "/api/v0/bundles/", query || {}),
  instances: () => req("GET", "/api/v0/instances/"),
  instance: (id) => req("GET", `/api/v0/instances/${id}/`),
  charges: (id) => req("GET", `/api/v0/instances/${id}/charges/`),
  connect: (id) => req("GET", `/api/v0/instances/${id}/connect/`),
  logs: (id) => req("GET", `/api/v0/instances/${id}/logs/`),
  volumes: () => req("GET", "/api/v0/volumes/"),
  createVolume: (payload) => req("POST", "/api/v0/volumes/", payload),
  deleteVolume: (id) => req("DELETE", `/api/v0/volumes/${id}/`),
  reserve: (id, days) => req("POST", `/api/v0/instances/${id}/reserve/`, { days }),
  sshKeys: () => req("GET", "/api/v0/ssh/"),
  addSshKey: (public_key, name) => req("POST", "/api/v0/ssh/", { public_key, name }),
  deleteSshKey: (id) => req("DELETE", `/api/v0/ssh/${id}/`),
  templates: () => req("GET", "/api/v0/template/"),
  createInstance: (payload) => req("PUT", "/api/v0/instances/", payload),
  manage: (id, state) => req("PUT", `/api/v0/instances/${id}/`, { state }),
  destroy: (id) => req("DELETE", `/api/v0/instances/${id}/`),
  machines: () => req("GET", "/api/v0/machines/"),
  listMachine: (id, payload) => req("PUT", `/api/v0/machines/${id}/asks/`, payload),
  unlistMachine: (id) => req("DELETE", `/api/v0/machines/${id}/asks/`),
  billing: () => req("GET", "/api/v0/billing/"),
  cryptoAssets: () => req("GET", "/api/v0/crypto/assets/"),
  createCryptoInvoice: (payload) =>
    req("POST", "/api/v0/users/current/payment-crypto/", payload),
  cryptoInvoice: (id) => req("GET", `/api/v0/users/current/payment-crypto/${id}/`),
  cancelCryptoInvoice: (id) =>
    req("DELETE", `/api/v0/users/current/payment-crypto/${id}/`),
};

// The operator surface. Every one of these 404s for a normal key, so nothing
// here may be called in a way that surfaces an error to an ordinary user —
// see probeAdmin below.
export const admin = {
  whoami: () => req("GET", "/api/v0/admin/whoami/"),
  stats: () => req("GET", "/api/v0/admin/stats/"),
  machines: () => req("GET", "/api/v0/admin/machines/"),
  machine: (id) => req("GET", `/api/v0/admin/machines/${id}/`),
  setFlags: (id, payload) => req("POST", `/api/v0/admin/machines/${id}/flags/`, payload),
  retireMachine: (id, reason) =>
    req("POST", `/api/v0/admin/machines/${id}/retire/`, { reason }),
  ghosts: () => req("GET", "/api/v0/admin/ghosts/"),
  users: (q) => req("GET", `/api/v0/admin/users/${q ? `?q=${encodeURIComponent(q)}` : ""}`),
  user: (id) => req("GET", `/api/v0/admin/users/${id}/`),
  adjustCredit: (id, amount, reason) =>
    req("POST", `/api/v0/admin/users/${id}/credit/`, { amount, reason }),
  instances: () => req("GET", "/api/v0/admin/instances/"),
  idle: () => req("GET", "/api/v0/admin/idle/"),
  orphans: () => req("GET", "/api/v0/admin/orphans/"),
  integrity: () => req("GET", "/api/v0/admin/ledger/integrity/"),
  settlement: (id) => req("GET", `/api/v0/admin/instances/${id}/settlement/`),
  stopInstance: (id, reason) =>
    req("POST", `/api/v0/admin/instances/${id}/stop/`, { reason }),
  destroyInstance: (id, reason, confirm) =>
    req("DELETE", `/api/v0/admin/instances/${id}/`, { reason, confirm }),
  grants: () => req("GET", "/api/v0/admin/grants/?include_revoked=true"),
  grant: (payload) => req("POST", "/api/v0/admin/grants/", payload),
  revokeGrant: (userId, reason) =>
    req("DELETE", `/api/v0/admin/grants/${userId}/`, { reason }),
  audit: (params = "") => req("GET", `/api/v0/admin/audit/${params}`),
};

/** Is this key an admin? Resolves to the grant, or null — never throws.
 *
 * The API deliberately 404s the whole admin surface for a normal key, and the
 * console has to honour that: a non-admin sees no admin nav, no error, no hint
 * that the surface exists. So this swallows the failure rather than reporting
 * it, which is the one place in this client where that is the right thing.
 */
export async function probeAdmin() {
  if (!getKey()) return null;
  try {
    return await admin.whoami();
  } catch {
    return null;
  }
}

export const usd = (v, places = 4) =>
  `$${Number(v || 0).toLocaleString("en-US", {
    minimumFractionDigits: places,
    maximumFractionDigits: places,
  })}`;
