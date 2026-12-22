"""BM25 倒排索引缓存、中英学术术语扩展与 RRF 融合；复用 Chroma 文档块。"""
from __future__ import annotations

from collections import Counter, defaultdict
import math
import re
from typing import Iterable

from paper_agent.rag.vectorstore import Hit

# 面向科研论文的高频中英概念映射：解决中文提问检索英文论文时的词面零重合问题。
# 仅包含通用科研/机器学习/医学影像术语，不绑定任何单篇论文专有名词。
BILINGUAL_ACADEMIC_TERMS: dict[str, tuple[str, ...]] = {
    # 数据与实验设置
    "数据集": ("dataset", "datasets", "benchmark"),
    "测试集": ("test", "testing", "testset"),
    "训练集": ("train", "training", "trainset"),
    "验证集": ("validation", "val", "dev"),
    "划分": ("split", "partition", "fold", "cross-validation"),
    "交叉验证": ("cross-validation", "fold", "kfold"),
    "基线": ("baseline", "baselines", "benchmark"),
    "基准": ("benchmark", "baseline"),
    "样本": ("sample", "samples", "cohort", "patient", "patients"),
    "病例": ("case", "cases", "patient", "patients"),
    "预处理": ("preprocessing", "preprocess", "resize", "normalize", "normalization", "filter"),
    "数据增强": ("augmentation", "augment"),
    # 指标与结果
    "准确率": ("accuracy", "acc"),
    "精确率": ("precision",),
    "精度": ("accuracy", "precision"),
    "召回率": ("recall", "sensitivity"),
    "敏感度": ("sensitivity", "recall"),
    "特异度": ("specificity",),
    "像素精度": ("pixel", "accuracy"),
    "指标": ("metric", "metrics", "score", "performance"),
    "评估": ("evaluation", "evaluate", "protocol"),
    "实验结果": ("results", "experiment", "performance", "table"),
    "性能": ("performance", "results", "accuracy"),
    "提升": ("improve", "improvement", "gain", "outperform", "better"),
    "提高": ("improve", "improvement", "gain"),
    "平均": ("average", "mean", "avg"),
    "系数": ("coefficient", "score"),
    "曲线下面积": ("auc", "auroc", "roc"),
    "消融": ("ablation", "ablations", "component"),
    # 模型、结构与训练
    "模型": ("model", "network", "architecture"),
    "框架": ("framework", "pipeline", "architecture"),
    "架构": ("architecture", "framework", "backbone"),
    "结构": ("structure", "architecture", "network", "layer"),
    "编码器": ("encoder",),
    "解码器": ("decoder",),
    "注意力": ("attention", "self-attention"),
    "特征": ("feature", "features", "representation"),
    "融合": ("fusion", "fuse", "combine", "aggregate"),
    "嵌入": ("embedding", "embeddings", "representation"),
    "多层感知机": ("mlp", "perceptron", "multi-layer"),
    "主干": ("backbone", "encoder"),
    "两阶段": ("two-stage", "stage", "phase"),
    "阶段": ("stage", "phase", "step"),
    "优化器": ("optimizer", "adam", "adamw", "sgd"),
    "学习率": ("learning", "rate", "lr"),
    "损失函数": ("loss", "objective"),
    "损失": ("loss", "objective"),
    "对比损失": ("contrastive", "loss", "infonce"),
    "对比学习": ("contrastive", "self-supervised"),
    "自监督": ("self-supervised", "ssl", "pretrain"),
    "监督": ("supervised",),
    "自适应": ("adaptive",),
    "超参数": ("hyperparameter", "hyper-parameter", "parameter"),
    "参数": ("parameter", "parameters", "hyperparameter"),
    "权重": ("weight", "weights", "lambda"),
    "批大小": ("batch", "size"),
    "批量": ("batch", "size"),
    "迭代": ("epoch", "epochs", "iteration"),
    "训练": ("train", "training"),
    "推理": ("inference", "prediction"),
    "复杂度": ("complexity", "flops", "latency", "runtime"),
    # 常见科研任务与领域词
    "分割": ("segmentation", "segment"),
    "分类": ("classification", "classify", "classifier"),
    "检测": ("detection", "detect", "detector"),
    "预测": ("prediction", "predict"),
    "推荐": ("recommendation", "recommender", "rec"),
    "多行为": ("multi-behavior", "behavior", "interaction"),
    "行为": ("behavior", "behaviour", "interaction"),
    "用户": ("user", "users"),
    "图神经网络": ("graph", "gnn", "gcn", "gat"),
    "知识图谱": ("knowledge", "graph", "kg"),
    "点互信息": ("pmi", "mutual", "information"),
    "医学影像": ("medical", "imaging", "image", "mri", "ct", "pet"),
    "影像": ("image", "imaging", "mri", "ct", "pet", "fundus"),
    "眼底": ("fundus", "retinal", "optic"),
    "青光眼": ("glaucoma", "optic", "fundus"),
    "肿瘤": ("tumor", "tumour", "lesion", "cancer"),
    "脑肿瘤": ("brain", "tumor", "glioma", "brats"),
    "药物": ("drug", "ddi", "interaction", "molecular"),
    "蛋白质": ("protein", "residue", "sequence"),
    "分子": ("molecular", "molecule", "compound"),
    "临床": ("clinical", "patient", "diagnosis"),
    "语言模型": ("language", "model", "llm", "transformer", "bert"),
    "大语言模型": ("llm", "language", "model"),
    "检索增强": ("rag", "retrieval", "augmented"),
    "智能体": ("agent", "agents", "agentic"),
    # 论文结构与元信息
    "摘要": ("abstract",),
    "引言": ("introduction",),
    "方法": ("method", "methods", "methodology", "approach"),
    "相关工作": ("related", "work"),
    "结论": ("conclusion", "conclusions", "summary"),
    "局限": ("limitation", "limitations", "weakness", "future"),
    "不足": ("limitation", "limitations", "future"),
    "核心问题": ("problem", "challenge", "motivation", "objective"),
    "目标": ("objective", "target", "task", "goal"),
    "会议": ("conference", "proceedings", "ijcai", "cvpr", "neurips", "icml", "acl", "aaai"),
    "期刊": ("journal", "published", "transactions"),
    "发表": ("published", "proceedings", "conference", "journal"),
    "获取": ("available", "github", "repository", "download", "public"),
    "来源": ("source", "available", "github", "dataset"),
    "开源": ("github", "open-source", "code", "repository", "available"),
    "代码": ("code", "github", "implementation", "repository"),
    "比较": ("compare", "comparison", "versus", "baseline"),
    "对比": ("compare", "comparison", "contrastive", "baseline"),
}

