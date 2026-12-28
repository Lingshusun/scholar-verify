#!/usr/bin/env python3
"""scholar-verify: direct academic API toolkit. No third-party aggregator, no API key needed.

Every request goes straight to the official source host:
  PubMed E-utilities   eutils.ncbi.nlm.nih.gov
  Europe PMC           www.ebi.ac.uk
  OpenAlex             api.openalex.org
  Crossref             api.crossref.org
  Semantic Scholar     api.semanticscholar.org
  ClinicalTrials.gov   clinicaltrials.gov
  ORCID public API     pub.orcid.org

Optional environment keys raise rate limits only and are never written to
disk: NCBI_API_KEY, OPENALEX_API_KEY, SEMANTIC_SCHOLAR_API_KEY.
Queries carry public search terms only. Never send unpublished manuscript
text or identifiable participant data through this tool.

Commands: search, verify, citations, references, author, trial, sources.
Records are discovery metadata. Verify every claim against the full text.
"""

import argparse
import datetime
import difflib
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

UA = {"User-Agent": "scholar-verify/0.1 (stdlib client; +https://github.com/Lingshusun/scholar-verify)"}
CACHE_DIR = Path(os.environ.get("SCHOLAR_VERIFY_CACHE",
                                Path.home() / ".cache" / "scholar-verify"))
CACHE_TTL = 7 * 24 * 3600
_last_call = {}


class SourceError(RuntimeError):
    pass


def _throttle(host, min_gap=0.34):
    now = time.monotonic()
    wait = _last_call.get(host, 0) + min_gap - now
    if wait > 0:
        time.sleep(wait)
    _last_call[host] = time.monotonic()


