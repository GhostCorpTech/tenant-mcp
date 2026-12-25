import "@fontsource-variable/golos-text";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { takeKeyFromUrl } from "./api";
import { App } from "./App";
import "./styles.css";

takeKeyFromUrl();
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
