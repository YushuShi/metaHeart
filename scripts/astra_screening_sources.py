"""Lazy, identity-verified official full text for abstract-unresolved Astra review.

This loader has no model calls and never applies the separate R3 PDF-only
exclusion. Construction performs no I/O. Each article is fetched only when the
returned callable is invoked; successful sources are sealed for durable reuse.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
import subprocess
import tempfile
import threading
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable

POLICY_VERSION = "metaheart-astra-full-text-v1"
MAX_SOURCE_BYTES = 30 * 1024 * 1024
MIN_BODY_CHARACTERS = 500
FORMATS = {"efetch": "jats_xml", "html": "pmc_html", "pdf": "pmc_pdf"}


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _seal(value: dict) -> str:
    return _hash(json.dumps(value, sort_keys=True, ensure_ascii=False,
                            separators=(",", ":")).encode("utf-8"))


def _normal(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"[^\w]+", " ", text.casefold()).strip()


def _identity(article: dict) -> dict:
    return {"pmid": str(article.get("pmid") or "").strip(),
            "pmcid": str(article.get("pmcid") or "").strip().upper(),
            "title": str(article.get("title") or "").strip()}


def _tag(node: ET.Element) -> str:
    return node.tag.rsplit("}", 1)[-1]


def _children(node: ET.Element, name: str) -> list:
    return [child for child in node if _tag(child) == name]


def _official_url(url: str, pmcid: str, *, pdf: bool = False) -> bool:
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != "https" or parsed.hostname != "pmc.ncbi.nlm.nih.gov"
            or parsed.username or parsed.password or parsed.port not in (None, 443)
            or parsed.query or parsed.fragment):
        return False
    base = f"/articles/{pmcid}/"
    if pdf:
        return bool(re.fullmatch(re.escape(base) + r"pdf/[^/]+\.pdf", parsed.path,
                                 flags=re.IGNORECASE))
    return parsed.path == base


def _xml_source(raw: bytes, expected: dict) -> tuple[str, list[str]]:
    # Do not resolve DTD/entities; NCBI's standard external declaration is fine,
    # but custom entities are not part of the official article contract.
    if b"<!ENTITY" in raw.upper():
        raise ValueError("unsupported_xml_entities")
    root = ET.fromstring(raw)
    articles = [root] if _tag(root) == "article" else _children(root, "article")
    if len(articles) != 1:
        raise ValueError("ambiguous_xml_article")
    article = articles[0]
    fronts = _children(article, "front")
    metas = _children(fronts[0], "article-meta") if len(fronts) == 1 else []
    if len(metas) != 1:
        raise ValueError("missing_xml_identity")
    meta = metas[0]
    ids: dict[str, list[str]] = {}
    for item in _children(meta, "article-id"):
        ids.setdefault(str(item.get("pub-id-type")), []).append("".join(item.itertext()).strip())
    pmcids = ids.get("pmcid", []) + ids.get("pmc", [])
    pmcids = [p.upper() if p.upper().startswith("PMC") else "PMC" + p for p in pmcids]
    if set(pmcids) != {expected["pmcid"]} or set(ids.get("pmid", [])) != {expected["pmid"]}:
        raise ValueError("xml_identity_mismatch")
    titles = ["".join(n.itertext()).strip() for n in meta.iter() if _tag(n) == "article-title"]
    if len(titles) != 1 or (expected["title"] and _normal(titles[0]) != _normal(expected["title"])):
        raise ValueError("xml_title_mismatch")
    bodies = _children(article, "body")
    if len(bodies) != 1:
        raise ValueError("missing_xml_body")
    # Reuse the repository's JATS extraction so table cells and captions remain
    # readable; only the verified article's body is included, never references.
    from scripts.monthly_evidence_update import jats_to_text
    body = jats_to_text(ET.tostring(bodies[0], encoding="utf-8")).strip()
    pdf_urls = []
    base_url = f"https://pmc.ncbi.nlm.nih.gov/articles/{expected['pmcid']}/"
    for node in meta.iter():
        if _tag(node) != "self-uri":
            continue
        href = node.get("{http://www.w3.org/1999/xlink}href") or node.get("href") or ""
        url = urllib.parse.urljoin(base_url, href)
        if _official_url(url, expected["pmcid"], pdf=True):
            pdf_urls.append(url)
    return titles[0] + "\n\n" + body, pdf_urls


class _PMCPage(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool, bool]] = []
        self.meta: dict[str, list[str]] = {}
        self.canonical: list[str] = []
        self.article_ids: list[str] = []
        self.parts: list[str] = []
        self.pdf_links: list[str] = []
        self.body_sections = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        head = any(t == "head" for t, _, _ in self.stack)
        if tag == "meta" and head:
            key = str(a.get("name") or "").casefold()
            self.meta.setdefault(key, []).append(str(a.get("content") or ""))
        if tag == "link" and head and "canonical" in str(a.get("rel") or "").split():
            self.canonical.append(str(a.get("href") or ""))
        classes = set(str(a.get("class") or "").split())
        starts_article = "pmc-article-section" in classes or tag == "article"
        active = starts_article or any(active for _, active, _ in self.stack)
        skip = (tag in {"script", "style", "nav", "footer", "aside"}
                or bool(classes & {"abstract", "ref-list", "references"})
                or str(a.get("id") or "").casefold().startswith(("abs", "ref-list"))
                or any(skip for _, _, skip in self.stack))
        if starts_article:
            self.article_ids.append(str(a.get("data-article-id") or a.get("id") or ""))
        if active and not skip:
            if tag in {"p", "h1", "h2", "h3", "h4", "td", "th", "br", "section"}:
                self.parts.append("\n")
            if tag == "section" or "sec" in classes:
                self.body_sections += 1
            if tag == "a" and a.get("href"):
                self.pdf_links.append(str(a["href"]))
        if tag not in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}:
            self.stack.append((tag, active, skip))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, value):
        if any(active for _, active, _ in self.stack) and not any(skip for _, _, skip in self.stack):
            self.parts.append(value)


def _html_source(raw: bytes, expected: dict, final_url: str) -> tuple[str, list[str]]:
    if not _official_url(final_url, expected["pmcid"]):
        raise ValueError("html_redirect_identity_mismatch")
    page = _PMCPage()
    page.feed(raw.decode("utf-8")); page.close()
    url = f"https://pmc.ncbi.nlm.nih.gov/articles/{expected['pmcid']}/"
    if (set(page.canonical) != {url}
            or set(page.meta.get("citation_pmid", [])) != {expected["pmid"]}
            or not page.article_ids
            or any(value not in {expected["pmcid"], "main-article"} for value in page.article_ids)):
        raise ValueError("html_identity_mismatch")
    titles = page.meta.get("citation_title", [])
    if len(set(titles)) != 1 or (expected["title"] and _normal(titles[0]) != _normal(expected["title"])):
        raise ValueError("html_title_mismatch")
    body = "\n".join(re.sub(r"\s+", " ", part).strip() for part in "".join(page.parts).splitlines())
    links = page.meta.get("citation_pdf_url", []) + page.pdf_links
    pdf_urls = [urllib.parse.urljoin(url, link) for link in links]
    pdf_urls = [link for link in pdf_urls if _official_url(link, expected["pmcid"], pdf=True)]
    # An exact-identity stub remains useful to locate a PDF, but is not returned
    # to Astra as though it contained the complete article.
    if not page.body_sections:
        body = ""
    return titles[0] + "\n\n" + body, list(dict.fromkeys(pdf_urls))


class _OfficialRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        original = urllib.parse.urlsplit(req.full_url)
        target = urllib.parse.urlsplit(newurl)
        if target.scheme != "https" or target.hostname != original.hostname:
            raise ValueError("nonofficial_redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch_url(url: str) -> tuple[bytes, str]:
    request = urllib.request.Request(url, headers={"User-Agent": "metaHeart screening source audit/1.0"})
    opener = urllib.request.build_opener(_OfficialRedirects())
    with opener.open(request, timeout=30) as response:
        raw = response.read(MAX_SOURCE_BYTES + 1)
        if len(raw) > MAX_SOURCE_BYTES:
            raise ValueError("source_too_large")
        return raw, response.geturl()


def _fetch_xml(pmcid: str) -> bytes:
    from scripts.monthly_evidence_update import configure_entrez, fetch_pmc_full_text
    configure_entrez(validate_api_key=False)
    return fetch_pmc_full_text(pmcid)


def _pdf_text(raw: bytes) -> str:
    if not raw.startswith(b"%PDF-"):
        raise ValueError("not_pdf")
    executable = shutil.which("pdftotext")
    if executable:
        result = subprocess.run([executable, "-layout", "-", "-"], input=raw,
                                capture_output=True, timeout=60, check=True)
        return result.stdout.decode("utf-8", errors="replace")
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ValueError("pdf_extractor_unavailable") from exc
    return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(raw)).pages)


def _substantive(text: str, title: str) -> bool:
    body = text.split("\n\n", 1)[-1] if text.startswith(title + "\n\n") else text
    return len(re.sub(r"\s+", " ", body).strip()) >= MIN_BODY_CHARACTERS


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        json.dump(value, handle, indent=2, ensure_ascii=False); handle.write("\n")
        temporary = Path(handle.name)
    temporary.replace(path)


def _valid_cached(source: dict, expected: dict) -> bool:
    receipt = source.get("receipt")
    if not isinstance(receipt, dict):
        return False
    signed = dict(receipt);seal = signed.pop("receipt_sha256", None)
    return (source.get("status") == "full_text" and source.get("identity_verified") is True
            and source.get("pmid") == expected["pmid"] and source.get("pmcid") == expected["pmcid"]
            and receipt.get("expected_identity") == expected
            and receipt.get("policy_version") == POLICY_VERSION and seal == _seal(signed)
            and FORMATS.get(source.get("source_route")) == source.get("source_format")
            and source.get("sha256") == _hash(str(source.get("text") or "").encode("utf-8"))
            and receipt.get("text_sha256") == source.get("sha256")
            and receipt.get("source_route") == source.get("source_route")
            and receipt.get("source_format") == source.get("source_format")
            and receipt.get("identity_verified") is True
            and bool(re.fullmatch(r"[a-f0-9]{64}", str(receipt.get("raw_sha256") or "")))
            and _substantive(str(source.get("text") or ""), expected["title"]))


def build_full_text_loader(output_dir: Path, *, fetch_xml: Callable | None = None,
                           fetch_url: Callable | None = None,
                           pdf_extractor: Callable | None = None) -> Callable[[dict], dict]:
    """Return a callable(article); no files or requests until its first call.

    Dependency injection is for offline tests. Default transport uses the existing
    PMC EFetch helper and official PMC URLs only. Successful text/receipts persist;
    unavailability is memoized for this invocation and retried by a future run.
    """
    directory = Path(output_dir) / "astra_full_text_sources"
    xml_fetch = fetch_xml or _fetch_xml
    url_fetch = fetch_url or _fetch_url
    pdf_extract = pdf_extractor or _pdf_text
    memo: dict[str, dict] = {}
    lock = threading.RLock()

    def load(article: dict) -> dict:
        expected = _identity(article)
        key = _seal(expected)
        with lock:
            if key in memo:
                return json.loads(json.dumps(memo[key]))
            safe_pmid = expected["pmid"] if re.fullmatch(r"[0-9]+", expected["pmid"]) else "unknown"
            path = directory / f"{safe_pmid}_{key[:16]}.json"
            if path.exists():
                try:
                    saved = json.loads(path.read_text(encoding="utf-8"))
                    if _valid_cached(saved, expected):
                        memo[key] = saved
                        return json.loads(json.dumps(saved))
                except (OSError, ValueError, TypeError):
                    pass
            attempts: list[dict] = []
            pdf_urls: list[str] = []

            def available(text: str, raw: bytes, route: str, url: str) -> dict:
                text = text.strip()
                receipt = {"schema_version": 1, "policy_version": POLICY_VERSION,
                           "fetched_at": datetime.now(timezone.utc).isoformat(),
                           "expected_identity": expected, "source_url": url,
                           "source_route": route, "source_format": FORMATS[route],
                           "identity_verified": True, "raw_sha256": _hash(raw),
                           "text_sha256": _hash(text.encode("utf-8")), "characters": len(text),
                           "attempts": attempts}
                receipt["receipt_sha256"] = _seal(receipt)
                source = {"status": "full_text", "text": text, "source_format": FORMATS[route],
                          "source_route": route, "pmid": expected["pmid"], "pmcid": expected["pmcid"],
                          "sha256": receipt["text_sha256"], "identity_verified": True, "receipt": receipt}
                _write_json(path, source);memo[key] = source
                return json.loads(json.dumps(source))

            def fail(route: str, exc: Exception) -> None:
                # Exception messages can include credential-bearing transport
                # URLs. Receipts deliberately record only bounded error types.
                safe_reasons = {"unsupported_xml_entities", "ambiguous_xml_article", "missing_xml_identity",
                                "xml_identity_mismatch", "xml_title_mismatch", "missing_xml_body",
                                "html_redirect_identity_mismatch", "html_identity_mismatch", "html_title_mismatch",
                                "nonofficial_redirect", "source_too_large", "not_pdf", "pdf_extractor_unavailable",
                                "invalid_xml_payload", "invalid_html_payload", "invalid_pdf_source",
                                "pdf_identity_unconfirmed", "pdf_text_unavailable"}
                reason = str(exc) if isinstance(exc, ValueError) and str(exc) in safe_reasons else type(exc).__name__
                attempts.append({"route": route, "reason": reason})

            valid_identity = bool(re.fullmatch(r"[0-9]+", expected["pmid"]) and
                                  re.fullmatch(r"PMC[0-9]+", expected["pmcid"]))
            if valid_identity:
                try:
                    raw = xml_fetch(expected["pmcid"])
                    if not isinstance(raw, bytes) or len(raw) > MAX_SOURCE_BYTES:
                        raise ValueError("invalid_xml_payload")
                    text, links = _xml_source(raw, expected); pdf_urls.extend(links)
                    if _substantive(text, expected["title"]):
                        return available(text, raw, "efetch", f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id={expected['pmcid'][3:]}&retmode=xml")
                    attempts.append({"route": "efetch", "reason": "partial_record", "raw_sha256": _hash(raw)})
                except Exception as exc:
                    fail("efetch", exc)
                html_url = f"https://pmc.ncbi.nlm.nih.gov/articles/{expected['pmcid']}/"
                try:
                    raw, final_url = url_fetch(html_url)
                    if not isinstance(raw, bytes) or len(raw) > MAX_SOURCE_BYTES:
                        raise ValueError("invalid_html_payload")
                    text, links = _html_source(raw, expected, final_url);pdf_urls.extend(links)
                    if _substantive(text, expected["title"]):
                        return available(text, raw, "html", final_url)
                    attempts.append({"route": "html", "reason": "partial_record", "raw_sha256": _hash(raw)})
                except Exception as exc:
                    fail("html", exc)
                for pdf_url in dict.fromkeys(pdf_urls):
                    try:
                        raw, final_url = url_fetch(pdf_url)
                        if (not _official_url(final_url, expected["pmcid"], pdf=True)
                                or not isinstance(raw, bytes) or not raw.startswith(b"%PDF-")
                                or len(raw) > MAX_SOURCE_BYTES):
                            raise ValueError("invalid_pdf_source")
                        text = str(pdf_extract(raw) or "").strip()
                        normalized = _normal(text)
                        title = _normal(expected["title"])
                        title_matches = bool(title and title in normalized)
                        id_matches = bool(re.search(r"\b" + re.escape(expected["pmcid"]) + r"\b", text, re.I)
                                          or re.search(r"\bPMID\s*:?\s*" + re.escape(expected["pmid"]) + r"\b", text, re.I))
                        if not (title_matches or id_matches):
                            raise ValueError("pdf_identity_unconfirmed")
                        if not _substantive(text, expected["title"]):
                            raise ValueError("pdf_text_unavailable")
                        return available(text, raw, "pdf", final_url)
                    except Exception as exc:
                        fail("pdf", exc)
            reason = "invalid_or_missing_pmid_pmcid" if not valid_identity else "no_verified_substantive_full_text"
            if attempts and attempts[-1].get("route") == "pdf":
                reason = "pdf_full_text_unavailable:" + attempts[-1]["reason"]
            receipt = {"schema_version": 1, "policy_version": POLICY_VERSION,
                       "checked_at": datetime.now(timezone.utc).isoformat(),
                       "expected_identity": expected, "attempts": attempts}
            receipt["receipt_sha256"] = _seal(receipt)
            source = {"status": "unavailable", "text": "", "source_format": None,
                      "source_route": None, "pmid": expected["pmid"], "pmcid": expected["pmcid"],
                      "sha256": _hash(b""), "identity_verified": False, "reason": reason, "receipt": receipt}
            # Validate identifiers before deriving a filename; arbitrary input
            # cannot escape the caller's receipt directory.
            if re.fullmatch(r"[0-9]+", expected["pmid"]):
                _write_json(path, source)
            memo[key] = source
            return json.loads(json.dumps(source))

    return load