def fetch(url, *, headers=None, cache=False, timeout=30):
    """GET a URL, return raw bytes. One retry on 429/5xx, then give up."""
    cache_file = None
    if cache:
        key = hashlib.sha256(url.encode()).hexdigest()
        cache_file = CACHE_DIR / f"{key}.bin"
        if cache_file.exists() and time.time() - cache_file.stat().st_mtime < CACHE_TTL:
            return cache_file.read_bytes()
    host = urllib.parse.urlsplit(url).hostname or ""
    last_error = None
    for attempt in range(2):
        _throttle(host)
        req = urllib.request.Request(url, headers={**UA, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
            if cache_file is not None:
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                cache_file.write_bytes(data)
            return data
        except urllib.error.HTTPError as exc:
            last_error = SourceError(f"HTTP {exc.code} from {host}")
            if exc.code not in (429, 500, 502, 503) or attempt == 1:
                raise last_error from None
            time.sleep(2.0)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SourceError(f"{host} unreachable: {exc}") from None
    raise last_error


def get_json(url, **kwargs):
    return json.loads(fetch(url, **kwargs).decode("utf-8"))


def clean_doi(doi):
    if not doi:
        return None
    doi = doi.strip().lower()
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi)
    return doi or None


def norm_title(t):
    return re.sub(r"[^a-z0-9]+", "", (t or "").lower())


def strip_jats(text):
    if not text:
        return None
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip() or None


def record(source, title, *, authors=None, year=None, venue=None, doi=None,
           pmid=None, pmcid=None, abstract=None, url=None, cited_by=None,
           is_oa=None, oa_url=None, pub_type=None, extra=None):
    return {
        "source": source,
        "title": (title or "").strip(),
        "authors": authors or [],
        "year": year,
        "venue": venue,
        "doi": clean_doi(doi),
        "pmid": str(pmid) if pmid else None,
        "pmcid": pmcid,
        "abstract": abstract,
        "url": url,
        "cited_by_count": cited_by,
        "is_open_access": is_oa,
        "oa_url": oa_url,
        "type": pub_type,
        "extra": extra or {},
    }


def year_of(text):
    m = re.search(r"(19|20)\d{2}", str(text or ""))
    return int(m.group(0)) if m else None


# ---------------------------------------------------------------- PubMed

def pubmed_search(query, n, from_year=None, to_year=None, cache=True):
    params = {"db": "pubmed", "term": query, "retmax": n, "retmode": "json",
              "sort": "date", "tool": "scholar-verify"}
    if from_year or to_year:
        params.update({"datetype": "pdat",
                       "mindate": f"{from_year or 1900}/01/01",
                       "maxdate": f"{to_year or 2100}/12/31"})
    if os.environ.get("NCBI_API_KEY"):
        params["api_key"] = os.environ["NCBI_API_KEY"]
    base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
    ids = get_json(base + "esearch.fcgi?" + urllib.parse.urlencode(params),
                   cache=cache)["esearchresult"]["idlist"]
    if not ids:
        return []
    return pubmed_fetch(ids, cache=cache)


def pubmed_fetch(pmids, cache=False):
    params = {"db": "pubmed", "id": ",".join(pmids), "retmode": "xml",
              "tool": "scholar-verify"}
    if os.environ.get("NCBI_API_KEY"):
        params["api_key"] = os.environ["NCBI_API_KEY"]
    url = ("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?"
           + urllib.parse.urlencode(params))
    root = ET.fromstring(fetch(url, cache=cache))
    out = []
    for article in root.iter("PubmedArticle"):
        def text(path):
            el = article.find(path)
            return "".join(el.itertext()).strip() if el is not None else None
        pmid = text("./MedlineCitation/PMID")
        doi = pmcid = None
        # scope to the article's own id list, reference ids also use ArticleId
        for aid in article.findall("./PubmedData/ArticleIdList/ArticleId"):
            if aid.get("IdType") == "doi":
                doi = aid.text
            elif aid.get("IdType") == "pmc":
                pmcid = aid.text
        authors = []
        for author in article.iter("Author"):
            last = author.findtext("LastName")
            initials = author.findtext("Initials")
            collective = author.findtext("CollectiveName")
            if collective:
                authors.append(collective)
            elif last:
                authors.append(f"{last} {initials or ''}".strip())
        abstract_parts = ["".join(el.itertext()).strip()
                          for el in article.iter("AbstractText")]
        pub_types = [el.text for el in article.iter("PublicationType") if el.text]
        out.append(record(
            "pubmed", text(".//ArticleTitle"), authors=authors,
            year=year_of(text(".//PubDate/Year") or text(".//PubDate/MedlineDate")),
            venue=text(".//Journal/Title"), doi=doi, pmid=pmid, pmcid=pmcid,
            abstract=" ".join(p for p in abstract_parts if p) or None,
            url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else None,
            is_oa=bool(pmcid),
            oa_url=f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/" if pmcid else None,
            pub_type="; ".join(pub_types) or None,
            extra={"retracted": any("retract" in (t or "").lower() for t in pub_types)},
        ))
    return out


# ---------------------------------------------------------------- Europe PMC

def europepmc_search(query, n, from_year=None, to_year=None, cache=True):
    q = query
    if from_year or to_year:
        q += (f" AND FIRST_PDATE:[{from_year or 1900}-01-01 TO "
              f"{to_year or 2100}-12-31]")
    # relevance sort: date sort surfaces newest tangential records
    params = {"query": q, "format": "json", "pageSize": n,
              "resultType": "core"}
    url = ("https://www.ebi.ac.uk/europepmc/webservices/rest/search?"
           + urllib.parse.urlencode(params))
    results = get_json(url, cache=cache).get("resultList", {}).get("result", [])
    out = []
    for r in results:
        oa_url = None
        for ft in (r.get("fullTextUrlList") or {}).get("fullTextUrl", []):
            if ft.get("availabilityCode") == "OA":
                oa_url = ft.get("url")
                break
        pub_types = (r.get("pubTypeList") or {}).get("pubType", [])
        out.append(record(
            "europepmc", r.get("title"),
            authors=[a.strip() for a in (r.get("authorString") or "").split(",") if a.strip()],
            year=year_of(r.get("pubYear")), venue=((r.get("journalInfo") or {})
                                                  .get("journal", {}).get("title")),
            doi=r.get("doi"), pmid=r.get("pmid"), pmcid=r.get("pmcid"),
            abstract=r.get("abstractText"),
            url=f"https://europepmc.org/article/{r.get('source')}/{r.get('id')}",
            cited_by=r.get("citedByCount"),
            is_oa=r.get("isOpenAccess") == "Y", oa_url=oa_url,
            pub_type="; ".join(pub_types) or None,
            extra={"is_preprint": r.get("source") == "PPR",
                   "retracted": any("retract" in (t or "").lower() for t in pub_types)},
        ))
    return out


# ---------------------------------------------------------------- OpenAlex

def _openalex_abstract(inv):
    if not inv:
        return None
    words = sorted(((pos, w) for w, positions in inv.items() for pos in positions))
    return " ".join(w for _, w in words) or None


def _openalex_record(w):
    ids = w.get("ids") or {}
    pmid = None
    if ids.get("pmid"):
        pmid = ids["pmid"].rstrip("/").split("/")[-1]
    oa = w.get("open_access") or {}
    authors = [((a.get("author") or {}).get("display_name"))
               for a in w.get("authorships", [])]
    return record(
        "openalex", w.get("display_name"),
        authors=[a for a in authors if a],
        year=w.get("publication_year"),
        venue=(((w.get("primary_location") or {}).get("source") or {})
               .get("display_name")),
        doi=w.get("doi"), pmid=pmid,
        abstract=_openalex_abstract(w.get("abstract_inverted_index")),
        url=w.get("id"), cited_by=w.get("cited_by_count"),
        is_oa=oa.get("is_oa"), oa_url=oa.get("oa_url"),
        pub_type=w.get("type"),
        extra={"openalex_id": (w.get("id") or "").rstrip("/").split("/")[-1],
               "retracted": bool(w.get("is_retracted"))},
    )


def openalex_search(query, n, from_year=None, to_year=None, cache=True):
    filters = []
    if from_year:
        filters.append(f"from_publication_date:{from_year}-01-01")
    if to_year:
        filters.append(f"to_publication_date:{to_year}-12-31")
    params = {"search": query, "per-page": n, "sort": "publication_date:desc"}
    if filters:
        params["filter"] = ",".join(filters)
    if os.environ.get("OPENALEX_API_KEY"):
        params["api_key"] = os.environ["OPENALEX_API_KEY"]
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode(params)
    return [_openalex_record(w)
            for w in get_json(url, cache=cache).get("results", [])]


def openalex_work(doi):
    params = {}
    if os.environ.get("OPENALEX_API_KEY"):
        params["api_key"] = os.environ["OPENALEX_API_KEY"]
    url = ("https://api.openalex.org/works/https://doi.org/"
           + urllib.parse.quote(doi, safe="/"))
    if params:
        url += "?" + urllib.parse.urlencode(params)
    return get_json(url)


# ---------------------------------------------------------------- Crossref

def _crossref_record(w):
    authors = []
    for a in w.get("author", []):
        name = " ".join(x for x in [a.get("family"), a.get("given")] if x)
        authors.append(name or a.get("name") or "")
    year = None
    for key in ("published", "published-print", "published-online", "issued"):
        parts = ((w.get(key) or {}).get("date-parts") or [[None]])[0]
        if parts and parts[0] and 1900 <= parts[0] <= datetime.date.today().year + 1:
            year = parts[0]
            break
    updates = w.get("update-to") or []
    retracted = any("retract" in (u.get("type") or "").lower() for u in updates)
    return record(
        "crossref", (w.get("title") or [""])[0],
        authors=[a for a in authors if a], year=year,
        venue=(w.get("container-title") or [None])[0],
        doi=w.get("DOI"), abstract=strip_jats(w.get("abstract")),
        url=w.get("URL"), cited_by=w.get("is-referenced-by-count"),
        pub_type=w.get("type"),
        extra={"retracted": retracted,
               "publisher": w.get("publisher"),
               "reference_count": w.get("reference-count")},
    )


def crossref_search(query, n, from_year=None, to_year=None, cache=True):
    # relevance sort on purpose: date sort surfaces irrelevant odd metadata
    params = {"query.bibliographic": query, "rows": n}
    filters = []
    if from_year:
        filters.append(f"from-pub-date:{from_year}-01-01")
    if to_year:
        filters.append(f"until-pub-date:{to_year}-12-31")
    if filters:
        params["filter"] = ",".join(filters)
    url = "https://api.crossref.org/works?" + urllib.parse.urlencode(params)
    items = get_json(url, cache=cache).get("message", {}).get("items", [])
    return [_crossref_record(w) for w in items]


def crossref_work(doi):
    url = "https://api.crossref.org/works/" + urllib.parse.quote(doi, safe="")
    return get_json(url).get("message", {})


# ---------------------------------------------------------------- Semantic Scholar

S2_FIELDS = ("title,authors,year,venue,externalIds,abstract,citationCount,"
             "openAccessPdf,publicationTypes,isOpenAccess")


def _s2_headers():
    if os.environ.get("SEMANTIC_SCHOLAR_API_KEY"):
        return {"x-api-key": os.environ["SEMANTIC_SCHOLAR_API_KEY"]}
    return {}


def _s2_record(p):
    ext = p.get("externalIds") or {}
    pdf = (p.get("openAccessPdf") or {}).get("url")
    return record(
        "semanticscholar", p.get("title"),
        authors=[a.get("name") for a in p.get("authors", []) if a.get("name")],
        year=p.get("year"), venue=p.get("venue") or None,
        doi=ext.get("DOI"), pmid=ext.get("PubMed"), pmcid=ext.get("PubMedCentral"),
        abstract=p.get("abstract"),
        url=f"https://www.semanticscholar.org/paper/{p.get('paperId')}",
        cited_by=p.get("citationCount"), is_oa=p.get("isOpenAccess"),
        oa_url=pdf, pub_type="; ".join(p.get("publicationTypes") or []) or None,
        extra={"s2_id": p.get("paperId")},
    )


def semanticscholar_search(query, n, from_year=None, to_year=None, cache=True):
    params = {"query": query, "limit": n, "fields": S2_FIELDS}
    if from_year or to_year:
        params["year"] = f"{from_year or ''}-{to_year or ''}"
    url = ("https://api.semanticscholar.org/graph/v1/paper/search?"
           + urllib.parse.urlencode(params))
    data = get_json(url, headers=_s2_headers(), cache=cache).get("data", [])
    return [_s2_record(p) for p in data]


# ---------------------------------------------------------------- ClinicalTrials.gov

def _trial_record(study):
    proto = study.get("protocolSection", {})
    ident = proto.get("identificationModule", {})
    status = proto.get("statusModule", {})
    design = proto.get("designModule", {})
    nct = ident.get("nctId")
    return record(
        "clinicaltrials", ident.get("officialTitle") or ident.get("briefTitle"),
        year=year_of((status.get("startDateStruct") or {}).get("date")),
        venue="ClinicalTrials.gov",
        url=f"https://clinicaltrials.gov/study/{nct}" if nct else None,
        pub_type=design.get("studyType"),
        extra={"nct_id": nct, "status": status.get("overallStatus"),
               "phase": design.get("phases"),
               "enrollment": (design.get("enrollmentInfo") or {}).get("count")},
    )


def clinicaltrials_search(query, n, from_year=None, to_year=None, cache=True):
    params = {"query.term": query, "pageSize": n, "format": "json",
              "sort": "LastUpdatePostDate:desc"}
    url = "https://clinicaltrials.gov/api/v2/studies?" + urllib.parse.urlencode(params)
    return [_trial_record(s)
            for s in get_json(url, cache=cache).get("studies", [])]


def clinicaltrials_get(nct_id):
    url = ("https://clinicaltrials.gov/api/v2/studies/"
           + urllib.parse.quote(nct_id, safe=""))
    return get_json(url)


SEARCH_SOURCES = {
    "pubmed": pubmed_search,
    "europepmc": europepmc_search,
    "openalex": openalex_search,
    "crossref": crossref_search,
    "semanticscholar": semanticscholar_search,
    "clinicaltrials": clinicaltrials_search,
}
DEFAULT_SOURCES = "pubmed,europepmc,openalex,semanticscholar,crossref,clinicaltrials"



# ---------------------------------------------------------------- merge

def dedupe(records):
    seen, out = {}, []
    for r in records:
        keys = [k for k in (r["doi"], r["pmid"], norm_title(r["title"])) if k]
        hit = next((seen[k] for k in keys if k in seen), None)
        if hit is not None:
            if r["source"] not in hit["also_in"]:
                hit["also_in"].append(r["source"])
            for field in ("doi", "pmid", "pmcid", "venue", "year", "url",
                          "abstract", "cited_by_count", "oa_url", "type"):
                if not hit.get(field) and r.get(field):
                    hit[field] = r[field]
            if len(r["authors"]) > len(hit["authors"]):
                hit["authors"] = r["authors"]
            if hit.get("is_open_access") is None:
                hit["is_open_access"] = r.get("is_open_access")
            for k, v in r["extra"].items():
                hit["extra"].setdefault(k, v)
            continue
        r = dict(r, also_in=[])
        out.append(r)
        for k in keys:
            seen[k] = r
    return out


def md_lines(records):
    lines = []
    for i, r in enumerate(records, 1):
        ids = " · ".join(x for x in [
            f"DOI {r['doi']}" if r["doi"] else None,
            f"PMID {r['pmid']}" if r["pmid"] else None,
            r["extra"].get("nct_id")] if x)
        also = f" (also in {', '.join(r['also_in'])})" if r["also_in"] else ""
        cited = (f" · cited {r['cited_by_count']}"
                 if r["cited_by_count"] is not None else "")
        authors = ", ".join(r["authors"][:3])
        if len(r["authors"]) > 3:
            authors += " et al."
        lines.append(f"{i}. [{r['title']}]({r['url']}) — {authors or '?'}; "
                     f"{r['venue'] or '?'}, {r['year'] or '?'} · "
                     f"{ids or 'no id'}{cited} · via {r['source']}{also}")
    return lines


def cmd_search(args):
    names = [s.strip() for s in args.sources.split(",") if s.strip()]
    records, errors, counts = [], {}, {}
    for name in names:
        if name not in SEARCH_SOURCES:
            errors[name] = "unknown source"
            continue
        try:
            found = SEARCH_SOURCES[name](args.query, args.max, args.from_year,
                                         args.to_year, cache=not args.no_cache)
            counts[name] = len(found)
            records.extend(found)
        except Exception as exc:
            errors[name] = f"{type(exc).__name__}: {exc}"
    merged = dedupe(records)
    today = datetime.date.today().isoformat()
    header = (f"# Literature search\n\n- Query: `{args.query}`\n- Date: {today}\n"
              f"- Sources attempted: {len(names)}, succeeded: "
              f"{len(names) - len(errors)} "
              f"({', '.join(f'{k} {v}' for k, v in counts.items())})\n"
              f"- Records after dedupe: {len(merged)}\n")
    if errors:
        header += ("- Source failures (results are incomplete): "
                   + "; ".join(f"{k} ({v})" for k, v in errors.items()) + "\n")
    header += "\nMetadata only. Verify every claim against the full text.\n\n"
    md = header + "\n".join(md_lines(merged)) + "\n"
    if args.out_prefix:
        Path(args.out_prefix + ".jsonl").write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in merged),
            encoding="utf-8")
        Path(args.out_prefix + ".md").write_text(md, encoding="utf-8")
        print(f"wrote {args.out_prefix}.jsonl and {args.out_prefix}.md",
              file=sys.stderr)
    if args.json:
        print(json.dumps({"query": args.query, "date": today, "counts": counts,
                          "errors": errors, "records": merged},
                         ensure_ascii=False, indent=1))
    else:
        print(md)
    return 0 if merged else 1


