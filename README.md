# scholar-verify

**Verify scholarly references against the official sources — no aggregator in between, no API key required.**

I built this tool for my own research workflow. During my doctoral research
on osteoporosis and osteosarcopenia in older adults — including a 32-week
randomized controlled trial of precise resistance training — I kept running
into the same problem: literature search results, and especially
AI-suggested citations, that look plausible but cannot be trusted until they
are checked against the source. A reference with a real-sounding title and a
fabricated DOI is worse than no reference at all.

So I wrote `scholar-verify` the way I run my studies: go to the primary
source, record what each source actually said, and report failures instead
of hiding them. It talks directly to the official APIs of PubMed, Europe
PMC, OpenAlex, Crossref, Semantic Scholar, ClinicalTrials.gov and ORCID,
merges what they return, and reports which sources succeeded and which
failed — so an incomplete result never reads as a complete one.

> 中文简介：这是我为自己的科研工作流写的小工具。它直连 PubMed、Europe PMC、
> OpenAlex、Crossref、Semantic Scholar、ClinicalTrials.gov 和 ORCID 的官方
> API（不经第三方聚合、免 API Key），做多源文献检索去重、DOI 四源交叉核查
> （含撤稿信号）、被引与参考文献查询。每个结果都报告成功/失败的来源数，
> 查不到就明说查不到，不把不完整的结果装成完整的。我日常用它核查 AI 给的
> 参考文献、跑文献雷达、追踪自己文章的被引、查临床试验注册记录。

## What it does

| Command | What I use it for |
|---|---|
| `search` | Search up to six sources at once, deduplicate by DOI / PMID / title, and print a Markdown list (or JSON / JSONL) with per-source success and failure counts |
| `verify` | Cross-check one or more DOIs against Crossref, OpenAlex, Europe PMC and PubMed — title agreement, citation counts, and retraction signals. This is how I check references an AI suggested before they enter a manuscript |
| `citations` | List papers citing a DOI (OpenAlex + Semantic Scholar) |
| `references` | Resolve the reference list of a DOI, including DOI-only deposited references (Crossref + OpenAlex) |
| `author` | Look an author up in OpenAlex and ORCID |
| `trial` | Read one ClinicalTrials.gov record by NCT id: status, phase, enrollment, sponsor, primary outcomes |
| `sources` | List the direct hosts and their rate limits |

## How I actually use it

**Checking references before they enter a manuscript.** When an AI assistant
suggests citations for a draft, every DOI goes through `verify` first. If
Crossref, OpenAlex, Europe PMC and PubMed agree on the title, I cite it. If
none of them has heard of it, it does not go in — no matter how convincing it
looked. If any source flags a retraction, I want to know before my reviewers
do.

**My literature radar.** I run scheduled multi-source searches on my topics —
osteosarcopenia, GLP-1 and myostatin, resistance training in older adults,
falls and frailty — and save the deduplicated records as JSONL. Because the
header reports per-source counts, I can tell a quiet week in the literature
apart from a week where half my sources were rate-limited. Those are very
different findings.

**Following my own work.** `citations` tells me who is citing my published
trial, and `references` lets me audit a reference list I inherited or
assembled quickly — including the DOI-only references publishers deposit,
which this tool resolves in batch.

**Trial landscape checks.** When I want to know what is already registered
before designing a study — or to sanity-check a competitor trial someone
mentioned — `trial` pulls the ClinicalTrials.gov record directly: status,
phase, enrollment, sponsor, primary outcomes. No secondary summary in
between.

**Medical-affairs style evidence checks.** The same workflow applies outside
academia: before a claim about a therapy goes into a slide deck or a
briefing, verify the underlying papers exist, check they have not been
retracted, and see who has cited them since. That is exactly the discipline
this tool automates.

## Quick start

Python 3.10+, standard library only — nothing to install.

