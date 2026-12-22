import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import "@fontsource-variable/inter";
import "./styles/v4.css";
import "./styles/auth.css";
import App from "./App.tsx";
import ErrorBoundary from "./components/ErrorBoundary.tsx";

const savedTheme = localStorage.getItem("pa-v4-theme");
document.documentElement.dataset.theme = savedTheme === "dark" ? "dark" : "light";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 15_000,
      retry: 1,
    },
  },
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ErrorBoundary>
      <QueryClientProvider client={queryClient}>
        <App />
      </QueryClientProvider>
    </ErrorBoundary>
  </StrictMode>,
);