# ---------------------------------------------------------------- verify

def _title_similarity(a, b):
    return difflib.SequenceMatcher(None, norm_title(a), norm_title(b)).ratio()


def verify_doi(doi):
    doi = clean_doi(doi)
    report = {"doi": doi, "sources": {}, "retracted": False}
    titles = {}

    try:
        rec = _crossref_record(crossref_work(doi))
        titles["crossref"] = rec["title"]
        report["sources"]["crossref"] = {
            "found": True, "title": rec["title"], "year": rec["year"],
            "venue": rec["venue"], "authors": rec["authors"][:5],
            "cited_by_count": rec["cited_by_count"],
            "retracted": rec["extra"]["retracted"]}
        report["retracted"] |= rec["extra"]["retracted"]
    except Exception as exc:
        report["sources"]["crossref"] = {"found": False, "error": str(exc)}

    try:
        rec = _openalex_record(openalex_work(doi))
        titles["openalex"] = rec["title"]
        report["sources"]["openalex"] = {
            "found": True, "title": rec["title"], "year": rec["year"],
            "venue": rec["venue"], "authors": rec["authors"][:5],
            "cited_by_count": rec["cited_by_count"],
            "is_open_access": rec["is_open_access"], "oa_url": rec["oa_url"],
            "retracted": rec["extra"]["retracted"]}
        report["retracted"] |= rec["extra"]["retracted"]
    except Exception as exc:
        report["sources"]["openalex"] = {"found": False, "error": str(exc)}

    try:
        found = europepmc_search(f'DOI:"{doi}"', 3, cache=False)
        match = next((r for r in found if r["doi"] == doi), None)
        if match:
            titles["europepmc"] = match["title"]
            report["sources"]["europepmc"] = {
                "found": True, "title": match["title"], "year": match["year"],
                "venue": match["venue"], "pmid": match["pmid"],
                "pmcid": match["pmcid"], "cited_by_count": match["cited_by_count"],
                "retracted": match["extra"]["retracted"]}
            report["retracted"] |= match["extra"]["retracted"]
        else:
            report["sources"]["europepmc"] = {"found": False}
    except Exception as exc:
        report["sources"]["europepmc"] = {"found": False, "error": str(exc)}

    try:
        found = pubmed_search(f"{doi}[doi]", 3, cache=False)
        match = next((r for r in found if r["doi"] == doi), None)
        if match:
            titles["pubmed"] = match["title"]
            report["sources"]["pubmed"] = {
                "found": True, "title": match["title"], "year": match["year"],
                "venue": match["venue"], "pmid": match["pmid"],
                "retracted": match["extra"]["retracted"]}
            report["retracted"] |= match["extra"]["retracted"]
        else:
            report["sources"]["pubmed"] = {"found": False}
    except Exception as exc:
        report["sources"]["pubmed"] = {"found": False, "error": str(exc)}

    names = list(titles)
    sims = [_title_similarity(titles[a], titles[b])
            for i, a in enumerate(names) for b in names[i + 1:]]
    report["title_agreement"] = round(min(sims), 3) if sims else None
    found_count = sum(1 for s in report["sources"].values() if s.get("found"))
    if report["retracted"]:
        verdict = "RETRACTED signal present, do not cite without checking"
    elif found_count >= 2 and (report["title_agreement"] or 0) >= 0.85:
        verdict = "verified across sources"
    elif found_count == 1:
        verdict = "found in one source only, check manually"
    elif found_count >= 2:
        verdict = "sources disagree on title, check manually"
    else:
        verdict = "not found in any source, likely fabricated or mistyped DOI"
    report["verdict"] = verdict
    return report


