import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "astra_screening_sources.py"
spec = importlib.util.spec_from_file_location("astra_screening_sources", MODULE_PATH)
sources = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sources)

ARTICLE = {"pmid": "123", "pmcid": "PMC456", "title": "Nutrients and cardiovascular events"}
BODY = ("Methods and results from the prospective cohort describe cardiovascular outcomes. " * 20)
URL = "https://pmc.ncbi.nlm.nih.gov/articles/PMC456/"
PDF_URL = URL + "pdf/article.pdf"


def xml(*, pmid="123", pmcid="456", title=ARTICLE["title"], body=BODY, pdf=False):
    link = f'<self-uri xmlns:xlink="http://www.w3.org/1999/xlink" content-type="pdf" xlink:href="{PDF_URL}"/>' if pdf else ""
    return (f'<pmc-articleset><article><front><article-meta><article-id pub-id-type="pmid">{pmid}</article-id>'
            f'<article-id pub-id-type="pmc">{pmcid}</article-id><title-group><article-title>{title}</article-title>'
            f'</title-group>{link}</article-meta></front><body><sec><title>Results</title><p>{body}</p>'
            '</sec></body></article></pmc-articleset>').encode()


def html(*, pmid="123", body=BODY, section=True, pdf=False, abstract=False):
    pdf_meta = f'<meta name="citation_pdf_url" content="{PDF_URL}">' if pdf else ""
    content = f'<section class="{"abstract" if abstract else "sec"}">{body}</section>' if section else body
    return (f'<html><head><link rel="canonical" href="{URL}"><meta name="citation_pmid" content="{pmid}">'
            f'<meta name="citation_title" content="{ARTICLE["title"]}">{pdf_meta}</head><body>'
            f'<div class="pmc-article-section" data-article-id="PMC456">{content}</div></body></html>').encode()


def unavailable(*args):
    raise RuntimeError("transport failure secret=DO_NOT_WRITE_THIS")


@pytest.fixture(autouse=True)
def jats_parser(monkeypatch):
    # Import the repository helper without importing its app/network setup.
    import types
    import xml.etree.ElementTree as ET
    module = types.ModuleType("scripts.monthly_evidence_update")
    module.jats_to_text = lambda raw: "\n".join("".join(n.itertext()) for n in ET.fromstring(raw).iter() if n.tag in {"title", "p", "td", "th"})
    monkeypatch.setitem(sys.modules, "scripts.monthly_evidence_update", module)


def test_lazy_xml_identity_and_durable_success(tmp_path):
    calls = []
    load = sources.build_full_text_loader(tmp_path, fetch_xml=lambda cid: calls.append(cid) or xml(), fetch_url=unavailable)
    assert calls == []
    assert not list(tmp_path.iterdir())
    result = load(ARTICLE)
    assert calls == ["PMC456"]
    assert result["status"] == "full_text"
    assert result["source_format"] == "jats_xml"
    assert result["identity_verified"] is True
    assert result["sha256"] == hashlib.sha256(result["text"].encode()).hexdigest()
    assert result["receipt"]["expected_identity"] == ARTICLE
    # Mutation of caller's copy cannot alter this instance or sealed disk cache.
    result["text"] = "tampered"
    assert load(ARTICLE)["text"] != "tampered"
    resumed = sources.build_full_text_loader(tmp_path, fetch_xml=unavailable, fetch_url=unavailable)
    assert resumed(ARTICLE)["status"] == "full_text"


@pytest.mark.parametrize("kwargs", [{"pmid": "999"}, {"pmcid": "999"}, {"title": "Other report"}])
def test_wrong_xml_article_fails_closed(tmp_path, kwargs):
    load = sources.build_full_text_loader(tmp_path, fetch_xml=lambda _: xml(**kwargs), fetch_url=unavailable)
    result = load(ARTICLE)
    assert result["status"] == "unavailable"
    assert result["text"] == ""
    assert result["identity_verified"] is False
    assert "DO_NOT_WRITE_THIS" not in json.dumps(result)


