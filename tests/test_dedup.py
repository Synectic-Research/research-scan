"""Identifier normalisation, cid stability, and merge semantics (spec §8.2)."""

from __future__ import annotations

import pytest

from conftest import make_candidate
from research_scan import dedup
from research_scan.schema import Origin, Relation, SourceName, WorkType

# --- normalisation ----------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://doi.org/10.1257/AER.20210881", "10.1257/aer.20210881"),
        ("http://dx.doi.org/10.1000/X", "10.1000/x"),
        ("doi:10.1000/Example", "10.1000/example"),
        ("10.1000/Example", "10.1000/example"),
        ("  10.1000/example  ", "10.1000/example"),
        (None, None),
        ("", None),
    ],
)
def test_normalise_doi(raw, expected):
    assert dedup.normalise_doi(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2501.10120v2", "2501.10120"),
        ("arXiv:2501.10120", "2501.10120"),
        ("https://arxiv.org/abs/2501.10120v11", "2501.10120"),
        ("cs/0701001", "cs/0701001"),
        (None, None),
    ],
)
def test_normalise_arxiv(raw, expected):
    assert dedup.normalise_arxiv(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://pubmed.ncbi.nlm.nih.gov/37993839", "37993839"),
        ("37993839", "37993839"),
        (None, None),
    ],
)
def test_normalise_pmid(raw, expected):
    assert dedup.normalise_pmid(raw) == expected


def test_normalise_title_strips_case_accents_and_punctuation():
    assert dedup.normalise_title("Défaults, Nudges & Savings!") == "defaults nudges savings"
    assert dedup.normalise_title("  Spaced   out  ") == "spaced out"
    assert dedup.normalise_title(None) == ""


# --- cid --------------------------------------------------------------------


def test_cid_prefers_doi_over_every_other_identifier():
    candidate = make_candidate(doi="10.1000/x", arxiv="2501.10120", pmid="123456")
    assert dedup.primary_id(candidate) == ("doi", "10.1000/x")


def test_cid_priority_falls_through_doi_arxiv_pmid_title():
    assert dedup.primary_id(make_candidate(arxiv="2501.10120", pmid="1"))[0] == "arxiv"
    assert dedup.primary_id(make_candidate(pmid="1"))[0] == "pmid"
    assert dedup.primary_id(make_candidate())[0] == "title"


def test_cid_is_stable_across_runs_and_identifier_formatting():
    first = dedup.with_cid(make_candidate(doi="https://doi.org/10.1257/AER.20210881"))
    second = dedup.with_cid(make_candidate(doi="10.1257/aer.20210881", title="A different title"))

    assert first.cid == second.cid
    assert len(first.cid) == 12
    assert first.cid == dedup.with_cid(first).cid  # idempotent


def test_cid_differs_for_different_papers():
    left = dedup.with_cid(make_candidate(doi="10.1000/a"))
    right = dedup.with_cid(make_candidate(doi="10.1000/b"))
    assert left.cid != right.cid


def test_title_derived_cid_includes_the_year():
    same_title_2023 = dedup.with_cid(make_candidate(year=2023))
    same_title_2024 = dedup.with_cid(make_candidate(year=2024))
    assert same_title_2023.cid != same_title_2024.cid


# --- merging ----------------------------------------------------------------