```bash
git clone https://github.com/Lingshusun/scholar-verify.git
cd scholar-verify

# Verify a DOI across four sources (this one is my own published RCT)
python3 scholar_verify.py verify 10.1080/13813455.2026.2734595

# A fabricated DOI is reported as such, not silently dropped
python3 scholar_verify.py verify 10.9999/fabricated-doi-example

# Multi-source literature search, deduplicated
python3 scholar_verify.py search --query "osteosarcopenia resistance training" --max 5 --from-year 2024

# Save machine-readable records plus a Markdown list
python3 scholar_verify.py search --query "GLP-1 myostatin" --out-prefix results

# Trial record by NCT id
python3 scholar_verify.py trial --nct-id NCT07506538
```

Example output from `verify` on my paper:

```text
DOI 10.1080/13813455.2026.2734595: verified across sources
  crossref: Precise resistance training alleviates osteosarcopenia via the GLP-1/myostatin path... (2026, Archives of Physiology and Biochemistry) cited=1
  openalex: Precise resistance training alleviates osteosarcopenia via the GLP-1/myostatin path... (2026, Archives of Physiology and Biochemistry) cited=1
  europepmc: Precise resistance training alleviates osteosarcopenia via the GLP-1/myostatin path... (2026, Archives of physiology and biochemistry) cited=1
  pubmed: Precise resistance training alleviates osteosarcopenia via the GLP-1/myostatin path... (2026, Archives of physiology and biochemistry) cited=None
  title agreement: 1.0, retracted: False
```

A fuller search example is in [`examples/search-example.md`](examples/search-example.md).

## Design choices I care about

- **Direct official hosts only.** Every request goes to the source's own API
  (`eutils.ncbi.nlm.nih.gov`, `api.crossref.org`, …). No third-party
  aggregator can silently filter, delay or invent records.
- **Failures are part of the result.** If OpenAlex rate-limits the keyless
  pool, the header says so and the record count is labelled incomplete.
  "Not found" and "could not check" are different answers.
- **Retraction signals surface first.** If any source reports a retraction,
  the verdict leads with it. No signal is not proof a paper is clean —
  signals depend on what publishers deposit — but a present signal must
  never be buried.
- **Standard library only.** One file, no dependencies, runs anywhere
  Python runs. Optional API keys (environment variables only, never stored)
  raise rate limits but are never required.
- **Metadata is discovery, not evidence.** Titles and abstracts help me find
  papers; every claim still gets verified against the full text before it
  enters a manuscript. Please do the same.

## Rate limits and optional keys

Keyless pools are shared and can return HTTP 429 (I see this most with
OpenAlex and Semantic Scholar). The tool throttles per host, retries once,
then reports the failure instead of hammering the API. If you have free keys,
they are read from the environment and never written to disk:

```bash
export NCBI_API_KEY=...            # optional
export OPENALEX_API_KEY=...        # optional
export SEMANTIC_SCHOLAR_API_KEY=... # optional
```

Search responses are cached for 7 days under `~/.cache/scholar-verify`
(override with `SCHOLAR_VERIFY_CACHE`); pass `--no-cache` to force fresh
results. Queries carry public search terms only — never put unpublished
manuscript text or identifiable participant data into a query.

## Tests

Offline unit tests cover deduplication/merging, DOI cleaning, abstract
reconstruction and the verification verdicts (including the retraction and
not-found paths) with all network sources faked:

```bash
python3 -m unittest discover -s tests
```

## About me

I am Lingshu Sun, a clinical researcher working on osteoporosis,
osteosarcopenia and precise resistance training in older adults, including a
32-week randomized controlled trial on the GLP-1/myostatin pathway
([DOI 10.1080/13813455.2026.2734595](https://doi.org/10.1080/13813455.2026.2734595),
[NCT07506538](https://clinicaltrials.gov/study/NCT07506538)). I build small,
auditable tools like this one to make my research workflow — literature
radar, evidence checking, analysis, writing — reproducible end to end.

## AI-assisted development

I developed this tool with AI assistance and reviewed, tested and verified
every part of it myself against the live APIs before publishing. Design
decisions, source selection and the verification rules are mine; the same
standard I apply to citations applies here — nothing ships unchecked.

## License

[MIT](LICENSE). Data returned by the APIs belongs to the respective sources
and is subject to their terms.
