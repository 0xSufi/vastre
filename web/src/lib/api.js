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
    if (res.status === 401) {
      throw new Error(
        getKey()
          ? "That API key was not recognised. Check it on the API key page."
          : "No API key set. Open the API key page to create an account or paste an existing key."
      );
    }
    if (res.status === 403) {
      throw new Error(data.detail || "This account is not allowed to do that.");
    }
    throw new Error(data.detail || `HTTP ${res.status}`);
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

export const usd = (v, places = 4) =>
  `$${Number(v || 0).toLocaleString("en-US", {
    minimumFractionDigits: places,
    maximumFractionDigits: places,
  })}`;