def cmd_verify(args):
    reports = [verify_doi(d) for d in args.dois]
    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=1))
    else:
        for r in reports:
            print(f"DOI {r['doi']}: {r['verdict']}")
            for name, s in r["sources"].items():
                if s.get("found"):
                    print(f"  {name}: {s['title']} ({s.get('year')}, "
                          f"{s.get('venue')}) cited={s.get('cited_by_count')}")
                else:
                    print(f"  {name}: not found"
                          + (f" ({s['error']})" if s.get("error") else ""))
            print(f"  title agreement: {r['title_agreement']}, "
                  f"retracted: {r['retracted']}")
    return 0


# ---------------------------------------------------------------- citations / references

def cmd_citations(args):
    doi = clean_doi(args.doi)
    records, errors = [], {}
    try:
        work = openalex_work(doi)
        work_id = (work.get("id") or "").rstrip("/").split("/")[-1]
        params = {"filter": f"cites:{work_id}", "per-page": args.max,
                  "sort": "publication_date:desc"}
        if os.environ.get("OPENALEX_API_KEY"):
            params["api_key"] = os.environ["OPENALEX_API_KEY"]
        url = "https://api.openalex.org/works?" + urllib.parse.urlencode(params)
        records += [_openalex_record(w)
                    for w in get_json(url).get("results", [])]
    except Exception as exc:
        errors["openalex"] = str(exc)
    try:
        params = {"fields": S2_FIELDS, "limit": args.max}
        url = (f"https://api.semanticscholar.org/graph/v1/paper/DOI:{doi}"
               f"/citations?" + urllib.parse.urlencode(params))
        data = get_json(url, headers=_s2_headers()).get("data", [])
        records += [_s2_record(d["citingPaper"]) for d in data
                    if d.get("citingPaper")]
    except Exception as exc:
        errors["semanticscholar"] = str(exc)
    merged = dedupe(records)
    print(f"# Citing papers for DOI {doi}\n\n"
          f"Sources attempted: 2, failed: {len(errors)}"
          + (f" ({errors})" if errors else "")
          + f"\nRecords after dedupe: {len(merged)}\n")
    print("\n".join(md_lines(merged)))
    return 0 if merged else 1


