import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter, NavLink, Navigate, Route, Routes } from "react-router-dom";

import "./styles.css";
import { AccountProvider, useAccount } from "./lib/account.jsx";
import SearchPage from "./pages/SearchPage.jsx";
import InstancesPage from "./pages/InstancesPage.jsx";
import InstanceDetailPage from "./pages/InstanceDetailPage.jsx";
import BillingPage from "./pages/BillingPage.jsx";
import MachinesPage from "./pages/MachinesPage.jsx";
import KeyPage from "./pages/KeyPage.jsx";
import { usd } from "./lib/api.js";

function Nav() {
  const { me } = useAccount();
  return (
    <nav className="nav">
      <span className="brand">vastre</span>
      <NavLink to="/create">Search</NavLink>
      <NavLink to="/instances">Instances</NavLink>
      <NavLink to="/billing">Billing</NavLink>
      <NavLink to="/machines">Machines</NavLink>
      <NavLink to="/key">API key</NavLink>
      <span className="spacer" />
      {me && <span className="balance">{usd(me.credit, 6)} credit</span>}
    </nav>
  );
}

function App() {
  return (
    <BrowserRouter>
      <AccountProvider>
        <Nav />
        <div className="wrap">
          <Routes>
            <Route path="/" element={<Navigate to="/create" replace />} />
            <Route path="/create" element={<SearchPage />} />
            <Route path="/instances" element={<InstancesPage />} />
            <Route path="/instances/:id" element={<InstanceDetailPage />} />
            <Route path="/billing" element={<BillingPage />} />
            <Route path="/machines" element={<MachinesPage />} />
            <Route path="/key" element={<KeyPage />} />
          </Routes>
        </div>
      </AccountProvider>
    </BrowserRouter>
  );
}

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
