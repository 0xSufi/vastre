import React, { createContext, useCallback, useContext, useEffect, useState } from "react";
import { api, getKey } from "./api.js";

// Account state is shared through plain React Context. There is no Redux here
// for the same reason the real console does not use one: the state that has to
// be global is small, and everything else is page-local.
const Ctx = createContext(null);

export function AccountProvider({ children }) {
  const [me, setMe] = useState(null);
  const [error, setError] = useState(null);

  const refresh = useCallback(async () => {
    if (!getKey()) {
      setMe(null);
      return;
    }
    try {
      setMe(await api.me());
      setError(null);
    } catch (e) {
      setMe(null);
      setError(e.message);
    }
  }, []);

  useEffect(() => {
    refresh();
    // Balance ticks down every second while instances run, so poll it. The
    // real console polls too: there is no websocket anywhere in its bundle.
    const t = setInterval(refresh, 3000);
    return () => clearInterval(t);
  }, [refresh]);

  const hasKey = Boolean(getKey());
  return (
    <Ctx.Provider value={{ me, error, refresh, hasKey }}>{children}</Ctx.Provider>
  );
}

export function useAccount() {
  return (
    useContext(Ctx) || { me: null, error: null, refresh: () => {}, hasKey: false }
  );
}

/** Poll any async loader on an interval, exposing {data, error, reload}. */
export function usePoll(loader, intervalMs = 3000, deps = []) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    try {
      setData(await loader());
      setError(null);
    } catch (e) {
      setError(e.message);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  useEffect(() => {
    load();
    if (!intervalMs) return undefined;
    const t = setInterval(load, intervalMs);
    return () => clearInterval(t);
  }, [load, intervalMs]);

  return { data, error, reload: load };
}