def test_merge_keeps_the_union_of_what_both_records_knew():
    openalex = make_candidate(
        doi="10.1000/x",
        openalex="W1",
        abstract="A short abstract.",
        citation_count=10,
        venue="Journal of Defaults",
        authors=("Ada Researcher", "Bob Coauthor"),
    )
    s2 = make_candidate(
        doi="10.1000/x",
        s2="paper-1",
        arxiv="2501.10120",
        abstract="A considerably longer abstract with more detail in it.",
        tldr="Defaults matter.",
        citation_count=14,
        influential_citation_count=3,
        authors=("Ada Researcher",),
        source=SourceName.s2,
        query_id="Q2",
        rank=4,
    )

    merged = dedup.merge(dedup.with_cid(openalex), dedup.with_cid(s2))

    assert merged.ids.doi == "10.1000/x"
    assert merged.ids.openalex == "W1"
    assert merged.ids.s2 == "paper-1"
    assert merged.ids.arxiv == "2501.10120"
    assert merged.abstract.startswith("A considerably longer")
    assert merged.tldr == "Defaults matter."
    assert merged.citation_count == 14
    assert merged.influential_citation_count == 3
    assert len(merged.authors) == 2
    assert len(merged.origins) == 2
    assert {origin.query_id for origin in merged.origins} == {"Q1", "Q2"}


def test_merge_recomputes_the_cid_from_the_merged_identifiers():
    """An arXiv-only record that gains a DOI must move to the DOI's cid, not keep the arXiv one."""
    arxiv_only = dedup.with_cid(make_candidate(arxiv="2501.10120"))
    with_doi = dedup.with_cid(make_candidate(arxiv="2501.10120", doi="10.1000/x"))

    merged = dedup.merge(arxiv_only, with_doi)

    assert merged.cid == dedup.with_cid(make_candidate(doi="10.1000/x")).cid
    assert merged.cid != arxiv_only.cid


def test_merge_never_loses_a_retraction_flag():
    clean = dedup.with_cid(make_candidate(doi="10.1000/x"))
    retracted = dedup.with_cid(make_candidate(doi="10.1000/x", is_retracted=True))
    assert dedup.merge(clean, retracted).is_retracted is True


def test_merge_upgrades_an_unknown_type():
    unknown = dedup.with_cid(make_candidate(doi="10.1000/x", work_type=WorkType.other))
    known = dedup.with_cid(make_candidate(doi="10.1000/x", work_type=WorkType.review))
    assert dedup.merge(unknown, known).type is WorkType.review


def test_merge_deduplicates_identical_origins():
    origin = Origin(source=SourceName.openalex, relation=Relation.query, query_id="Q1", rank=0)
    left = dedup.with_cid(make_candidate(doi="10.1000/x", origins=[origin]))
    right = dedup.with_cid(make_candidate(doi="10.1000/x", origins=[origin]))
    assert len(dedup.merge(left, right).origins) == 1


# --- deduplicate ------------------------------------------------------------


def test_deduplicate_merges_on_doi_across_sources():
    candidates = [
        make_candidate(doi="https://doi.org/10.1257/AER.20210881", openalex="W1"),
        make_candidate(doi="10.1257/aer.20210881", s2="p1", source=SourceName.s2, query_id="Q2"),
    ]

    kept, report = dedup.deduplicate(candidates)

    assert len(kept) == 1
    assert report.merged_by == {"doi": 1}
    assert len(kept[0].origins) == 2


def test_deduplicate_merges_on_arxiv_and_pmid():
    kept, report = dedup.deduplicate(
        [
            make_candidate(title="A", arxiv="2501.10120v1"),
            make_candidate(title="A", arxiv="2501.10120"),
            make_candidate(title="B", pmid="https://pubmed.ncbi.nlm.nih.gov/999"),
            make_candidate(title="B", pmid="999"),
        ]
    )

    assert len(kept) == 2
    assert report.merged_by == {"arxiv": 1, "pmid": 1}


def test_fuzzy_title_match_needs_a_corroborating_signal():
    """Same title, different first author, five years apart — two different papers."""
    kept, _ = dedup.deduplicate(
        [
            make_candidate(
                title="Choice architecture and defaults", year=2018, authors=("Ann Alpha",)
            ),
            make_candidate(
                title="Choice architecture and defaults", year=2024, authors=("Bo Beta",)
            ),
        ]
    )
    assert len(kept) == 2