def cmd_references(args):
    doi = clean_doi(args.doi)
    records, errors = [], {}
    try:
        work = crossref_work(doi)
        bare_dois = []
        for ref in (work.get("reference") or [])[:args.max]:
            title = ref.get("article-title") or ref.get("unstructured")
            if title:
                records.append(record(
                    "crossref", title,
                    authors=[ref["author"]] if ref.get("author") else [],
                    year=year_of(ref.get("year")),
                    venue=ref.get("journal-title"), doi=ref.get("DOI"),
                    url=(f"https://doi.org/{ref['DOI']}"
                         if ref.get("DOI") else None)))
            elif ref.get("DOI"):
                bare_dois.append(ref["DOI"])
        # many publishers deposit DOI-only references; resolve them in batch
        if bare_dois:
            params = {"filter": ",".join(f"doi:{d}" for d in bare_dois),
                      "rows": len(bare_dois)}
            url = ("https://api.crossref.org/works?"
                   + urllib.parse.urlencode(params))
            items = get_json(url).get("message", {}).get("items", [])
            records += [_crossref_record(w) for w in items]
    except Exception as exc:
        errors["crossref"] = str(exc)
    try:
        work = openalex_work(doi)
        ref_ids = [r.rstrip("/").split("/")[-1]
                   for r in (work.get("referenced_works") or [])[:args.max]]
        if ref_ids:
            params = {"filter": "openalex_id:" + "|".join(ref_ids),
                      "per-page": len(ref_ids)}
            if os.environ.get("OPENALEX_API_KEY"):
                params["api_key"] = os.environ["OPENALEX_API_KEY"]
            url = ("https://api.openalex.org/works?"
                   + urllib.parse.urlencode(params))
            records += [_openalex_record(w)
                        for w in get_json(url).get("results", [])]
    except Exception as exc:
        errors["openalex"] = str(exc)
    merged = dedupe([r for r in records if r["title"]])
    print(f"# References of DOI {doi}\n\n"
          f"Sources attempted: 2, failed: {len(errors)}"
          + (f" ({errors})" if errors else "")
          + f"\nRecords after dedupe: {len(merged)}\n")
    print("\n".join(md_lines(merged)))
    return 0 if merged else 1


