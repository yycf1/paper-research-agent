export type HighlightColor = "yellow" | "blue" | "red";

export interface BBoxRect {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

export interface ReadinessInfo {
  state: "ready" | "indexing" | "abstract_only" | "needs_pdf";
  label: string;
  has_pdf: boolean;
  can_ask: boolean;
}

export interface PaperProjectChip {
  id: string;
  name: string;
  color: string;
}

export interface PaperItem {
  source_id: string;
  source: string;
  title: string;
  authors: string[];
  year: number | null;
  doi: string | null;
  citations: number | null;
  has_pdf: boolean;
  has_local_file: boolean;
  local_file_type: string | null;
  pdf_urls?: string[];
  landing_page?: string | null;
  abstract_only?: boolean;
  abstract?: string;
  abstract_preview?: string;
  status: string;
  error?: string | null;
  error_code?: string | null;
  download_attempts?: number;
  needs_manual?: boolean;
  manual_reason?: string;
  added_at: string;
  has_index?: boolean;
  readiness?: ReadinessInfo;
  projects?: PaperProjectChip[];
}

export type FetchCandidateBucket = "fresh" | "transient" | "restricted";

export interface FetchCandidateItem extends PaperItem {
  bucket: FetchCandidateBucket;
}

export interface FetchCandidateCounts {
  total: number;
  fresh: number;
  transient: number;
  restricted: number;
}

export interface PaperDetail extends PaperItem {
  abstract: string;
  full_text: string | null;
  reader_version?: string;
}

export interface LibraryCounts {
  all: number;
  with_pdf: number;
  abstract_only: number;
  retryable: number;
  unassigned: number;
}

export type LibrarySortKey = "pdf_first" | "added_desc" | "year_desc" | "citations_desc";

export interface ProjectSummary {
  id: string;
  name: string;
  description: string;
  color: string;
  is_demo: boolean;
  paper_count: number;
  card_count: number;
  comparison_count: number;
  draft_count: number;
  created_at: string;
  updated_at: string;
}

export interface MarginCard {
  id: string;
  paper_id: string;
  paper_title?: string;
  project_id: string | null;
  color: HighlightColor;
  quote: string;
  note: string;
  page: number;
  section: string;
  bbox: BBoxRect[];
  created_at: string;
  updated_at: string;
}

export interface ComparisonCitation {
  paper_id: string;
  title?: string;
  page: number;
  quote: string;
  bbox?: BBoxRect[];
}

export interface ComparisonCell {
  text: string;
  citations: ComparisonCitation[];
}

export interface ComparisonColumn {
  key: string;
  label: string;
}

export interface ComparisonRow {
  paper_id: string;
  title: string;
  year: number | null;
  cells: Record<string, ComparisonCell>;
}

export interface ProjectComparison {
  id: string;
  project_id: string;
  title: string;
  paper_ids: string[];
  columns: ComparisonColumn[];
  rows: ComparisonRow[];
  warnings: string[];
  created_at: string;
  updated_at: string;
}

export interface ProjectDraft {
  id: string;
  project_id: string;
  paper_id?: string;
  project_name?: string;
  project_color?: string;
  title: string;
  content: string;
  source_card_ids: string[];
  source_comparison_ids: string[];
  created_at: string;
  updated_at: string;
}

export type NotebookDoc = ProjectDraft;

export interface ProjectDetail {
  project: ProjectSummary;
  papers: PaperItem[];
  cards: MarginCard[];
  comparisons: ProjectComparison[];
  drafts: ProjectDraft[];
}

export interface RecentReadingItem {
  paper_id: string;
  title: string;
  authors: string[];
  year: number | null;
  has_local_file: boolean;
  last_page: number;
  total_pages: number;
  project_id: string | null;
  last_opened_at: string;
}

export interface BackgroundJobItem {
  source_id: string;
  title?: string;
  status: "pending" | "running" | "done" | "failed" | "cancelled" | "interrupted";
  detail?: string;
  state?: string;
  elapsed_ms?: number;
  pdf_downloaded?: boolean;
  has_local_file?: boolean;
  in_library?: boolean;
  doi?: string | null;
  landing_page?: string | null;
  pdf_urls?: string[];
  year?: number | null;
  error_code?: string | null;
}

export interface BackgroundJob {
  id: string;
  kind: string;
  status: "running" | "done" | "failed" | "error" | "interrupted" | "cancelled";
  started_at?: number;
  finished_at?: number;
  result: {
    project_id?: string | null;
    source_ids?: string[];
    total?: number;
    completed?: number;
    succeeded?: number;
    failed?: number;
    cancelled?: number;
    cancel_requested?: boolean;
    current_source_id?: string | null;
    updated_at?: number;
    items?: BackgroundJobItem[];
  };
  error?: string | null;
}

export interface WorkbenchData {
  projects: ProjectSummary[];
  recent_reading: RecentReadingItem[];
  stats: {
    total_papers: number;
    ready_papers: number;
    project_count: number;
    card_count: number;
    notebook_count?: number;
  };
  active_jobs: BackgroundJob[];
}

export interface FavoriteModel {
  id: string;
  label: string;
  thinking: "auto" | "off" | "on";
  status?: "ok" | "expired" | "error" | "unknown";
  last_error?: string;
}

export interface SettingsData {
  base_url: string;
  model: string;
  protocol: "openai" | "anthropic";
  api_key_masked: string;
  has_key: boolean;
  theme: "light" | "dark";
  notes_in_retrieval: boolean;
  llm: {
    base_url: string;
    model: string;
    protocol: "openai" | "anthropic";
    api_key_masked: string;
    has_key: boolean;
    thinking: boolean;
    models: FavoriteModel[];
  };
  embedding: {
    base_url: string;
    model: string;
    api_key_masked: string;
    has_key: boolean;
  };
  reranker: {
    enabled: boolean;
    base_url: string;
    model: string;
    api_key_masked: string;
    has_key: boolean;
  };
  sources: {
    openalex: boolean;
    semanticscholar: boolean;
    crossref: boolean;
    dblp: boolean;
    arxiv: boolean;
    huggingface: boolean;
    europepmc: boolean;
    core: boolean;
  };
  source_keys?: {
    openalex: { has_key: boolean; api_key_masked: string };
    semanticscholar: { has_key: boolean; api_key_masked: string };
    core: { has_key: boolean; api_key_masked: string };
  };
  proxy: string;
}

export interface PaperTocItem {
  id: string;
  level: number;
  title: string;
  page: number;
  y0: number;
}

export interface PaperLayout {
  total_pages: number;
  pages: Array<{ page: number; width: number; height: number }>;
  toc: PaperTocItem[];
  tables: Array<{ id: string; page: number; section: string; rows: number; cols: number; bbox: number[] }>;
  blocks: Array<{ id: string; page: number; section: string; kind: string; text: string; bbox: number[] }>;
}

export interface AgentStep {
  step_id: string;
  tool: string;
  label: string;
  status: "running" | "ok" | "degraded" | "error";
  duration_ms?: number;
  summary?: string;
  args?: string;
}

export interface CitationItem {
  n: number;
  paper_id: string;
  title: string;
  section: string;
  page: number;
  quote: string;
  bbox: BBoxRect[];
  kind?: string;
  notebook_id?: string;
}

export interface DiscoverySourceStatus {
  source: string;
  label: string;
  status: "searching" | "retrying" | "ok" | "degraded";
  retried?: boolean;
  hits: number;
  duration_ms?: number;
  detail: string;
}

export type DiscoverMode = "fast" | "ai";
export type DiscoverSortKey = "relevance" | "citations" | "hot" | "newest" | "pdf_first" | "ai_score";
export type DiscoverFieldKey = "all" | "title" | "abstract";

export interface DiscoveryCandidate {
  source: string;
  source_id: string;
  title: string;
  authors: string[];
  abstract: string;
  year: number | null;
  doi: string | null;
  citations: number | null;
  venue?: string;
  influential_citations?: number | null;
  recent_citations?: number | null;
  upvotes?: number | null;
  hot_score?: number;
  citation_velocity?: number;
  matched_sources?: string[];
  has_pdf: boolean;
  pdf_urls: string[];
  landing_page: string | null;
  abstract_only: boolean;
  duplicate_of: string | null;
  in_project: boolean;
  score: number;
  reason: string;
  ai_scored?: boolean;
}

export interface DiscoveryResult {
  queries: string[];
  focus?: string;
  source_status: Record<string, DiscoverySourceStatus>;
  candidates: DiscoveryCandidate[];
  total_hits: number;
  elapsed_ms?: number;
}

export interface ModelErrorInfo {
  code: string;
  model: string;
  message: string;
  raw_error?: string;
  fallback_models: FavoriteModel[];
}

export interface NoteActionItem {
  id: string;
  op: "create" | "update";
  mode: "create" | "append" | "replace_section" | "replace";
  notebook_id: string;
  title: string;
  project_id?: string;
  paper_id?: string;
  section_heading?: string;
  summary: string;
  char_count: number;
  headings?: string[];
  content_preview?: string;
  previous_title?: string | null;
  previous_content?: string | null;
  notebook?: NotebookDoc;
}

export interface ChatMessageItem {
  id: string;
  role: "user" | "assistant";
  content: string;
  thinking?: string;
  steps?: AgentStep[];
  citations?: CitationItem[];
  discovery?: DiscoveryResult | null;
  comparison?: ProjectComparison | null;
  note_actions?: NoteActionItem[];
  model?: string;
  usage?: { prompt?: number; completion?: number; total?: number; model?: string };
  elapsed_ms?: number;
  selected_quote?: { paper_id: string; page: number; quote: string; bbox?: BBoxRect[] } | null;
  model_error?: ModelErrorInfo | null;
  streaming?: boolean;
}

export interface ReaderJumpTarget {
  paperId: string;
  page?: number;
  quote?: string;
  bbox?: BBoxRect[];
  projectId?: string | null;
  paperTitle?: string;
  hasLocalPdf?: boolean;
  nonce?: number;
}
