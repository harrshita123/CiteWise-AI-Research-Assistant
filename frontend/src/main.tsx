import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import { installBrowserDiagnostics } from "./services/telemetry";
import { installActivityTracking } from "./services/activity";
import "./styles/index.css";

installBrowserDiagnostics();
installActivityTracking();

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </React.StrictMode>,
);
