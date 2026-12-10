import { useEffect, useState } from "react";
import { authApi, UNAUTHORIZED_EVENT } from "./auth";
import Login from "./pages/Login";
import Workspace from "./Workspace";

type Phase = "loading" | "login" | "ready" | "local";

/**
 * 登录门禁。业务组件在通过之前完全不挂载——
 * 这样首屏不会先发出 /api/status、/api/papers 再被 401 打回。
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
        // 后端不可达也落到登录页，至少能给出一条明确错误
        if (alive) setPhase("login");
      });
    return () => {
      alive = false;
    };
  }, []);

  useEffect(() => {
    const onUnauthorized = () => setPhase(current => current === "local" ? current : "login");
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, []);

  if (phase === "loading") {
    return <div className="auth-splash">正在连接工作区…</div>;
  }
  if (phase === "login") {
    return <Login needsSetup={needsSetup} onAuthenticated={() => setPhase("ready")} />;
  }
  return <Workspace accountRequired={phase !== "local"} />;
}
