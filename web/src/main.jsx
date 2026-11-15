import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter, NavLink, Navigate, Route, Routes, useLocation } from "react-router-dom";

import "./styles.css";
import { AccountProvider, useAccount } from "./lib/account.jsx";
import { AdminProvider, useAdmin } from "./lib/admin.jsx";
import SearchPage from "./pages/SearchPage.jsx";
import InstancesPage from "./pages/InstancesPage.jsx";
import InstanceDetailPage from "./pages/InstanceDetailPage.jsx";
import BillingPage from "./pages/BillingPage.jsx";
import MachinesPage from "./pages/MachinesPage.jsx";
import KeyPage from "./pages/KeyPage.jsx";
import AdminPage from "./pages/AdminPage.jsx";
import { usd } from "./lib/api.js";

function SetupBanner() {
  const { me, hasKey } = useAccount();
  const { pathname } = useLocation();
  // Browsing offers works without a key because search is public, which makes
  // it easy to think you are signed in until the first action fails. Say so up
  // front instead.
  if (pathname === "/key" || (hasKey && me)) return null;
  return (
    <div className="setup-banner">
      {hasKey
        ? "Your API key was not accepted — anything beyond browsing offers will fail."
        : "You are browsing anonymously. Renting, billing and machines need an API key."}
      <NavLink to="/key">Set up a key &rarr;</NavLink>
    </div>
  );
}

function Nav() {
  const { me } = useAccount();
  const { grant } = useAdmin();
  return (
    <nav className="nav">
      <NavLink to="/create" className="brand" aria-label="vastre home">
        <img src="/brand/logosquared.png" alt="Dyspel" className="brand-mark" />
        <span className="brand-name">vastre</span>
      </NavLink>
      <NavLink to="/create">Market</NavLink>
      <NavLink to="/instances">Instances</NavLink>
      <NavLink to="/billing">Billing</NavLink>
      <NavLink to="/machines">Fleet</NavLink>
      <NavLink to="/key">API key</NavLink>
      {/* Only an admin ever sees this. The API 404s the whole surface for
          everyone else, and the nav has to keep that promise. */}
      {grant ? (
        <NavLink to="/admin" className="nav-admin">
          Operations
        </NavLink>
      ) : null}
      <span className="spacer" />
      {me ? (
        <span className="balance">{usd(me.credit, 6)} credit</span>
      ) : (
        <NavLink to="/key" className="balance balance-off">
          not signed in
        </NavLink>
      )}
    </nav>
  );
}

function Footer() {
  return (
    <footer className="site-footer">
      <img src="/brand/logotype.png" alt="Dyspel" className="footer-logotype" />
      <span className="footer-note">GPU marketplace · built on Dyspel</span>
    </footer>
  );
}

function App() {
  return (
    <BrowserRouter>
      <AccountProvider>
        <AdminProvider>
          <Nav />
          <SetupBanner />
          <div className="wrap">
            <Routes>
              <Route path="/" element={<Navigate to="/create" replace />} />
              <Route path="/create" element={<SearchPage />} />
              <Route path="/instances" element={<InstancesPage />} />
              <Route path="/instances/:id" element={<InstanceDetailPage />} />
              <Route path="/billing" element={<BillingPage />} />
              <Route path="/machines" element={<MachinesPage />} />
              <Route path="/key" element={<KeyPage />} />
              <Route path="/admin" element={<AdminPage />} />
            </Routes>
          </div>
          <Footer />
        </AdminProvider>
      </AccountProvider>
    </BrowserRouter>
  );
}

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