def test_fuzzy_title_match_accepts_reformatting_with_the_same_first_author():
    kept, report = dedup.deduplicate(
        [
            make_candidate(
                title="Choice Architecture and Defaults", year=2018, authors=("Ann Alpha",)
            ),
            make_candidate(
                title="Choice architecture, and defaults!", year=2024, authors=("Ann Alpha",)
            ),
        ]
    )
    assert len(kept) == 1
    assert report.merged_by == {"title": 1}


def test_fuzzy_title_match_accepts_a_neighbouring_year():
    kept, _ = dedup.deduplicate(
        [
            make_candidate(
                title="Choice architecture and defaults", year=2023, authors=("Ann Alpha",)
            ),
            make_candidate(
                title="Choice architecture and defaults", year=2024, authors=("Bo Beta",)
            ),
        ]
    )
    assert len(kept) == 1


def test_deduplicate_preserves_first_seen_order():
    kept, _ = dedup.deduplicate(
        [
            make_candidate(title="First", doi="10.1000/a"),
            make_candidate(title="Second", doi="10.1000/b"),
            make_candidate(title="First again", doi="10.1000/a"),
        ]
    )
    assert [candidate.title for candidate in kept] == ["First", "Second"]


def test_deduplicate_is_deterministic():
    candidates = [
        make_candidate(title="A", doi="10.1000/a"),
        make_candidate(title="B", arxiv="2501.1"),
        make_candidate(title="A", doi="10.1000/a", source=SourceName.s2),
    ]
    first = [candidate.cid for candidate in dedup.deduplicate(candidates)[0]]
    second = [candidate.cid for candidate in dedup.deduplicate(candidates)[0]]
    assert first == second


# --- merge_into_pool: a later stage folding into a screened pool (0.6.5) ----


def test_a_pool_paper_that_gains_a_doi_keeps_the_cid_the_agent_scored():
    """D5: re-keying an admitted paper orphans its screen score and re-admits it as 'new'."""
    pool = [dedup.with_cid(make_candidate(title="Graph rewiring", arxiv="2401.00001"))]
    refound = make_candidate(title="Graph rewiring", arxiv="2401.00001", doi="10.1000/rewire")

    updated, additions, _ = dedup.merge_into_pool(pool, [refound])

    assert additions == []
    assert [c.cid for c in updated] == [pool[0].cid]
    assert updated[0].ids.doi == "10.1000/rewire"  # it still learns the identifier
    assert len(updated[0].origins) == 1  # identical origins collapse


def test_a_frozen_cid_survives_a_later_stage_that_finds_nothing_about_it():
    """The next stage must not re-derive an admitted cid, even when no incoming record matches."""
    frozen = dedup.with_cid(make_candidate(title="Graph rewiring", arxiv="2401.00001"))
    frozen = frozen.model_copy(
        update={"ids": frozen.ids.model_copy(update={"doi": "10.1000/rewire"})}
    )
    assert frozen.cid != dedup.derive_cid(frozen)  # the state a 0.6.5 pool can hold

    updated, additions, _ = dedup.merge_into_pool(
        [frozen], [make_candidate(title="Unrelated", doi="10.1000/other")]
    )

    assert updated[0].cid == frozen.cid
    assert [c.ids.doi for c in additions] == ["10.1000/other"]


def test_two_pool_papers_never_collapse_into_each_other():
    """A pool record that gained another pool record's identifier must not swallow it."""
    alpha = dedup.with_cid(make_candidate(title="Alpha preprint", arxiv="2401.00002"))
    beta = dedup.with_cid(
        make_candidate(title="Beta journal version", doi="10.1000/beta", arxiv="2401.00002")
    )
    refound = make_candidate(
        title="Alpha preprint", arxiv="2401.00002", source=SourceName.s2, query_id="Q9"
    )

    updated, additions, _ = dedup.merge_into_pool([alpha, beta], [refound])

    assert [c.cid for c in updated] == [alpha.cid, beta.cid]
    assert additions == []
    assert len(updated[0].origins) == 2  # the re-find went to the first holder, alpha
    assert updated[1] == beta


