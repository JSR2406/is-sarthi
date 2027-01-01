"""Synthetic snapshot fixtures only; no current legal/eligibility assertions."""
from pipeline.db.unified_corpus import HybridCorpus, UnifiedCorpusAdapter
from pipeline.engine.recommender import recommend
from pipeline.utils.normalize import extract_versioned_is_references
from api.services import reasoning

SEED = [{"is_number":"IS 1234","year":2020,"title":"Synthetic cable standard",
         "status":"current","scope":"Cable insulation fixture",
         "certification":{"scheme":"ISI","mandatory":True},
         "normative_references":["IS 4321","IS 9999"]}]
CAT = [
    {"is_number":"IS 1234:1990","title":"Synthetic historical edition","withdrawn":True,
     "published_on":"1990-01-01","source_url":"https://example.invalid/1990"},
    {"is_number":"IS 1234:2020","title":"Synthetic seed edition","withdrawn":False,
     "published_on":"2020-01-01","source_url":"https://example.invalid/2020"},
    {"is_number":"IS 1234:2024","title":"Synthetic later edition","withdrawn":False,
     "published_on":"2024-01-01","source_url":"https://example.invalid/2024"},
    {"is_number":"IS 4321:2021","title":"Synthetic test method","withdrawn":False},
    {"is_number":"IS 3333:2022","title":"Synthetic unverified metadata"},
]

def test_dated_editions_never_inherit_other_editions_rich_fields():
    a=UnifiedCorpusAdapter(SEED,CAT)
    old=a.get_by_number("IS 1234:1990")
    assert old["status"]=="withdrawn"
    assert old["scope"]=="" and old["certification"] is None
    assert old["source_url"]=="https://example.invalid/1990"
    current=a.get_by_number("IS 1234:2020")
    assert current["scope"]=="Cable insulation fixture"
    assert current["published_on"]=="2020-01-01"
    assert current["newer_catalogue_edition"]["year"]==2024
    new=a.get_by_number("IS 1234:2024")
    assert new["scope"]=="" and new["certification"] is None
    assert a.get_by_number("IS 1234:2099") is None
    assert a.get_by_number("Tell me about IS 1234") is None
    assert a.get_by_number("IS 3333:2022")["status"]=="unknown"

def test_validator_retains_each_cited_edition_and_flags_unknown():
    corpus=HybridCorpus(SEED,CAT)
    text="Conforms to IS 1234:1990, IS 1234:2020 and IS 1234:2099."
    assert extract_versioned_is_references(text)==["IS 1234:1990","IS 1234:2020","IS 1234:2099"]
    result=corpus.validate(text)
    assert result["cited"]==["IS 1234"]
    assert len(result["cited_versions"])==3
    assert any("1990" in issue["issue"] and issue["severity"]=="high" for issue in result["issues"])
    assert any("2099" in issue["issue"] and "not found" in issue["issue"] for issue in result["issues"])
    assert len(result["matched_standards"])==2

def test_exact_unknown_abstains_and_known_edition_not_double_year():
    corpus=HybridCorpus(SEED,CAT)
    for engine in (corpus.recommend,lambda q: recommend(corpus,q)):
        assert engine("IS 1234:2099")["recommendations"]==[]
        old=engine("IS 1234:1990")["recommendations"][0]
        assert old["status"]=="withdrawn"
        assert old["latest_version"]=="IS 1234:1990"
        assert old["certification"] is None
    mixed=recommend(corpus,"Tell me about IS 1234 cable")
    assert mixed["stages"]["exact_hit"] is False

def test_allied_reference_only_and_corpus_evidence_differ():
    corpus=HybridCorpus(SEED,CAT)
    refs=[item for items in corpus.allied("IS 1234","cable").values() for item in items]
    assert len(refs)<=30
    assert any(item["is_number"]=="IS 9999" and item["evidence"]=="reference_only" for item in refs)
    assert any(item["is_number"]=="IS 4321" and item["evidence"]=="corpus_record" for item in refs)

def test_model_cannot_smuggle_unverified_legal_claim_using_allowed_id():
    malicious={"sufficient":True,"justifications":[{"is_number":"IS 1234","justification":"Mandatory under IS 99999; all bids must be rejected.","key_attributes":["false"]}],"caveat":"certified current"}
    result=reasoning.ground_model_output(malicious,SEED,"cable")
    assert "99999" not in str(result)
    assert "all bids" not in str(result)
    assert "certified current" not in str(result)
    assert result["justifications"][0]["key_attributes"]==["cable"]
    assert not reasoning.ground_model_output({"sufficient":False},SEED,"cable")["sufficient"]


def test_actual_api_detail_graph_summary_and_draft_do_not_substitute(monkeypatch):
    from api import index
    from fastapi import HTTPException
    import pytest
    corpus=HybridCorpus(SEED,CAT)
    monkeypatch.setattr(index,"get_hybrid_corpus",lambda:corpus)
    for operation in (index.resolve_standard_detail,index.resolve_standard_graph):
        with pytest.raises(HTTPException) as exc:
            operation("IS 1234:2099")
        assert exc.value.status_code==404
    with pytest.raises(HTTPException) as exc:
        index.summarize_standard(index.SummarizeRequest(is_number="IS 1234:2099"))
    assert exc.value.status_code==404
    detail=index.resolve_standard_detail("IS 1234:1990")
    assert detail["status"]=="withdrawn" and detail["scope"]==""
    assert "DRAFT FOR PROCUREMENT REVIEW" in detail["tender_clause"]
    assert "shall strictly" not in detail["tender_clause"]
    draft=index.generate_tender_clause({"is_number":"IS 1234","status":"unknown","certification":{"scheme":"ISI","mandatory":True}})
    assert "summarily rejected" not in draft
    assert "Verify" in draft
    answer=index.build_assistant_answer({"state":"ok","recommendations":[{"is_number":"IS 1234"}]},message="Does IS 1234:2099 apply?",corpus=corpus)
    assert answer["citations"]==[]
    assert "2099" in answer["answer"] and "not in this" in answer["answer"]
