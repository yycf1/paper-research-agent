"""数据源解析纯函数测试（离线，不联网）。"""


from paper_agent.sources.arxiv import parse_atom
from paper_agent.sources.europepmc import parse_hit
from paper_agent.sources.openalex import parse_work, rebuild_abstract


def test_openalex_rebuild_abstract():
    inv = {"world": [1], "Hello": [0]}
    assert rebuild_abstract(inv) == "Hello world"
    assert rebuild_abstract({}) == ""


def test_openalex_keeps_repository_copies_before_landing_pages():
    paper = parse_work({
        "id": "https://openalex.org/W3217045679", "display_name": "Original fixture",
        "best_oa_location": {"pdf_url": "https://publisher.example/paper.pdf"},
        "open_access": {"oa_url": "https://doi.org/10.example/paper"},
        "locations": [
            {"is_oa": True, "pdf_url": "https://arxiv.org/pdf/2111.10778"},
            {"is_oa": True, "pdf_url": "https://arxiv.org/pdf/2111.10778"},
            {"is_oa": False, "pdf_url": "https://closed.example/paper.pdf"},
        ],
    })
    assert paper.pdf_urls[:2] == ["https://publisher.example/paper.pdf", "https://arxiv.org/pdf/2111.10778"]
    assert "https://closed.example/paper.pdf" not in paper.pdf_urls


def test_europepmc_parse_hit():
    hit = {
        "id": "36626471",
        "source": "MED",
        "pmcid": "PMC9860475",
        "title": "A <b>bold</b> study ",
        "authorString": "Smith J, Doe A",
        "pubYear": "2023",
        "citedByCount": 5,
        "doi": "10.1/x",
        "abstractText": "Abs.",
        "fullTextUrlList": {
            "fullTextUrl": [
                {"availability": "Open access", "documentStyle": "pdf",
                 "url": "https://europepmc.org/articles/PMC9860475?pdf=render"},
                {"availability": "Open access", "documentStyle": "html",
                 "url": "https://europepmc.org/articles/PMC9860475"},
            ]
        },
    }
    p = parse_hit(hit)
    assert p.source_id == "europepmc:PMC9860475"
    assert p.title == "A bold study"  # HTML 标签被剥离
    assert p.year == 2023
    assert p.pdf_urls == ["https://europepmc.org/articles/PMC9860475?pdf=render"]
    assert not p.abstract_only


def test_europepmc_parse_hit_abstract_only():
    hit = {"id": "123", "source": "MED", "title": "T", "pubYear": None,
           "fullTextUrlList": {"fullTextUrl": []}}
    p = parse_hit(hit)
    assert p.source_id == "europepmc:MED:123"
    assert p.abstract_only and p.pdf_urls == []


_ARXML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2401.12345v1</id>
    <title>  Attention
 Is All You Need </title>
    <summary>Abstract text.</summary>
    <published>2024-01-20T17:59:59Z</published>
    <author><name>A. Author</name></author>
    <author><name>B. Author</name></author>
    <link href="http://arxiv.org/pdf/2401.12345v1" type="application/pdf" rel="related"/>
  </entry>