def test_verified_html_fallback(tmp_path):
    calls = []
    load = sources.build_full_text_loader(tmp_path, fetch_xml=unavailable,
        fetch_url=lambda url: calls.append(url) or (html(), URL))
    result = load(ARTICLE)
    assert calls == [URL]
    assert result["status"] == "full_text"
    assert result["source_format"] == "pmc_html"
    assert result["receipt"]["attempts"] == [{"route": "efetch", "reason": "RuntimeError"}]


@pytest.mark.parametrize("page,final_url", [(html(pmid="999"), URL), (html(), URL.replace("PMC456", "PMC999")), (html(abstract=True), URL)])
def test_html_wrong_identity_or_abstract_only_not_fulltext(tmp_path, page, final_url):
    load = sources.build_full_text_loader(tmp_path, fetch_xml=unavailable, fetch_url=lambda _: (page, final_url))
    assert load(ARTICLE)["status"] == "unavailable"


def test_pdf_only_stub_can_yield_verified_pdf_no_r3_exclusion(tmp_path):
    calls = []
    raw_pdf = b"%PDF-1.4 synthetic test payload"
    def fetch(url):
        calls.append(url)
        if url == URL:
            return html(body="This article is available only as a PDF.", section=False, pdf=True), URL
        return raw_pdf, PDF_URL
    load = sources.build_full_text_loader(tmp_path, fetch_xml=unavailable, fetch_url=fetch,
        pdf_extractor=lambda _: ARTICLE["title"] + "\n" + BODY)
    result = load(ARTICLE)
    assert calls == [URL, PDF_URL]
    assert result["status"] == "full_text"
    assert result["source_format"] == "pmc_pdf"
    assert result["receipt"]["raw_sha256"] == hashlib.sha256(raw_pdf).hexdigest()
    assert "EXCLUDE" not in json.dumps(result)


@pytest.mark.parametrize("pdf_text", ["", "Different paper without article identifiers. " * 30])
def test_unreadable_or_unverified_pdf_stays_unavailable(tmp_path, pdf_text):
    def fetch(url):
        if url == URL:
            return html(body="PDF only.", section=False, pdf=True), URL
        return b"%PDF-1.4 test", PDF_URL
    load = sources.build_full_text_loader(tmp_path, fetch_xml=unavailable, fetch_url=fetch,
        pdf_extractor=lambda _: pdf_text)
    assert load(ARTICLE)["status"] == "unavailable"


def test_invalid_identifier_no_transport_or_path_escape(tmp_path):
    calls = []
    load = sources.build_full_text_loader(tmp_path, fetch_xml=lambda _: calls.append(1), fetch_url=lambda _: calls.append(2))
    result = load({**ARTICLE, "pmid": "../../escape"})
    assert calls == []
    assert result["status"] == "unavailable"
    assert not list(tmp_path.iterdir())


def test_cache_tamper_is_refetched_and_receipts_bound_to_title(tmp_path):
    count = []
    load = sources.build_full_text_loader(tmp_path, fetch_xml=lambda _: xml(), fetch_url=unavailable)
    load(ARTICLE)
    cache = next((tmp_path / "astra_full_text_sources").glob("*.json"))
    saved = json.loads(cache.read_text());saved["text"] += " forged"
    cache.write_text(json.dumps(saved))
    fresh = sources.build_full_text_loader(tmp_path, fetch_xml=lambda cid: count.append(cid) or xml(), fetch_url=unavailable)
    assert fresh(ARTICLE)["status"] == "full_text"
    assert count == ["PMC456"]
    assert fresh({**ARTICLE, "title": "Different report"})["status"] == "unavailable"


def test_failure_memoized_once_then_retry_next_run(tmp_path):
    calls = []
    def fail_xml(cid):
        calls.append(cid)
        raise RuntimeError("temporary")
    first = sources.build_full_text_loader(tmp_path, fetch_xml=fail_xml, fetch_url=unavailable)
    first(ARTICLE);first(ARTICLE)
    assert calls == ["PMC456"]
    second = sources.build_full_text_loader(tmp_path, fetch_xml=lambda _: xml(), fetch_url=unavailable)
    assert second(ARTICLE)["status"] == "full_text"
