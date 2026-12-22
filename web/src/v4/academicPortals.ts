export interface AcademicPortal {
  id: string;
  name: string;
  desc: string;
  homeUrl: string;
  searchUrl: (encodedQuery: string) => string;
}

export interface AcademicPortalGroup {
  id: string;
  label: string;
  items: AcademicPortal[];
}

export const ACADEMIC_PORTAL_GROUPS: AcademicPortalGroup[] = [
  {
    id: "cs_ai",
    label: "计算机与预印本",
    items: [
      {
        id: "arxiv",
        name: "arXiv",
        desc: "计算机、物理与数学预印本库，提供免费 PDF",
        homeUrl: "https://arxiv.org/",
        searchUrl: (q) => `https://arxiv.org/search/?query=${q}&searchtype=all`,
      },
      {
        id: "hf_papers",
        name: "HuggingFace Papers",
        desc: "AI 社区近期论文与代码关联",
        homeUrl: "https://huggingface.co/papers",
        searchUrl: (q) => `https://huggingface.co/papers?q=${q}`,
      },
      {
        id: "dblp",
        name: "DBLP",
        desc: "计算机领域会议与期刊目录",
        homeUrl: "https://dblp.org/",
        searchUrl: (q) => `https://dblp.org/search?q=${q}`,
      },
      {
        id: "openreview",
        name: "OpenReview",
        desc: "ICLR / NeurIPS / ICML 公开评审与全文",
        homeUrl: "https://openreview.net/",
        searchUrl: (q) => `https://openreview.net/search?term=${q}`,
      },
      {
        id: "acl",
        name: "ACL Anthology",
        desc: "NLP 与计算语言学会议论文库",
        homeUrl: "https://aclanthology.org/",
        searchUrl: (q) => `https://aclanthology.org/search/?q=${q}`,
      },
      {
        id: "ieee",
        name: "IEEE Xplore",
        desc: "电子电气与计算机工程期刊会议库",
        homeUrl: "https://ieeexplore.ieee.org/",
        searchUrl: (q) => `https://ieeexplore.ieee.org/search/searchresult.jsp?queryText=${q}`,
      },
      {
        id: "acm",
        name: "ACM Digital Library",
        desc: "计算机学会会议与期刊数据库",
        homeUrl: "https://dl.acm.org/",
        searchUrl: (q) => `https://dl.acm.org/action/doSearch?AllField=${q}`,
      },
    ],
  },
  {
    id: "general",
    label: "综合检索与引文",
    items: [
      {
        id: "gscholar",
        name: "Google Scholar",
        desc: "综合学术搜索引擎",
        homeUrl: "https://scholar.google.com/",
        searchUrl: (q) => `https://scholar.google.com/scholar?q=${q}`,
      },
      {
        id: "s2",
        name: "Semantic Scholar",
        desc: "学术语义检索与引文分析",
        homeUrl: "https://www.semanticscholar.org/",
        searchUrl: (q) => `https://www.semanticscholar.org/search?q=${q}`,
      },
      {
        id: "openalex",
        name: "OpenAlex",
        desc: "开放学术图谱与引文数据",
        homeUrl: "https://openalex.org/",
        searchUrl: (q) => `https://openalex.org/works?default.search=${q}`,
      },
      {
        id: "connected_papers",
        name: "Connected Papers",
        desc: "相关论文脉络可视化检索",
        homeUrl: "https://www.connectedpapers.com/",
        searchUrl: (q) => `https://www.connectedpapers.com/search?q=${q}`,
      },
      {
        id: "researchgate",
        name: "ResearchGate",
        desc: "学者主页与论文全文分享",
        homeUrl: "https://www.researchgate.net/",
        searchUrl: (q) => `https://www.researchgate.net/search/publication?q=${q}`,
      },
    ],
  },
  {
    id: "chinese",
    label: "中文文献平台",
    items: [
      {
        id: "cnki",
        name: "中国知网 (CNKI)",
        desc: "中文学术期刊与学位论文数据库",
        homeUrl: "https://www.cnki.net/",
        searchUrl: (q) => `https://kns.cnki.net/kns8s/search?kw=${q}`,
      },
      {
        id: "baidu_xueshu",
        name: "百度学术",
        desc: "中英文聚合检索与全文来源导航",
        homeUrl: "https://xueshu.baidu.com/",
        searchUrl: (q) => `https://xueshu.baidu.com/s?wd=${q}`,
      },
      {
        id: "wanfang",
        name: "万方数据",
        desc: "中文科技期刊、会议与学位论文",
        homeUrl: "https://www.wanfangdata.com.cn/",
        searchUrl: (q) => `https://s.wanfangdata.com.cn/paper?q=${q}`,
      },
      {
        id: "cqvip",
        name: "维普期刊",
        desc: "中文科技期刊全文检索平台",
        homeUrl: "https://qikan.cqvip.com/",
        searchUrl: (q) => `https://qikan.cqvip.com/Qikan/Search/Index?key=${q}`,
      },
      {
        id: "nstl",
        name: "NSTL 国家科技文献",
        desc: "国家科技图书文献中心中外文文献",
        homeUrl: "https://www.nstl.gov.cn/",
        searchUrl: (q) => `https://www.nstl.gov.cn/search.html?t=JournalPaper&q=${q}`,
      },
    ],
  },
  {
    id: "publishers",
    label: "主要出版商与期刊",
    items: [
      {
        id: "nature",
        name: "Nature",
        desc: "Nature 系列期刊",
        homeUrl: "https://www.nature.com/",
        searchUrl: (q) => `https://www.nature.com/search?q=${q}`,
      },
      {
        id: "science",
        name: "Science",
        desc: "AAAS Science 系列期刊",
        homeUrl: "https://www.science.org/",
        searchUrl: (q) => `https://www.science.org/action/doSearch?AllField=${q}`,
      },
      {
        id: "sciencedirect",
        name: "ScienceDirect",
        desc: "Elsevier 全学科期刊数据库",
        homeUrl: "https://www.sciencedirect.com/",
        searchUrl: (q) => `https://www.sciencedirect.com/search?qs=${q}`,
      },
      {
        id: "springer",
        name: "SpringerLink",
        desc: "Springer / LNCS 期刊与会议文集",
        homeUrl: "https://link.springer.com/",
        searchUrl: (q) => `https://link.springer.com/search?new-search=true&query=${q}`,
      },
      {
        id: "pubmed",
        name: "PubMed",
        desc: "NIH 生物医学与生命科学文献库",
        homeUrl: "https://pubmed.ncbi.nlm.nih.gov/",
        searchUrl: (q) => `https://pubmed.ncbi.nlm.nih.gov/?term=${q}`,
      },
    ],
  },
];

export function buildPortalUrl(portal: AcademicPortal, rawQuery: string): string {
  const clean = rawQuery.trim();
  if (!clean) return portal.homeUrl;
  return portal.searchUrl(encodeURIComponent(clean));
}