def test_a_tagged_classic_keeps_its_tag_when_a_later_stage_finds_it_again():
    """D2: graph hits arrive untagged, and `and` stripped the tag from every re-found classic."""
    classic = dedup.with_cid(
        make_candidate(title="Classic", doi="10.1000/classic", year=2001)
    ).model_copy(update={"outside_window": True})
    refound = make_candidate(
        title="Classic",
        doi="10.1000/classic",
        year=2001,
        origins=[
            Origin(source=SourceName.s2, relation=Relation.references, seed_id="a" * 12, rank=0)
        ],
    )

    updated, _, _ = dedup.merge_into_pool([classic], [refound])

    assert updated[0].outside_window is True
    assert len(updated[0].origins) == 2  # the re-find still counts as a seed link


def test_an_in_window_pool_paper_is_not_tagged_by_a_re_find():
    paper = dedup.with_cid(make_candidate(title="Recent", doi="10.1000/recent"))
    tagged = make_candidate(
        title="Recent", doi="10.1000/recent", source=SourceName.s2, query_id="Q9"
    ).model_copy(update={"outside_window": True})

    updated, additions, _ = dedup.merge_into_pool([paper], [tagged])

    assert additions == []
    assert len(updated[0].origins) == 2  # the re-find did merge
    assert updated[0].outside_window is False


def test_new_papers_still_dedup_among_themselves_and_upgrade_to_the_doi_cid():
    """Only admitted records are frozen: a new arXiv hit that meets its DOI twin is one paper."""
    pool = [dedup.with_cid(make_candidate(title="Pool paper", doi="10.1000/pool"))]
    arxiv_hit = make_candidate(title="New paper", arxiv="2402.00003")
    doi_hit = make_candidate(title="New paper", arxiv="2402.00003", doi="10.1000/new")

    updated, additions, report = dedup.merge_into_pool(pool, [arxiv_hit, doi_hit])

    assert updated == pool
    assert len(additions) == 1
    assert additions[0].cid == dedup.with_cid(make_candidate(doi="10.1000/new")).cid
    assert report.merged_by == {"arxiv": 1}


def test_merge_into_pool_matches_deduplicate_when_no_defect_applies():
    """Zero drift: on a pool with no re-keying and no shared identifiers, both paths agree."""
    pool, _ = dedup.deduplicate(
        [
            make_candidate(title="A", doi="10.1000/a"),
            make_candidate(title="B", arxiv="2501.1"),
        ]
    )
    incoming = [
        make_candidate(title="A", doi="10.1000/a", source=SourceName.s2, query_id="Q9"),
        make_candidate(title="C", doi="10.1000/c"),
        make_candidate(title="C", doi="10.1000/c", source=SourceName.s2),
    ]

    merged, _ = dedup.deduplicate(pool + incoming)
    updated, additions, _ = dedup.merge_into_pool(pool, incoming)

    assert updated + additions == merged


def test_a_doi_hit_then_a_bridging_hit_does_not_re_add_an_arxiv_pool_paper():
    """The DOI-only hit arrives first and becomes an addition; the hit carrying both ids joins it.

    Without the fold-back pass the addition is the pool paper under its DOI key.
    """
    pool = [dedup.with_cid(make_candidate(title="Preprint title", arxiv="2401.00001"))]
    incoming = [
        make_candidate(title="Journal title", doi="10.1000/vor", year=2025),
        make_candidate(title="Journal title", doi="10.1000/vor", arxiv="2401.00001", year=2025),
    ]

    updated, additions, report = dedup.merge_into_pool(pool, incoming)

    assert additions == []
    assert updated[0].cid == pool[0].cid
    assert updated[0].ids.doi == "10.1000/vor"
    assert report.merged_by.get("pool") == 1


