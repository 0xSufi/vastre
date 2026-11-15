import React, { createContext, useContext, useEffect, useState } from "react";
import { getKey, probeAdmin } from "./api.js";

/**
 * Whether this key is an admin, probed once per key.
 *
 * Kept separate from AccountProvider because it fails differently: a missing
 * account is worth telling someone about, a missing admin grant is not. The
 * probe swallows its error, and `grant === null` means "render nothing about
 * admin anywhere" rather than "show an error".
 *
 * `checked` distinguishes "not an admin" from "have not looked yet", so the
 * nav does not flash an Operations link on every page load.
 */
const Ctx = createContext({ grant: null, checked: false });

export function AdminProvider({ children }) {
  const [state, setState] = useState({ grant: null, checked: false });
  const key = getKey();

  useEffect(() => {
    let live = true;
    setState({ grant: null, checked: false });
    probeAdmin().then((grant) => {
      if (live) setState({ grant, checked: true });
    });
    return () => {
      live = false;
    };
  }, [key]);

  return <Ctx.Provider value={state}>{children}</Ctx.Provider>;
}

export function useAdmin() {
  return useContext(Ctx);
}
