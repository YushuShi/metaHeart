"""Offline positive proof of an exact official article's PDF-only availability.

A PDF link, a short body, or an XML/HTML validation failure is insufficient.
The small official availability stub is retained inside the proof so every
consumer can repeat identity and statement checks without network access.
"""
from __future__ import annotations

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

VERSION = "heart-explicit-pdf-only-v1"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")).encode()).hexdigest()


def normalize(value):
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def marker(text):
    # Match an affirmative availability sentence, not a discussion of PDFs.
    sentences = re.split(r"(?<=[.!?])\s+|[\r\n]+", re.sub(r"[ \t]+", " ", text).strip())
    patterns = (
        r"(?:this article|the article|(?:the )?full[- ]?text) (?:is )?(?:available|provided|accessible) only (?:as|in) (?:a )?PDF(?: format)?[.!]?",
        r"(?:this article|the article|(?:the )?full[- ]?text) (?:is )?(?:available|provided|accessible) (?:as|in) (?:a )?PDF(?: format)? only[.!]?",
        r"(?:this article|the article|(?:the )?full[- ]?text) (?:is )?(?:available |provided )?(?:in )?PDF[- ]only(?: format)?[.!]?",
        r"full text is available as a scanned copy of the original print version[.!]?",
    )
    return next((sentence.strip() for sentence in sentences for pattern in patterns
                 if re.fullmatch(pattern, sentence.strip(), re.I)), None)


def _tag(node):
    return node.tag.rsplit("}", 1)[-1]


class _HtmlStub(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.head = self.htmls = self.heads = self.article_depth = 0
        self.bad = False
        self.values = {key: [] for key in ("canonical", "citation_pmid", "citation_title", "citation_pdf_url", "citation_fulltext_html_url")}
        self.article_ids, self.parts = [], []
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "html": self.htmls += 1
        if tag == "head": self.head += 1; self.heads += 1
        key = attrs.get("name", "").lower() if tag == "meta" else "canonical" if tag == "link" and attrs.get("rel", "").lower() == "canonical" else ""
        if key in self.values:
            if not self.head: self.bad = True
            self.values[key].append(attrs.get("href" if key == "canonical" else "content", ""))
        if tag == "div":
            if self.article_depth: self.article_depth += 1
            if "pmc-article-section" in attrs.get("class", "").split():
                self.article_ids.append(attrs.get("data-article-id", ""))
                if self.article_depth: self.bad = True
                self.article_depth = 1
        if self.article_depth and tag in {"script", "style", "iframe", "blockquote", "q", "cite"}: self.bad = True
        if self.article_depth and (tag in {"section", "table", "figure"}
                                   or "sec" in attrs.get("class", "").split()): self.bad = True
    def handle_endtag(self, tag):
        if tag == "head": self.head -= 1
        if tag == "div" and self.article_depth: self.article_depth -= 1
    def handle_data(self, value):
        if self.article_depth: self.parts.append(value)


def prove(raw, source_format, *, pmcid, pmid, title=""):
    if not re.fullmatch(r"PMC[0-9]+", str(pmcid)) or not re.fullmatch(r"[0-9]+", str(pmid)):
        return None
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        if source_format == "xml":
            root = ET.fromstring(text)
            articles = [root] if _tag(root) == "article" else [node for node in root if _tag(node) == "article"]
            if len(articles) != 1: return None
            article = articles[0]
            if any(_tag(node) in {"article", "sub-article", "response", "disp-quote", "element-citation", "mixed-citation"}
                   for node in list(article.iter())[1:]): return None
            front = [node for node in article if _tag(node) == "front"]
            meta = [node for node in front[0] if _tag(node) == "article-meta"] if len(front) == 1 else []
            if len(meta) != 1: return None
            def ids(kind):
                return ["".join(node.itertext()).strip() for node in meta[0]
                        if _tag(node) == "article-id" and (node.get("pub-id-type") == kind
                            or (kind == "pmcid" and node.get("pub-id-type") == "pmc"))]
            pmcids = [item if item.upper().startswith("PMC") else "PMC" + item for item in ids("pmcid")]
            if pmcids != [pmcid] or ids("pmid") != [str(pmid)]: return None
            bodies = [node for node in article if _tag(node) == "body"]
            if len(bodies) != 1: return None
            if any(_tag(node) in {"sec", "table-wrap", "fig"} for node in bodies[0].iter()): return None
            titles = ["".join(node.itertext()) for node in meta[0].iter() if _tag(node) == "article-title"]
            if title and (len(titles) != 1 or normalize(titles[0]) != normalize(title)): return None
            body = "\n".join("".join(node.itertext()).strip() for node in bodies[0])
            if not body: body = "".join(bodies[0].itertext()).strip()
            source_url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id={pmcid[3:]}"
        elif source_format == "html":
            parser = _HtmlStub(); parser.feed(text); parser.close()
            url = f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/"
            values = parser.values
            if (parser.bad or parser.htmls != 1 or parser.heads != 1 or parser.head or parser.article_depth
                or parser.article_ids != [pmcid] or values["canonical"] != [url]
                or values["citation_fulltext_html_url"] != [url] or values["citation_pmid"] != [str(pmid)]
                or not title or len(values["citation_title"]) != 1 or normalize(values["citation_title"][0]) != normalize(title)
                or len(values["citation_pdf_url"]) != 1
                or not re.fullmatch(rf"https://pmc\.ncbi\.nlm\.nih\.gov/articles/{pmcid}/pdf/[^/?#]+\.pdf", values["citation_pdf_url"][0])):
                return None
            body = " ".join(parser.parts); source_url = url
        else: return None
        # Long readable article text takes precedence even if it discusses PDFs.
        statement = marker(body)
        if not statement or len(body) >= 2000: return None
        proof = {"schema_version": 1, "policy_version": VERSION, "pmcid": pmcid, "pmid": str(pmid),
                 "expected_title": title, "source_format": source_format, "source_url": source_url,
                 "explicit_pdf_only_statement": statement, "raw_source_utf8": text,
                 "raw_source_sha256": hashlib.sha256(text.encode()).hexdigest()}
        proof["proof_sha256"] = digest(proof)
        return proof
    except (ValueError, ET.ParseError, UnicodeError):
        return None


def validate(proof, *, pmcid=None, pmid=None, title=None):
    if not isinstance(proof, dict): raise ValueError("An explicit official PDF-only proof is required")
    expected = prove(proof.get("raw_source_utf8", ""), proof.get("source_format"),
                     pmcid=pmcid if pmcid is not None else proof.get("pmcid"),
                     pmid=pmid if pmid is not None else proof.get("pmid"),
                     title=title if title is not None else proof.get("expected_title", ""))
    if expected is None or expected != proof:
        raise ValueError("PDF-only proof is invalid or mismatches the expected article identity")
    return expected