def test_an_arxiv_hit_stranded_before_its_pool_paper_learns_the_arxiv_id_is_folded_back():
    pool = [dedup.with_cid(make_candidate(title="Journal title", doi="10.1000/vor"))]
    incoming = [
        make_candidate(title="Preprint title", arxiv="2401.00001", year=2023),
        make_candidate(title="Journal title", doi="10.1000/vor", arxiv="2401.00001"),
    ]

    updated, additions, _ = dedup.merge_into_pool(pool, incoming)

    assert additions == []
    assert updated[0].cid == pool[0].cid
    assert updated[0].ids.arxiv == "2401.00001"


def test_an_identifier_a_pool_paper_gains_is_matched_later_in_the_same_stage():
    pool = [dedup.with_cid(make_candidate(title="Preprint title", arxiv="2401.00001"))]
    incoming = [
        make_candidate(title="Preprint title", arxiv="2401.00001", doi="10.1000/vor"),
        make_candidate(title="A renamed journal version", doi="10.1000/vor", year=2026),
    ]

    updated, additions, report = dedup.merge_into_pool(pool, incoming)

    assert additions == []
    assert len(updated[0].origins) == 1  # identical default origins collapse
    assert report.merged_by == {"arxiv": 1, "doi": 1}  # matched in the pass, not folded back


def test_a_frozen_cid_is_matched_by_the_doi_it_gained_in_an_earlier_stage():
    frozen = dedup.with_cid(make_candidate(title="Preprint title", arxiv="2401.00001"))
    frozen = frozen.model_copy(update={"ids": frozen.ids.model_copy(update={"doi": "10.1000/vor"})})

    updated, additions, _ = dedup.merge_into_pool(
        [frozen], [make_candidate(title="Renamed", doi="10.1000/vor", year=2026, query_id="Q9")]
    )

    assert additions == []
    assert updated[0].cid == frozen.cid
    assert len(updated[0].origins) == 2


def test_new_papers_merging_with_each_other_keep_the_in_window_rule():
    """Only admitted records keep their tag; two new records still resolve in-window-wins."""
    older = make_candidate(title="New paper", doi="10.1000/new").model_copy(
        update={"outside_window": True}
    )
    newer = make_candidate(title="New paper", doi="10.1000/new", source=SourceName.s2)

    _, additions, _ = dedup.merge_into_pool([], [older, newer])

    assert [c.outside_window for c in additions] == [False]


def test_additions_bridging_each_other_resolve_exactly_as_deduplicate_did():
    """Zero drift among additions: the latest holder of an identifier still wins, as before."""
    pool = [dedup.with_cid(make_candidate(title="Pool", doi="10.1000/pool"))]
    incoming = [
        make_candidate(title="Alpha", arxiv="2401.00001", query_id="Q1"),
        make_candidate(title="Beta", doi="10.1000/beta", year=2020, query_id="Q2"),
        make_candidate(
            title="Beta", doi="10.1000/beta", arxiv="2401.00001", year=2020, query_id="Q3"
        ),
        make_candidate(title="Alpha", arxiv="2401.00001", query_id="Q4"),
    ]

    merged, _ = dedup.deduplicate(pool + incoming)
    updated, additions, _ = dedup.merge_into_pool(pool, incoming)

    assert updated + additions == merged


def test_fold_back_runs_until_nothing_more_folds():
    """A later addition teaches the pool record the identifier an earlier addition holds."""
    pool = [dedup.with_cid(make_candidate(title="Pool paper", arxiv="2401.00001"))]
    incoming = [
        make_candidate(title="Stranded record", pmid="12345", year=2020),
        make_candidate(title="Journal version", doi="10.1000/vor", year=2025),
        make_candidate(title="Journal version", doi="10.1000/vor", pmid="12345", year=2025),
        make_candidate(title="Journal version", doi="10.1000/vor", arxiv="2401.00001", year=2025),
    ]

    updated, additions, _ = dedup.merge_into_pool(pool, incoming)

    assert additions == []
    assert updated[0].cid == pool[0].cid
    assert (updated[0].ids.doi, updated[0].ids.pmid) == ("10.1000/vor", "12345")
