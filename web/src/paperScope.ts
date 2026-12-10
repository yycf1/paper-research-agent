import type { Paper } from "./api";

export const MAX_SCOPE_PAPERS = 6;

export function paperReadiness(paper: Paper) {
  if (paper.has_index) return paper.index_mode === "fulltext" ? "可引原文" : "仅有摘要";
  return paper.has_local_file ? "待建索引" : "待补全文";
}