# ---------------------------------------------------------------- author / trial / sources

def cmd_author(args):
    print(f"# Author search: {args.name}\n")
    try:
        params = {"search": args.name, "per-page": args.max}
        if os.environ.get("OPENALEX_API_KEY"):
            params["api_key"] = os.environ["OPENALEX_API_KEY"]
        url = "https://api.openalex.org/authors?" + urllib.parse.urlencode(params)
        for a in get_json(url).get("results", []):
            inst = ((a.get("last_known_institutions") or [{}])[0]
                    .get("display_name"))
            print(f"- OpenAlex: {a.get('display_name')} · works "
                  f"{a.get('works_count')} · cited {a.get('cited_by_count')} · "
                  f"{inst or '?'} · {a.get('id')}")
    except Exception as exc:
        print(f"- OpenAlex failed: {exc}")
    try:
        params = {"q": args.name, "rows": args.max}
        url = ("https://pub.orcid.org/v3.0/expanded-search/?"
               + urllib.parse.urlencode(params))
        data = get_json(url, headers={"Accept": "application/json"})
        for r in data.get("expanded-result", []) or []:
            name = " ".join(x for x in [r.get("given-names"),
                                        r.get("family-names")] if x)
            insts = ", ".join(r.get("institution-name") or [])
            print(f"- ORCID: {name} · {r.get('orcid-id')} · {insts or '?'}")
    except Exception as exc:
        print(f"- ORCID failed: {exc}")
    return 0


