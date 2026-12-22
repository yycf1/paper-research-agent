export interface PaperOfficialLink {
  url: string;
  label: string;
}

/** 根据题录元数据提取最可靠的官方原文页链接（DOI / 出版商落地页 / arXiv / OpenAlex / 开放 PDF 链接）。 */
export function getPaperOfficialLink(paper: {
  source?: string | null;
  source_id?: string | null;
  doi?: string | null;
  landing_page?: string | null;
  pdf_urls?: string[] | null;
}): PaperOfficialLink | null {
  const landing = (paper.landing_page || "").trim();
  if (/^https?:\/\//i.test(landing)) {
    if (/doi\.org\//i.test(landing)) return { url: landing, label: "DOI 原文" };
    if (/arxiv\.org\//i.test(landing)) return { url: landing, label: "arXiv 原文" };
    return { url: landing, label: "官方原文" };
  }

  const rawDoi = (paper.doi || "").trim();
  if (rawDoi) {
    const cleanDoi = rawDoi
      .replace(/^https?:\/\/(dx\.)?doi\.org\//i, "")
      .replace(/^doi:\s*/i, "")
      .trim();
    if (cleanDoi) {
      return { url: `https://doi.org/${cleanDoi}`, label: "DOI 原文" };
    }
  }

  const firstPdf = (paper.pdf_urls || []).find((u) => /^https?:\/\//i.test(u));
  if (firstPdf) {
    return { url: firstPdf, label: "原文链接" };
  }

  const sid = (paper.source_id || "").trim();
  if (paper.source === "arxiv" && sid) {
    const clean = sid.replace(/^arxiv:/i, "");
    if (clean) return { url: `https://arxiv.org/abs/${encodeURIComponent(clean)}`, label: "arXiv 原文" };
  }
  if (paper.source === "openalex" && sid) {
    const clean = sid.replace(/^openalex:/i, "");
    if (/^W\d+$/i.test(clean)) return { url: `https://openalex.org/${clean}`, label: "OpenAlex" };
  }
  return null;
}