_EXPANSION_WEIGHT = 0.5
_TITLE_WEIGHT = 0.4


def tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+(?:[-_.][a-z0-9]+)*", text.lower())
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        words.extend(run if len(run) == 1 else (run[i:i + 2] for i in range(len(run) - 1)))
    return words


def query_term_weights(query: str, *, expand_bilingual: bool = True) -> dict[str, float]:
    """抽取查询词及其权重：原查询词权重 1.0，双语扩展词权重 0.5（不覆盖原词）。"""
    weights: dict[str, float] = {t: 1.0 for t in tokens(query)}
    if not expand_bilingual or not query:
        return weights
    for zh_term, en_terms in BILINGUAL_ACADEMIC_TERMS.items():
        if zh_term in query:
            for en in en_terms:
                for tok in tokens(en):
                    weights.setdefault(tok, _EXPANSION_WEIGHT)
    return weights


class BM25Index:
    """基于内存倒排表的 BM25 索引；支持全库复用与按论文范围快速过滤。"""

    def __init__(
        self,
        corpus: list[Hit],
        postings: dict[str, list[tuple[int, int]]],
        doc_lengths: list[int],
        title_postings: dict[str, list[tuple[int, int]]],
        title_lengths: list[int],
        doc_paper_ids: list[str],
        multi_paper: bool,
    ):
        self.corpus = corpus
        self.postings = postings
        self.doc_lengths = doc_lengths
        self.avgdl = max(1.0, sum(doc_lengths) / len(doc_lengths)) if doc_lengths else 1.0
        self.title_postings = title_postings
        self.title_lengths = title_lengths
        self.avg_title_len = max(1.0, sum(title_lengths) / len(title_lengths)) if title_lengths else 1.0
        self.doc_paper_ids = doc_paper_ids
        self.multi_paper = multi_paper
        self._paper_doc_indices: dict[str, list[int]] = defaultdict(list)
        for i, pid in enumerate(doc_paper_ids):
            self._paper_doc_indices[pid].append(i)

    @classmethod
    def build(cls, corpus: list[Hit]) -> BM25Index:
        postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        doc_lengths: list[int] = []
        title_postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        title_lengths: list[int] = []
        doc_paper_ids: list[str] = []
        unique_papers: set[str] = set()
        for idx, hit in enumerate(corpus):
            doc_paper_ids.append(hit.paper_id)
            if hit.paper_id:
                unique_papers.add(hit.paper_id)
            tf = Counter(tokens(hit.text))
            doc_lengths.append(sum(tf.values()))
            for term, freq in tf.items():
                postings[term].append((idx, freq))
            ttf = Counter(tokens(hit.title)) if hit.title else Counter()
            title_lengths.append(sum(ttf.values()))
            for term, freq in ttf.items():
                title_postings[term].append((idx, freq))
        return cls(
            corpus=list(corpus),
            postings=dict(postings),
            doc_lengths=doc_lengths,
            title_postings=dict(title_postings),
            title_lengths=title_lengths,
            doc_paper_ids=doc_paper_ids,
            multi_paper=len(unique_papers) > 1,
        )

    def _score_field(
        self,
        term_weights: dict[str, float],
        postings: dict[str, list[tuple[int, int]]],
        lengths: list[int],
        avgdl: float,
        n_docs: int,
        allowed_indices: set[int] | None,
        field_scale: float,
        scores: dict[int, float],
    ) -> None:
        if n_docs <= 0:
            return
        for term, weight in term_weights.items():
            plist = postings.get(term)
            if not plist:
                continue
            if allowed_indices is None:
                df = len(plist)
                matched = plist
            else:
                matched = [(i, freq) for i, freq in plist if i in allowed_indices]
                df = len(matched)
                if not df:
                    continue
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5)) * weight * field_scale
            for idx, freq in matched:
                dl = lengths[idx]
                scores[idx] = scores.get(idx, 0.0) + idf * freq * 2.5 / (freq + 1.5 * (0.25 + 0.75 * dl / avgdl))

    def search(
        self,
        query: str,
        k: int,
        *,
        allowed_paper_ids: Iterable[str] | None = None,
        expand_bilingual: bool = True,
        use_title: bool = True,
    ) -> list[Hit]:
        if not self.corpus or k < 1:
            return []
        term_weights = query_term_weights(query, expand_bilingual=expand_bilingual)
        if not term_weights:
            return []

        allowed_indices: set[int] | None = None
        n_docs = len(self.corpus)
        avgdl = self.avgdl
        avg_title_len = self.avg_title_len
        enable_title = use_title and self.multi_paper

        if allowed_paper_ids is not None:
            allowed_set = set(allowed_paper_ids)
            if not allowed_set:
                return []
            indices: list[int] = []
            for pid in allowed_set:
                indices.extend(self._paper_doc_indices.get(pid, ()))
            if not indices:
                return []
            allowed_indices = set(indices)
            n_docs = len(allowed_indices)
            avgdl = max(1.0, sum(self.doc_lengths[i] for i in allowed_indices) / n_docs)
            avg_title_len = max(1.0, sum(self.title_lengths[i] for i in allowed_indices) / n_docs)
            enable_title = use_title and len(allowed_set) > 1

        scores: dict[int, float] = {}
        self._score_field(
            term_weights, self.postings, self.doc_lengths, avgdl, n_docs, allowed_indices, 1.0, scores
        )
        if enable_title:
            self._score_field(
                term_weights,
                self.title_postings,
                self.title_lengths,
                avg_title_len,
                n_docs,
                allowed_indices,
                _TITLE_WEIGHT,
                scores,
            )
        ranked = sorted(scores.items(), key=lambda x: (-x[1], x[0]))[:k]
        return [self.corpus[idx] for idx, _ in ranked]


def bm25(
    query: str,
    corpus: list[Hit],
    k: int,
    *,
    expand_bilingual: bool = True,
    use_title: bool = True,
) -> list[Hit]:
    """无状态单次 BM25（兼容测试与快照离线评测）；高频查询优先复用 BM25Index。"""
    if not corpus or k < 1:
        return []
    return BM25Index.build(corpus).search(query, k, expand_bilingual=expand_bilingual, use_title=use_title)


def fuse(*rankings: list[Hit], k: int) -> list[Hit]:
    scores: dict[str, float] = {}
    hits: dict[str, Hit] = {}
    for ranking in rankings:
        seen = set()
        for rank, hit in enumerate(ranking, 1):
            key = hit.chunk_id or f"{hit.paper_id}:{hit.section}:{hit.page}:{hit.text}"
            if key in seen:
                continue
            seen.add(key)
            hits.setdefault(key, hit)
            scores[key] = scores.get(key, 0) + 1 / (60 + rank)
    return [hits[key] for key in sorted(scores, key=lambda key: -scores[key])[:k]]
