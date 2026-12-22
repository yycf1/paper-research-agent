import type {
  BBoxRect,
  FetchCandidateCounts,
  FetchCandidateItem,
  HighlightColor,
  LibraryCounts,
  LibrarySortKey,
  MarginCard,
  NotebookDoc,
  PaperDetail,
  PaperItem,
  PaperLayout,
  ProjectDetail,
  ProjectSummary,
  SettingsData,
  WorkbenchData,
  DiscoveryCandidate,
  DiscoverFieldKey,
  DiscoverMode,
  DiscoverSortKey,
  BackgroundJob,
  FavoriteModel,
  ModelErrorInfo,
} from "./types";

async function jsonReq<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    credentials: "same-origin",
    headers: {
      ...(init?.body && !(init.body instanceof FormData) ? { "Content-Type": "application/json" } : {}),
      ...(init?.headers || {}),
    },
    ...init,
  });
  if (!res.ok) {
    let msg = `请求失败 (${res.status})`;
    let payload: Record<string, unknown> | null = null;
    try {
      payload = await res.json();
      if (payload && typeof payload.detail === "string") msg = payload.detail;
    } catch {
      const txt = await res.text().catch(() => "");
      if (txt) msg = txt.slice(0, 200);
    }
    const err = new Error(msg) as Error & { status?: number; payload?: Record<string, unknown> | null };
    err.status = res.status;
    err.payload = payload;
    throw err;
  }
  return res.json() as Promise<T>;
}

async function consumeSSE(
  url: string,
  body: Record<string, unknown>,
  onEvent: (ev: Record<string, unknown>) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok) {
    let detail = `流式请求失败 (${res.status})`;
    try {
      const data = await res.json();
      if (data?.detail) detail = String(data.detail);
    } catch {
      // ignore
    }
    throw new Error(detail);
  }
  if (!res.body) return;
  const reader = res.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buf = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let idx: number;
    while ((idx = buf.indexOf("\n\n")) !== -1) {
      const raw = buf.slice(0, idx).trim();
      buf = buf.slice(idx + 2);
      for (const line of raw.split("\n")) {
        if (line.startsWith("data: ")) {
          try {
            const parsed = JSON.parse(line.slice(6));
            onEvent(parsed);
          } catch {
            // ignore malformed event chunk
          }
        }
      }
    }
  }
  if (buf.trim().startsWith("data: ")) {
    try {
      onEvent(JSON.parse(buf.trim().slice(6)));
    } catch {
      // ignore
    }
  }
}