</feed>
"""


def test_arxiv_parse_atom():
    papers = parse_atom(_ARXML)
    assert len(papers) == 1
    p = papers[0]
    assert p.source_id == "arxiv:2401.12345"  # 版本号已剥离
    assert p.title == "Attention Is All You Need"  # 换行空白已压缩
    assert p.year == 2024
    assert p.authors == ["A. Author", "B. Author"]
    assert p.pdf_urls == ["http://arxiv.org/pdf/2401.12345v1"]


def test_arxiv_parse_atom_no_link_falls_back():
    xml = _ARXML.replace(
        '<link href="http://arxiv.org/pdf/2401.12345v1" type="application/pdf" rel="related"/>',
        "",
    )
    p = parse_atom(xml)[0]
    assert p.pdf_urls == ["https://arxiv.org/pdf/2401.12345"]


def test_openalex_params_support_oa_offset_and_recent_citations():
    from paper_agent.sources.openalex import build_params

    params = build_params("graph rag", 25, 2022, oa_only=True, offset=25, sort="hot")
    assert params["page"] == 2
    assert params["sort"] == "cited_by_count:desc"
    assert "open_access.is_oa:true" in params["filter"]

    p = parse_work({
        "id": "https://openalex.org/W99",
        "display_name": "Graph RAG",
        "publication_year": 2024,
        "cited_by_count": 120,
        "primary_location": {"source": {"display_name": "NeurIPS"}},
        "counts_by_year": [{"year": 2026, "cited_by_count": 40}, {"year": 2025, "cited_by_count": 55}],
    })
    assert p.venue == "NeurIPS"
    assert p.recent_citations == 95


def test_semanticscholar_parse_and_params():
    from paper_agent.sources.semanticscholar import build_params, parse_paper

    p = parse_paper({
        "paperId": "abc123",
        "title": "Knowledge Graph Pruning",
        "authors": [{"name": "Alice"}, {"name": "Bob"}],
        "year": 2025,
        "abstract": "Pruning KG embeddings.",
        "citationCount": 42,
        "influentialCitationCount": 9,
        "venue": "ACL",
        "externalIds": {"DOI": "10.1000/kgp", "ArXiv": "2501.00001"},
        "openAccessPdf": {"url": "https://aclanthology.org/2025.acl.pdf"},
        "url": "https://www.semanticscholar.org/paper/abc123",
    })
    assert p.source_id == "semanticscholar:abc123"
    assert p.citations == 42 and p.influential_citations == 9
    assert p.venue == "ACL" and p.doi == "10.1000/kgp"
    assert p.pdf_urls == ["https://aclanthology.org/2025.acl.pdf", "https://arxiv.org/pdf/2501.00001"]

    params = build_params("kg", 30, 2021, year_to=2025, oa_only=True, offset=30)
    assert params["year"] == "2021-2025" and params["offset"] == 30 and "openAccessPdf" in params


def test_crossref_parse_and_params():
    from paper_agent.sources.crossref import build_params, parse_item

    p = parse_item({
        "DOI": "10.1145/123456",
        "title": ["基于知识图谱的检索增强生成"],
        "author": [{"given": "San", "family": "Zhang"}],
        "abstract": "<jats:p>Abstract This paper studies KG-RAG.</jats:p>",
        "issued": {"date-parts": [[2025, 3]]},
        "is-referenced-by-count": 31,
        "container-title": ["计算机学报"],
        "URL": "https://doi.org/10.1145/123456",
        "link": [{"URL": "https://example.org/p.pdf", "content-type": "application/pdf"}],
    })
    assert p.source_id == "crossref:10.1145/123456"
    assert p.venue == "计算机学报" and p.citations == 31 and p.year == 2025
    assert p.abstract == "This paper studies KG-RAG."
    assert p.pdf_urls == ["https://example.org/p.pdf"]

    params = build_params("知识图谱", 25, 2022, sort="citations", offset=25)
    assert params["sort"] == "is-referenced-by-count" and params["offset"] == 25


def test_dblp_parse_single_and_multi_authors_with_arxiv_pdf():
    from paper_agent.sources.dblp import parse_hit

    p = parse_hit({
        "info": {
            "key": "conf/neurips/Zhu25",
            "title": "Croppable Knowledge Graph Embedding.",
            "authors": {"author": {"text": "Yushan Zhu 0001"}},
            "year": "2025",
            "venue": "NeurIPS",
            "doi": "10.1000/crop",
            "ee": ["https://doi.org/10.1000/crop", "https://arxiv.org/abs/2506.02779"],
        }
    })
    assert p.source_id == "dblp:conf/neurips/Zhu25"
    assert p.title == "Croppable Knowledge Graph Embedding"
    assert p.authors == ["Yushan Zhu"]
    assert p.venue == "NeurIPS"
    assert p.pdf_urls == ["https://arxiv.org/pdf/2506.02779"]


def test_huggingface_and_core_parse():
    from paper_agent.sources.core_ac import parse_work as parse_core
    from paper_agent.sources.huggingface import parse_item as parse_hf

    hf = parse_hf({
        "paper": {
            "id": "2505.12345",
            "title": "Fast Agentic Search",
            "summary": "Fast multi-source search.",
            "authors": [{"name": "Li Wei"}],
            "publishedAt": "2025-05-10T00:00:00.000Z",
            "upvotes": 88,
            "organization": {"fullname": "OpenLab"},
        }
    })
    assert hf.source_id == "huggingface:2505.12345"
    assert hf.upvotes == 88 and hf.year == 2025
    assert hf.pdf_urls == ["https://arxiv.org/pdf/2505.12345"]
    assert "OpenLab" in hf.venue

    core = parse_core({
        "id": 998877,
        "title": "Open Access Benchmark",
        "authors": [{"name": "Jane Doe"}],
        "yearPublished": 2024,
        "doi": "10.1000/core",
        "citationCount": 18,
        "downloadUrl": "https://core.ac.uk/download/pdf/998877.pdf",
        "journals": [{"title": "JMLR"}],
    })
    assert core.source_id == "core:998877"
    assert core.venue == "JMLR" and core.citations == 18
    assert core.pdf_urls == ["https://core.ac.uk/download/pdf/998877.pdf"]