def cmd_trial(args):
    study = clinicaltrials_get(args.nct_id)
    rec = _trial_record(study)
    proto = study.get("protocolSection", {})
    ident = proto.get("identificationModule", {})
    sponsor = (proto.get("sponsorCollaboratorsModule", {})
               .get("leadSponsor", {}).get("name"))
    conditions = (proto.get("conditionsModule", {}).get("conditions") or [])
    outcomes = [o.get("measure") for o in
                (proto.get("outcomesModule", {}).get("primaryOutcomes") or [])]
    print(f"# {rec['extra']['nct_id']}: {rec['title']}\n")
    print(f"- Status: {rec['extra']['status']} · Phase: {rec['extra']['phase']} "
          f"· Enrollment: {rec['extra']['enrollment']}")
    print(f"- Sponsor: {sponsor}")
    print(f"- Conditions: {', '.join(conditions)}")
    print(f"- Primary outcomes: {'; '.join(o for o in outcomes if o)}")
    print(f"- URL: {rec['url']}")
    return 0


def cmd_sources(args):
    print("""Direct official hosts, no aggregator in between:
- pubmed          eutils.ncbi.nlm.nih.gov      3 req/s without key
- europepmc       www.ebi.ac.uk                generous, no key
- openalex        api.openalex.org             keyless pool can 429
- crossref        api.crossref.org             polite pool needs mailto, not sent
- semanticscholar api.semanticscholar.org      shared pool without key
- clinicaltrials  clinicaltrials.gov           API v2, no key
- orcid           pub.orcid.org                public search, no key
Optional env keys raise limits only: NCBI_API_KEY, OPENALEX_API_KEY,
SEMANTIC_SCHOLAR_API_KEY. They are read from the environment, never stored.""")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("search", help="multi-source literature search")
    p.add_argument("--query", required=True)
    p.add_argument("--sources", default=DEFAULT_SOURCES)
    p.add_argument("--max", type=int, default=10, help="records per source")
    p.add_argument("--from-year", type=int)
    p.add_argument("--to-year", type=int)
    p.add_argument("--out-prefix", help="also write <prefix>.jsonl and <prefix>.md")
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("verify", help="cross-check DOIs across four sources")
    p.add_argument("dois", nargs="+")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("citations", help="papers citing a DOI")
    p.add_argument("--doi", required=True)
    p.add_argument("--max", type=int, default=25)
    p.set_defaults(func=cmd_citations)

    p = sub.add_parser("references", help="reference list of a DOI")
    p.add_argument("--doi", required=True)
    p.add_argument("--max", type=int, default=50)
    p.set_defaults(func=cmd_references)

    p = sub.add_parser("author", help="author lookup in OpenAlex and ORCID")
    p.add_argument("--name", required=True)
    p.add_argument("--max", type=int, default=5)
    p.set_defaults(func=cmd_author)

    p = sub.add_parser("trial", help="one ClinicalTrials.gov record by NCT id")
    p.add_argument("--nct-id", required=True)
    p.set_defaults(func=cmd_trial)

    p = sub.add_parser("sources", help="list direct hosts and limits")
    p.set_defaults(func=cmd_sources)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