export const v4Api = {
  // 工作台汇总
  workbench: () => jsonReq<WorkbenchData>("/api/workbench"),

  // 模型与端点配置
  getSettings: () => jsonReq<SettingsData>("/api/settings"),
  saveSettings: (payload: Record<string, unknown>) =>
    jsonReq<SettingsData & { ok: boolean }>("/api/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  switchActiveModel: (model: string, thinking?: "auto" | "off" | "on") =>
    jsonReq<{ ok: boolean; model: string; models: FavoriteModel[] }>("/api/settings/active-model", {
      method: "PATCH",
      body: JSON.stringify({ model, ...(thinking ? { thinking } : {}) }),
    }),
  fetchGatewayModels: (payload: { base_url?: string; api_key?: string; protocol?: string }) =>
    jsonReq<{ ok: boolean; models: string[]; message: string }>("/api/settings/models/fetch", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  testChatEndpoint: (payload: { base_url?: string; api_key?: string; model?: string; protocol?: string }) =>
    jsonReq<{ ok: boolean; message: string; error_code?: string | null; latency_ms?: number }>("/api/settings/test", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  testEmbeddingEndpoint: (payload: { base_url?: string; api_key?: string; model?: string }) =>
    jsonReq<{ ok: boolean; message: string; latency_ms?: number; dimension?: number; error_code?: string }>(
      "/api/settings/test-embedding",
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    ),

  // 课题分组 CRUD
  createProject: (name: string, description = "", color = "#4f46e5") =>
    jsonReq<{ project: ProjectSummary }>("/api/projects", {
      method: "POST",
      body: JSON.stringify({ name, description, color }),
    }),
  getProject: (id: string) => jsonReq<ProjectDetail>(`/api/projects/${encodeURIComponent(id)}`),
  updateProject: (id: string, payload: { name?: string; description?: string; color?: string }) =>
    jsonReq<{ project: ProjectSummary }>(`/api/projects/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  deleteProject: (id: string) =>
    jsonReq<{ ok: boolean }>(`/api/projects/${encodeURIComponent(id)}`, { method: "DELETE" }),
  addPapersToProject: (projectId: string, paperIds: string[], autoIndex = false) =>
    jsonReq<{ ok: boolean; added: number; index_job?: BackgroundJob | null }>(
      `/api/projects/${encodeURIComponent(projectId)}/papers`,
      { method: "POST", body: JSON.stringify({ paper_ids: paperIds, auto_index: autoIndex }) },
    ),
  removePaperFromProject: (projectId: string, paperId: string) =>
    jsonReq<{ ok: boolean }>(
      `/api/projects/${encodeURIComponent(projectId)}/papers/${encodeURIComponent(paperId)}`,
      { method: "DELETE" },
    ),
  batchRemovePapersFromProject: (projectId: string, paperIds: string[]) =>
    jsonReq<{ ok: boolean; removed: number }>(
      `/api/projects/${encodeURIComponent(projectId)}/papers/batch-remove`,
      { method: "POST", body: JSON.stringify({ paper_ids: paperIds }) },
    ),
  ingestToLibrary: (papers: DiscoveryCandidate[], projectId?: string | null, autoIndex = true) =>
    jsonReq<{ ok: boolean; ingested: number; duplicates: number; selected_ids: string[]; index_job?: BackgroundJob | null }>(
      "/api/library/ingest",
      { method: "POST", body: JSON.stringify({ papers, project_id: projectId || null, auto_index: autoIndex }) },
    ),

  // 全部文献库 & PDF / Layout / Locate
  listAllLibrary: (params?: {
    q?: string;
    project_id?: string;
    has_pdf?: boolean;
    unassigned?: boolean;
    sort?: LibrarySortKey;
    include_index?: boolean;
    limit?: number;
    offset?: number;
  }) => {
    const sp = new URLSearchParams();
    if (params?.q) sp.set("q", params.q);
    if (params?.project_id) sp.set("project_id", params.project_id);
    if (params?.has_pdf !== undefined) sp.set("has_pdf", String(params.has_pdf));
    if (params?.unassigned) sp.set("unassigned", "true");
    if (params?.sort) sp.set("sort", params.sort);
    if (params?.include_index === false) sp.set("include_index", "0");
    if (params?.limit) sp.set("limit", String(params.limit));
    if (params?.offset) sp.set("offset", String(params.offset));
    return jsonReq<{ total: number; counts?: LibraryCounts; papers: PaperItem[] }>(`/api/library/all?${sp.toString()}`);
  },
  batchFetchPdfs: (payload: {
    paper_ids?: string[] | null;
    project_id?: string | null;
    unassigned?: boolean;
    max_count?: number;
  }) =>
    jsonReq<{ ok: boolean; submitted: number; skipped: number; job?: BackgroundJob | null }>(
      "/api/library/batch-fetch",
      { method: "POST", body: JSON.stringify(payload) },
    ),
  listFetchCandidates: (params?: { q?: string; project_id?: string; unassigned?: boolean }) => {
    const sp = new URLSearchParams();
    if (params?.q) sp.set("q", params.q);
    if (params?.project_id) sp.set("project_id", params.project_id);
    if (params?.unassigned) sp.set("unassigned", "true");
    const qs = sp.toString();
    return jsonReq<{ total: number; counts: FetchCandidateCounts; papers: FetchCandidateItem[] }>(
      `/api/library/fetch-candidates${qs ? `?${qs}` : ""}`,
    );
  },
  listJobs: (limit = 12) => jsonReq<{ jobs: BackgroundJob[] }>(`/api/jobs?limit=${limit}`),
  getJob: (jobId: string) => jsonReq<{ job: BackgroundJob }>(`/api/jobs/${encodeURIComponent(jobId)}`),
  cancelJob: (jobId: string) =>
    jsonReq<{ ok: boolean; job: BackgroundJob }>(`/api/jobs/${encodeURIComponent(jobId)}/cancel`, {
      method: "POST",
    }),
  deleteJob: (jobId: string) =>
    jsonReq<{ ok: boolean }>(`/api/jobs/${encodeURIComponent(jobId)}`, { method: "DELETE" }),
  getPaper: (sid: string, opts?: { lite?: boolean }) =>
    jsonReq<PaperDetail>(`/api/papers/${encodeURIComponent(sid)}${opts?.lite ? "?lite=1" : ""}`),
  getPaperLayout: (sid: string, opts?: { fast?: boolean }) =>
    jsonReq<PaperLayout>(`/api/papers/${encodeURIComponent(sid)}/layout${opts?.fast ? "?fast=1" : ""}`),
  locateQuote: (sid: string, quote: string, page?: number) =>
    jsonReq<{ found: boolean; page: number; rects: BBoxRect[] }>(
      `/api/papers/${encodeURIComponent(sid)}/locate`,
      { method: "POST", body: JSON.stringify({ quote, ...(page ? { page } : {}) }) },
    ),
  uploadPaper: (file: File, projectId?: string | null) => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("auto_index", "true");
    if (projectId) fd.append("project_id", projectId);
    return jsonReq<{ is_new: boolean; paper: PaperItem; index_job?: BackgroundJob }>("/api/papers/upload", {
      method: "POST",
      body: fd,
    });
  },
  attachFulltext: (sid: string, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("replace_existing", "true");
    return jsonReq<{ paper: PaperItem }>(`/api/papers/${encodeURIComponent(sid)}/fulltext`, {
      method: "POST",
      body: fd,
    });
  },
  fastIndexPaper: (sid: string) =>
    jsonReq<BackgroundJob>(`/api/papers/${encodeURIComponent(sid)}/fast-index`, { method: "POST" }),
  deletePaper: (sid: string) =>
    jsonReq<{ ok: boolean }>(`/api/papers/${encodeURIComponent(sid)}`, { method: "DELETE" }),
  batchDeletePapers: (paperIds: string[]) =>
    jsonReq<{ ok: boolean; deleted: string[]; pending_cleanup: string[]; failed: Array<{ source_id: string; detail: string }> }>(
      "/api/papers/batch-delete",
      { method: "POST", body: JSON.stringify({ paper_ids: paperIds }) },
    ),
  saveReadingProgress: (sid: string, lastPage: number, totalPages: number, projectId?: string | null) =>
    jsonReq<{ paper_id: string; last_page: number }>(`/api/papers/${encodeURIComponent(sid)}/progress`, {
      method: "PUT",
      body: JSON.stringify({ last_page: lastPage, total_pages: totalPages, project_id: projectId || null }),
    }),
  paperFileUrl: (sid: string) => `/api/papers/${encodeURIComponent(sid)}/file`,

  // PDF 页边高亮批注卡片
  listAnnotations: (params?: { paper_id?: string; project_id?: string; color?: string; q?: string }) => {
    const sp = new URLSearchParams();
    if (params?.paper_id) sp.set("paper_id", params.paper_id);
    if (params?.project_id) sp.set("project_id", params.project_id);
    if (params?.color) sp.set("color", params.color);
    if (params?.q) sp.set("q", params.q);
    return jsonReq<{ cards: MarginCard[] }>(`/api/annotations?${sp.toString()}`);
  },
  createAnnotation: (payload: {
    paper_id: string;
    project_id?: string | null;
    color: HighlightColor;
    quote: string;
    note: string;
    page: number;
    section?: string;
    bbox?: BBoxRect[];
  }) =>
    jsonReq<{ card: MarginCard }>("/api/annotations", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateAnnotation: (id: string, payload: { color?: HighlightColor; note?: string; quote?: string }) =>
    jsonReq<{ card: MarginCard }>(`/api/annotations/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  deleteAnnotation: (id: string) =>
    jsonReq<{ ok: boolean }>(`/api/annotations/${encodeURIComponent(id)}`, { method: "DELETE" }),

  // 会话历史
  listAgentSessions: (params?: { project_id?: string; paper_id?: string }) => {
    const sp = new URLSearchParams();
    if (params?.project_id) sp.set("project_id", params.project_id);
    if (params?.paper_id) sp.set("paper_id", params.paper_id);
    return jsonReq<{
      sessions: Array<{ id: string; title: string; updated_at: string; message_count: number; model?: string }>;
    }>(`/api/agent/sessions?${sp.toString()}`);
  },
  getSessionMessages: (sid: string) =>
    jsonReq<{ session_id: string; messages: Array<Record<string, unknown>> }>(
      `/api/sessions/${encodeURIComponent(sid)}/messages`,
    ),
  deleteSession: (sid: string) =>
    jsonReq<{ ok: boolean }>(`/api/sessions/${encodeURIComponent(sid)}`, { method: "DELETE" }),

  // 流式 SSE 接口
  streamAgent: (
    payload: {
      message: string;
      session_id?: string | null;
      project_id?: string | null;
      paper_ids?: string[] | null;
      model?: string | null;
      mode?: "auto" | "reader" | "project";
      selected_quote?: { paper_id: string; page: number; quote: string; bbox?: BBoxRect[] } | null;
    },
    onEvent: (ev: Record<string, unknown>) => void,
    signal?: AbortSignal,
  ) => consumeSSE("/api/agent/stream", payload, onEvent, signal),

  streamDiscover: (
    payload: {
      query: string;
      project_id?: string | null;
      sources?: string[] | null;
      year_from?: number | null;
      year_to?: number | null;
      author?: string | null;
      field?: DiscoverFieldKey;
      sort?: DiscoverSortKey;
      mode?: DiscoverMode;
      page?: number;
      max_per_source?: number;
      max_total?: number;
      oa_only?: boolean;
      model?: string | null;
    },
    onEvent: (ev: Record<string, unknown>) => void,
    signal?: AbortSignal,
  ) => consumeSSE("/api/discover/stream", payload, onEvent, signal),

  scoreDiscoverCandidates: (payload: {
    query: string;
    candidates: Array<{
      source_id: string;
      source?: string;
      title: string;
      abstract?: string;
      year?: number | null;
      citations?: number | null;
      venue?: string;
      pdf_urls?: string[];
    }>;
    model?: string | null;
  }) =>
    jsonReq<{
      ok: boolean;
      scored_count: number;
      scores: Record<string, { score: number; reason: string; ai_scored: boolean }>;
      model_error?: ModelErrorInfo;
    }>("/api/discover/score", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  // 通用研究笔记文档
  listNotebooks: (params?: { project_id?: string; paper_id?: string; q?: string }) => {
    const sp = new URLSearchParams();
    if (params?.project_id) sp.set("project_id", params.project_id);
    if (params?.paper_id) sp.set("paper_id", params.paper_id);
    if (params?.q) sp.set("q", params.q);
    return jsonReq<{ notebooks: NotebookDoc[] }>(`/api/notebooks?${sp.toString()}`);
  },
  saveNotebook: (payload: {
    id?: string | null;
    title: string;
    content: string;
    project_id?: string | null;
    paper_id?: string | null;
  }) =>
    jsonReq<{ notebook: NotebookDoc }>("/api/notebooks", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  deleteNotebook: (id: string) =>
    jsonReq<{ ok: boolean }>(`/api/notebooks/${encodeURIComponent(id)}`, { method: "DELETE" }),
  streamPolishNotebook: (
    payload: {
      title?: string;
      content: string;
      instruction?: string;
      mode?: "replace" | "append";
      project_id?: string | null;
      model?: string | null;
    },
    onEvent: (ev: Record<string, unknown>) => void,
    signal?: AbortSignal,
  ) => consumeSSE("/api/notebooks/polish", payload, onEvent, signal),
  exportNotebook: async (title: string, content: string, format: "md" | "docx" = "md") => {
    const res = await fetch("/api/notebooks/export", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title, content, format }),
    });
    if (!res.ok) throw new Error(`导出失败 (${res.status})`);
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${title || "研究笔记"}.${format}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  },
};
