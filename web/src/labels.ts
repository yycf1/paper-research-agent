/** 状态 → 中文标签（列表行、筛选 chips、详情页共用，M11 起统一中文显示）。
 *
 * 这里是「生命周期阶段」，不是「能不能用」：同一个 wording 要能回答
 * 「这篇到底处理到哪一步了、我现在能拿它做什么」，所以标签都写成动作完成态，
 * 帮助文案一律补上「能做什么 / 还差什么」，避免只有名词看不懂。
 */
export const STATUS_ORDER = [
  "discovered",
  "downloaded",
  "parsed",
  "analyzed",
  "indexed",
  "download_failed",
];

const LABELS: Record<string, string> = {
  discovered: "仅题录",
  downloaded: "已存原文",
  parsed: "文本已提取",
  analyzed: "已生成分析",
  indexed: "全流程就绪",
  download_failed: "下载失败",
};

export const STATUS_HELP: Record<string, string> = {
  discovered:
    "只有标题、作者、摘要这些题录信息，本地没有原文。研究助手能按摘要线索回答，但引用不到原文段落。",
  downloaded:
    "PDF / DOCX 已经存到本地，但还没提取文本，暂时不能问答，也看不到章节内容。",
  parsed:
    "已提取可读全文并写入知识库，研究助手里能引用到原文段落；实验结构和精读报告是否可用，以详情页的提示为准。",
  analyzed:
    "已用当前模型提取实验结构并生成精读报告，但还没建索引，暂时不能问答。",
  indexed:
    "全文、分析、索引三层都是最新的：既能问答并引用原文，也能看实验结构与精读报告。",
  download_failed:
    "上一次获取全文失败（来源拒绝、链接失效或超时）。题录仍保留，可以重试下载，或手动上传本地文件。",
};

/** 筛选条下方的一句话说明：直接回答「这些阶段到底差在哪」。 */
export const STAGE_EXPLANATION =
  "阶段 = 这篇论文走到了哪一步。「仅题录」没有原文；「文本已提取」起就有可读全文，研究助手能引用原文；「全流程就绪」表示分析产物也是最新的。保存题录不等于下载了原文。";

export function statusLabel(s: string): string {
  return LABELS[s] ?? s;
}

/** 数据源 → 展示名。检索表单的勾选、结果页的「各源候选」都用这一份，
 * 免得同一个源在两处一个叫 openalex 一个叫 OpenAlex。 */
export const SOURCE_LABELS: Record<string, string> = {
  openalex: "OpenAlex",
  europepmc: "Europe PMC",
  arxiv: "arXiv",
};

export function sourceLabel(s: string): string {
  return SOURCE_LABELS[s] ?? s;
}
