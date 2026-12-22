import { useEffect, useState } from "react";
import { authApi, UNAUTHORIZED_EVENT } from "./auth";
import Login from "./pages/Login";
import AppShell from "./v4/AppShell";

type Phase = "loading" | "login" | "ready" | "local";

/**
 * 登录门禁：远端部署要求登录，本机工作台（--no-login）直通新版 v4 科研工作台。
 */
export default function Gate() {
  const [phase, setPhase] = useState<Phase>("loading");
  const [needsSetup, setNeedsSetup] = useState(false);

  useEffect(() => {
    let alive = true;
    authApi
      .me()
      .then((result) => {
        if (!alive) return;
        setNeedsSetup(result.needs_setup);
        setPhase(result.auth_required === false ? "local" : result.user ? "ready" : "login");
      })
      .catch(() => {
        if (alive) setPhase("local");
      });
    return () => {
      alive = false;
    };
  }, []);

  useEffect(() => {
    const onUnauthorized = () => setPhase((current) => (current === "local" ? current : "login"));
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, []);

  if (phase === "loading") {
    return (
      <div className="h-full flex items-center justify-center text-xs" style={{ color: "var(--ink-muted)" }}>
        正在连接科研工作台…
      </div>
    );
  }
  if (phase === "login") {
    return (
      <Login
        needsSetup={needsSetup}
        onAuthenticated={() => {
          setPhase("ready");
        }}
      />
    );
  }
  return <AppShell />;
}
