"""Offline unit tests for scholar-verify. No network access required.

Network-facing source functions are replaced with fakes so the merging,
deduplication and DOI-verification logic can be tested deterministically.
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import scholar_verify as sv


def make_record(source, title, **kwargs):
    return sv.record(source, title, **kwargs)


class TestHelpers(unittest.TestCase):
    def test_clean_doi_strips_prefix_and_case(self):
        self.assertEqual(sv.clean_doi("https://doi.org/10.1000/ABC.Def"),
                         "10.1000/abc.def")
        self.assertEqual(sv.clean_doi(" 10.1000/xyz "), "10.1000/xyz")
        self.assertIsNone(sv.clean_doi(""))
        self.assertIsNone(sv.clean_doi(None))

    def test_norm_title_ignores_punctuation_and_case(self):
        self.assertEqual(sv.norm_title("Resistance Training: A Trial!"),
                         sv.norm_title("resistance training a trial"))

    def test_strip_jats(self):
        self.assertEqual(sv.strip_jats("<jats:p>Hello <b>world</b></jats:p>"),
                         "Hello world")
        self.assertIsNone(sv.strip_jats(""))

    def test_openalex_abstract_reconstruction(self):
        inv = {"training": [1], "Resistance": [0], "works": [2]}
        self.assertEqual(sv._openalex_abstract(inv), "Resistance training works")
        self.assertIsNone(sv._openalex_abstract(None))

    def test_year_of(self):
        self.assertEqual(sv.year_of("2026 Oct"), 2026)
        self.assertIsNone(sv.year_of("no year here"))


class TestDedupe(unittest.TestCase):
    def test_merges_same_doi_across_sources(self):
        a = make_record("pubmed", "A trial of training", doi="10.1/a",
                        pmid="123", authors=["Sun L"])
        b = make_record("openalex", "A trial of training", doi="10.1/A",
                        venue="J Testing", year=2026, cited_by=3,
                        authors=["Lingshu Sun", "Co Author"])
        merged = sv.dedupe([a, b])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["also_in"], ["openalex"])
        self.assertEqual(merged[0]["venue"], "J Testing")       # filled from b
        self.assertEqual(merged[0]["cited_by_count"], 3)        # filled from b
        self.assertEqual(len(merged[0]["authors"]), 2)          # longer list wins

    def test_merges_by_title_when_ids_missing(self):
        a = make_record("crossref", "Same Title Here")
        b = make_record("europepmc", "same title here!")
        self.assertEqual(len(sv.dedupe([a, b])), 1)

    def test_keeps_distinct_records(self):
        a = make_record("pubmed", "Paper one", doi="10.1/one")
        b = make_record("pubmed", "Paper two", doi="10.1/two")
        self.assertEqual(len(sv.dedupe([a, b])), 2)


class TestVerifyDoi(unittest.TestCase):
    """verify_doi with all four sources faked."""

    def _patch_sources(self, *, retracted=False, found=True):
        crossref = {"title": ["A trial of training"], "DOI": "10.1/a",
                    "author": [{"family": "Sun", "given": "L"}],
                    "published": {"date-parts": [[2026]]},
                    "container-title": ["J Testing"],
                    "is-referenced-by-count": 2,
                    "update-to": ([{"type": "retraction"}] if retracted else [])}
        openalex = {"display_name": "A trial of training",
                    "doi": "https://doi.org/10.1/a", "ids": {},
                    "authorships": [{"author": {"display_name": "L Sun"}}],
                    "publication_year": 2026,
                    "primary_location": {"source": {"display_name": "J Testing"}},
                    "cited_by_count": 2, "open_access": {"is_oa": True},
                    "type": "article", "is_retracted": retracted,
                    "abstract_inverted_index": None, "id": "https://openalex.org/W1"}
        europe = [make_record("europepmc", "A trial of training", doi="10.1/a",
                              year=2026, venue="J Testing", pmid="123",
                              extra={"retracted": retracted})] if found else []
        pubmed = [make_record("pubmed", "A trial of training", doi="10.1/a",
                              year=2026, venue="J Testing", pmid="123",
                              extra={"retracted": retracted})] if found else []
        def maybe(value):
            if found:
                return mock.Mock(return_value=value)
            return mock.Mock(side_effect=sv.SourceError("HTTP 404"))

        return mock.patch.multiple(
            sv,
            crossref_work=maybe(crossref),
            openalex_work=maybe(openalex),
            europepmc_search=mock.Mock(return_value=europe),
            pubmed_search=mock.Mock(return_value=pubmed),
        )

    def test_verified_across_sources(self):
        with self._patch_sources():
            report = sv.verify_doi("https://doi.org/10.1/A")
        self.assertEqual(report["verdict"], "verified across sources")
        self.assertEqual(report["title_agreement"], 1.0)
        self.assertFalse(report["retracted"])

    def test_retraction_signal_dominates_verdict(self):
        with self._patch_sources(retracted=True):
            report = sv.verify_doi("10.1/a")
        self.assertTrue(report["retracted"])
        self.assertIn("RETRACTED", report["verdict"])

    def test_not_found_anywhere(self):
        with self._patch_sources(found=False):
            report = sv.verify_doi("10.9999/fabricated")
        self.assertIn("not found in any source", report["verdict"])


class TestMarkdown(unittest.TestCase):
    def test_md_lines_include_ids_and_sources(self):
        r = make_record("pubmed", "A trial", doi="10.1/a", pmid="123",
                        authors=["Sun L"], venue="J Testing", year=2026,
                        url="https://pubmed.ncbi.nlm.nih.gov/123/")
        r["also_in"] = ["openalex"]
        (line,) = sv.md_lines([r])
        self.assertIn("DOI 10.1/a", line)
        self.assertIn("PMID 123", line)
        self.assertIn("also in openalex", line)


if __name__ == "__main__":
    unittest.main()
