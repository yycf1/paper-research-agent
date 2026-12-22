/** 认证接口与会话事件。与 api.ts 分开：登录态失效要能广播，而业务请求不该知道 auth 细节。 */

export interface AuthUser {
  id: number;
  username: string;
}

export const UNAUTHORIZED_EVENT = "pa:unauthorized";

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = {};
  if (init?.body) headers["Content-Type"] = "application/json";
  const res = await fetch(`/api/auth${path}`, { headers, ...init });
  if (!res.ok) {
    let detail = `${res.status}`;
    try {
      const body = await res.json();
      detail = body.detail ?? detail;
    } catch {
      /* 非 JSON 响应 */
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

async function callWithMeta<T extends Record<string, unknown>>(
  path: string,
  init?: RequestInit,
): Promise<T & { workspace_id?: string }> {
  const headers: Record<string, string> = {};
  if (init?.body) headers["Content-Type"] = "application/json";
  const res = await fetch(`/api/auth${path}`, { headers, ...init });
  if (!res.ok) {
    let detail = `${res.status}`;
    try {
      const body = await res.json();
      detail = body.detail ?? detail;
    } catch {
      /* 非 JSON 响应 */
    }
    throw new Error(detail);
  }
  const data = (await res.json()) as T;
  const workspaceId = res.headers.get("X-Workspace-Id") || undefined;
  return workspaceId ? { ...data, workspace_id: workspaceId } : data;
}

const credentials = (username: string, password: string) =>
  JSON.stringify({ username: username.trim(), password });

export const authApi = {
  /** 未登录时返回 user=null（不是 401），这样首屏能区分「要初始化」和「要登录」。 */
  me: () =>
    callWithMeta<{ user: AuthUser | null; needs_setup: boolean; auth_required?: boolean }>("/me"),
  login: (username: string, password: string) =>
    callWithMeta<{ user: AuthUser }>("/login", { method: "POST", body: credentials(username, password) }),
  setup: (username: string, password: string) =>
    callWithMeta<{ user: AuthUser }>("/setup", { method: "POST", body: credentials(username, password) }),
  logout: () => call<{ ok: boolean }>("/logout", { method: "POST" }),
  /** 旧密码由后端校验；成功后所有会话失效，调用方需要引导重新登录。 */
  changePassword: (currentPassword: string, newPassword: string) =>
    call<{ ok: boolean; note: string }>("/password", {
      method: "POST",
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    }),
};

export function notifyUnauthorized(): void {
  window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
}
