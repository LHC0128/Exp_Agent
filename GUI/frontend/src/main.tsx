import React from "react";
import ReactDOM from "react-dom/client";
import { createBrowserRouter, RouterProvider } from "react-router-dom";
import App from "./App";
import { NavigationGuard } from "./components/NavigationGuard";
import { SetupProvider } from "./components/setups/SetupContext";
import "./tokens.css";
import "./styles.css";
import { applyTheme, readStoredTheme } from "./theme";

// 首帧前设好主题，避免先闪亮色。
applyTheme(readStoredTheme());

const router = createBrowserRouter([
  { path: "*", element: <SetupProvider><NavigationGuard><App /></NavigationGuard></SetupProvider> },
]);

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode><RouterProvider router={router} /></React.StrictMode>,
);
