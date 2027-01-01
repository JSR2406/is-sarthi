"""
Unified Hybrid Corpus Adapter and Retrieval Architecture for IS Sarthi.

Logically unifies:
- Tier 1: Enriched Core (data/seed/standards.json) - 57 curated standards
  Authoritative for scope, normative references, allied citation graph,
  and mandatory certification schemes (ISI, CRS, Hallmarking).
- Tier 2: National BIS Catalogue (data/bis/standards.json) - 13,779 standards
  Authoritative for standard number discovery, official titles, department routing,
  aspect/type facets, validity/review dates, and active/withdrawn status.

Non-destructive: No duplicate files created on disk.
Tier 1 records retain 100% precedence for rich fields.
Tier 2 records contain only factual metadata; no fabricated scope or citations.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import json
import logging
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer

from pipeline.classify import ROLE_LABELS, classify_all
from pipeline.utils.normalize import (
    canonical_is_key,
    extract_all_is_references,
    extract_versioned_is_references,
    exact_designation,
    get_standard_family,
    is_equivalent_designation,
    normalize_is_number,
    split_number_and_year,
)

logger = logging.getLogger(__name__)

DEFAULT_SEED_PATH = Path(__file__).resolve().parents[2] / "data" / "seed" / "standards.json"
DEFAULT_BIS_PATH = Path(__file__).resolve().parents[2] / "data" / "bis" / "standards.json"


@dataclass
class UnifiedCorpusRecord:
    is_number: str
    canonical_key: str
    title: str
    tier: str  # "enriched" (Tier 1) or "catalogue" (Tier 2)
    source: str
    source_url: Optional[str] = None
    status: str = "unknown"
    year: Optional[int] = None
    published_on: Optional[str] = None
    valid_upto: Optional[str] = None
    department: Optional[str] = None
    department_name: Optional[str] = None
    aspect: Optional[str] = None
    degree_of_equivalence: Optional[str] = None
    scope: Optional[str] = None
    normative_references: list[str] = field(default_factory=list)
    certification: Optional[dict] = None
    amendments: list[dict] = field(default_factory=list)
    superseded_by: Optional[str] = None
    title_hindi: Optional[str] = None
    alternate_designations: list[str] = field(default_factory=list)
    raw_record: dict = field(default_factory=dict)

    @property
    def is_enriched(self) -> bool:
        return self.tier == "enriched"

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary matching the schema expected across IS Sarthi APIs."""
        return {
            "is_number": self.is_number,
            "canonical_key": self.canonical_key,
            "title": self.title,
            "title_hindi": self.title_hindi,
            "year": self.year,
            "status": self.status,
            "division": self.department,
            "department": self.department,
            "department_name": self.department_name,
            "scope": self.scope or "",
            "normative_references": self.normative_references,
            "amendments": self.amendments,
            "certification": self.certification,
            "superseded_by": self.superseded_by,
            "published_on": self.published_on,
            "valid_upto": self.valid_upto,
            "aspect": self.aspect,
            "degree_of_equivalence": self.degree_of_equivalence,
            "tier": self.tier,
            "is_enriched": self.is_enriched,
            "sources": [self.source],
            "source_url": self.source_url,
            "evidence_note": "Corpus snapshot; verify current BIS edition and applicability before procurement use.",
            "alternate_designations": self.alternate_designations,
        }


class UnifiedCorpusAdapter:
    """
    Non-destructive logical combiner for Tier 1 (Seed) and Tier 2 (BIS Catalogue).
    """

    def __init__(
        self,
        seed_records: list[dict],
        bis_records: Optional[list[dict]] = None,
    ):
        self.tier1_raw = seed_records
        self.tier2_raw = bis_records or []

        self.records: list[dict] = []
        self.records_by_number: dict[str, dict] = {}
        self.canonical_map: dict[str, dict] = {}
        self.tier1_canonical_keys: set[str] = set()
        self.edition_map: dict[tuple[str, int], dict] = {}

        self._canonical_overlap_count = 0
        self._build_unified_index()

    def _build_unified_index(self) -> None:
        """
        Merge Tier 1 and Tier 2 records with Tier 1 precedence for rich fields.
        """
        # 1. Process Tier 1 Enriched Records
        for s in self.tier1_raw:
            raw_num = s.get("is_number", "")
            canon_key = normalize_is_number(raw_num) or raw_num

            rec = UnifiedCorpusRecord(
                is_number=raw_num,
                canonical_key=canon_key,
                title=s.get("title", ""),
                tier="enriched",
                source="Seed Enriched Corpus (Tier 1)",
                source_url=s.get("source_url"),
                status=s.get("status", "unknown"),
                year=s.get("year"),
                department=s.get("division"),
                department_name=None,
                scope=s.get("scope"),
                normative_references=list(s.get("normative_references", [])),
                certification=s.get("certification"),
                amendments=list(s.get("amendments", [])),
                superseded_by=s.get("superseded_by"),
                raw_record=s,
            )

            rec_dict = rec.to_dict()
            self.records.append(rec_dict)
            self.records_by_number[raw_num] = rec_dict
            self.canonical_map[canon_key] = rec_dict
            self.tier1_canonical_keys.add(canon_key)
            if isinstance(rec_dict.get('year'), int):
                self.edition_map[(canon_key, rec_dict['year'])] = rec_dict

        # 2. Process Tier 2 Catalogue Records
        for b in self.tier2_raw:
            b_num = b.get("is_number", "")
            if not b_num:
                continue

            canon_key, year = split_number_and_year(b_num)
            if not canon_key:
                canon_key = normalize_is_number(b_num) or b_num

            # Check for canonical overlap with Tier 1
            if canon_key in self.tier1_canonical_keys:
                # Enrich Tier 1 with official catalogue metadata without overwriting rich fields
                tier1_rec = self.canonical_map[canon_key]
                self._canonical_overlap_count += 1

                if b_num not in tier1_rec.get("alternate_designations", []):
                    tier1_rec.setdefault("alternate_designations", []).append(b_num)

                # Never attach another revision's metadata, scope or certification to this seed.
                if year != tier1_rec.get('year') or year is None:
                    different = self._catalogue_record(b, canon_key, year)
                    self.records_by_number[b_num] = different
                    if year is not None:
                        self.edition_map[(canon_key, year)] = different
                    if (year and tier1_rec.get('year') and year > tier1_rec['year']
                            and different['status'] == 'current'):
                        previous = tier1_rec.get('newer_catalogue_edition')
                        if not previous or year > previous['year']:
                            tier1_rec['newer_catalogue_edition'] = {
                                'year': year, 'is_number': b_num, 'source_url': different.get('source_url'),
                            }
                    continue

                if b.get('source_url') and not tier1_rec.get('source_url'):
                    tier1_rec['source_url'] = b['source_url']
                if b.get('withdrawn') is True and tier1_rec.get('status') != 'superseded':
                    tier1_rec['status'] = 'withdrawn'
                # Populate missing non-rich metadata from official catalogue
                if not tier1_rec.get("published_on") and b.get("published_on"):
                    tier1_rec["published_on"] = b.get("published_on")
                if not tier1_rec.get("valid_upto") and b.get("valid_upto"):
                    tier1_rec["valid_upto"] = b.get("valid_upto")
                if not tier1_rec.get("department_name") and b.get("department_name"):
                    tier1_rec["department_name"] = b.get("department_name")
                if not tier1_rec.get("division") and b.get("department_alias"):
                    tier1_rec["division"] = b.get("department_alias")
                    tier1_rec["department"] = b.get("department_alias")
                if not tier1_rec.get("aspect") and b.get("aspect"):
                    tier1_rec["aspect"] = b.get("aspect")
                if not tier1_rec.get("degree_of_equivalence") and b.get("degree_of_equivalence"):
                    tier1_rec["degree_of_equivalence"] = b.get("degree_of_equivalence")
                if not tier1_rec.get("title_hindi") and b.get("title_hindi"):
                    tier1_rec["title_hindi"] = b.get("title_hindi")

                # Map BIS raw number to the enriched record for instant lookup
                self.records_by_number[b_num] = tier1_rec
                if year is not None:
                    self.edition_map[(canon_key, year)] = tier1_rec
            else:
                rec_dict = self._catalogue_record(b, canon_key, year)
                self.records.append(rec_dict)
                self.records_by_number[b_num] = rec_dict
                if year is not None:
                    self.edition_map[(canon_key, year)] = rec_dict
                existing = self.canonical_map.get(canon_key)
                if not existing or (
                    rec_dict['status'] == 'current'
                    and (existing.get('status') != 'current' or
                         (year or 0) > (existing.get('year') or 0))
                ):
                    self.canonical_map[canon_key] = rec_dict

    @staticmethod
    def _catalogue_record(b: dict, canon_key: str, year: Optional[int]) -> dict:
        status = ("withdrawn" if b.get("withdrawn") is True else
                  "current" if b.get("withdrawn") is False else "unknown")
        return UnifiedCorpusRecord(
            is_number=b["is_number"], canonical_key=canon_key,
            title=b.get("title", ""), tier="catalogue",
            source="Official BIS Published Standards Catalogue (Tier 2)",
            source_url=b.get("source_url"), status=status, year=year,
            published_on=b.get("published_on"), valid_upto=b.get("valid_upto"),
            department=b.get("department_alias"), department_name=b.get("department_name"),
            aspect=b.get("aspect"), degree_of_equivalence=b.get("degree_of_equivalence"),
            title_hindi=b.get("title_hindi"), raw_record=b,
        ).to_dict()

    def get_by_number(self, query_number: Optional[str]) -> Optional[dict]:
        """
        Fast multi-stage lookup by standard number:
        1. Exact raw key match (e.g. 'IS 1554-1' or 'IS 1554 (Part 1):1988')
        2. Canonical key match (e.g. 'IS 1554-1')
        """
        if not query_number:
            return None
        stripped = str(query_number).strip()
        canon, year = exact_designation(stripped)
        if year is not None:
            return self.edition_map.get((canon, year))
        if stripped in self.records_by_number:
            return self.records_by_number[stripped]
        if canon and canon in self.canonical_map:
            return self.canonical_map[canon]
        return None

    @property
    def total_count(self) -> int:
        return len(self.records)

    @property
    def tier1_count(self) -> int:
        return len(self.tier1_raw)

    @property
    def tier2_count(self) -> int:
        return len(self.records) - len(self.tier1_raw)

    @property
    def canonical_overlap_count(self) -> int:
        return self._canonical_overlap_count


class HybridCorpus:
    """
    Unified Hybrid Retrieval Corpus for IS Sarthi.

    Drop-in compatible with OfflineCorpus:
    - Provides recommend(), retrieve(), validate(), allied(), and by_number.
    - Accurately distinguishes Tier-1 Enriched Core from Tier-2 Catalogue.
    - Zero fabrication of scope, citations, or certification.
    """

    def __init__(
        self,
        seed_records: list[dict],
        bis_records: Optional[list[dict]] = None,
    ):
        self.adapter = UnifiedCorpusAdapter(seed_records, bis_records)
        self.records = self.adapter.records
        self.by_number = self.adapter.records_by_number

        # Graph built strictly from Tier 1 records holding normative_references
        titles = {r["is_number"]: r.get("title", "") for r in self.records}
        self.graph: dict[str, list[dict]] = {
            r["is_number"]: classify_all(
                r.get("normative_references", []), title_lookup=titles
            )
            if r.get("tier") == "enriched"
            else []
            for r in self.records
        }

        # Vectorizers
        self.dense_vec = TfidfVectorizer(
            analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True, min_df=1
        )
        self.sparse_vec = TfidfVectorizer(
            analyzer="word", ngram_range=(1, 2), sublinear_tf=True, stop_words="english"
        )

        # Retrieval documents:
        # Tier 1 uses title + scope.
        # Tier 2 uses factual designation, title, department, and aspect.
        documents = []
        for r in self.records:
            if r.get("tier") == "enriched":
                doc = f"{r.get('title', '')}. {r.get('scope', '')}"
            else:
                dept_str = r.get("department_name") or r.get("department") or ""
                aspect_str = r.get("aspect") or ""
                doc = f"{r.get('is_number', '')} {r.get('title', '')}. Department: {dept_str}. Aspect: {aspect_str}."
            documents.append(doc)

        logger.info("Fitting TF-IDF index over %d unified documents...", len(documents))
        self.dense_matrix = self.dense_vec.fit_transform(documents)
        self.sparse_matrix = self.sparse_vec.fit_transform(documents)
        self.ids = [r["is_number"] for r in self.records]

    @classmethod
    def from_files(
        cls,
        seed_path: Path = DEFAULT_SEED_PATH,
        bis_path: Path = DEFAULT_BIS_PATH,
    ) -> HybridCorpus:
        """Instantiate HybridCorpus from disk paths."""
        seeds: list[dict] = []
        if seed_path.exists():
            with open(seed_path, "r", encoding="utf-8") as f:
                seeds = json.load(f)

        bis_standards: list[dict] = []
        if bis_path.exists():
            try:
                with open(bis_path, "r", encoding="utf-8") as f:
                    bis_data = json.load(f)
                    bis_standards = bis_data.get("standards", [])
            except Exception as exc:
                logger.warning("Could not load BIS catalogue from %s: %s", bis_path, exc)

        return cls(seed_records=seeds, bis_records=bis_standards)

    # --- Retrieval ------------------------------------------------------

    def _rank(
        self, matrix: Any, vectorizer: Any, query: str, top_k: int
    ) -> list[tuple[str, float]]:
        vector = vectorizer.transform([query])
        scores = (matrix @ vector.T).toarray().ravel()
        order = np.argsort(-scores)[:top_k]
        return [(self.ids[i], float(scores[i])) for i in order if scores[i] > 0]

    def retrieve(
        self, query: str, top_k: int = 5, rrf_k: int = 60
    ) -> list[dict]:
        """
        Hybrid retrieval fusing dense subword TF-IDF and sparse word TF-IDF via RRF.
        Returns ranked candidate entries tagged with their tier.
        """
        dense = self._rank(self.dense_matrix, self.dense_vec, query, 35)
        sparse = self._rank(self.sparse_matrix, self.sparse_vec, query, 35)

        fused: dict[str, dict] = {}
        for rank, (is_number, score) in enumerate(dense, start=1):
            record = self.by_number.get(is_number, {})
            fused[is_number] = {
                "is_number": is_number,
                "tier": record.get("tier", "catalogue"),
                "dense_rank": rank,
                "dense": score,
                "sparse_rank": None,
                "sparse": 0.0,
            }
        for rank, (is_number, score) in enumerate(sparse, start=1):
            record = self.by_number.get(is_number, {})
            entry = fused.setdefault(
                is_number,
                {
                    "is_number": is_number,
                    "tier": record.get("tier", "catalogue"),
                    "dense_rank": None,
                    "dense": 0.0,
                    "sparse_rank": None,
                    "sparse": 0.0,
                },
            )
            entry["sparse_rank"], entry["sparse"] = rank, score

        for entry in fused.values():
            score = 0.0
            if entry["dense_rank"]:
                score += 1 / (rrf_k + entry["dense_rank"])
            if entry["sparse_rank"]:
                score += 1 / (rrf_k + entry["sparse_rank"])
            entry["fused"] = score

        ranked = sorted(fused.values(), key=lambda e: e["fused"], reverse=True)[:top_k]
        self._confidence(ranked)
        return ranked

    @staticmethod
    def _confidence(ranked: list[dict]) -> None:
        """Blend absolute similarity, cross-arm agreement, and leader margin."""
        if not ranked:
            return

        runner_up = ranked[1]["dense"] if len(ranked) > 1 else 0.0

        for index, entry in enumerate(ranked):
            quality = min(1.0, entry["dense"] / 0.40)
            agreement = 1.0 if (entry["dense_rank"] and entry["sparse_rank"]) else 0.0
            margin = (
                min(1.0, max(0.0, (entry['dense'] - runner_up) / 0.40))
                if index == 0
                else 0.0
            )
            confidence = min(1.0, 0.65 * quality + 0.15 * agreement + 0.20 * margin)
            # A weak character-only match is not robust product evidence.
            if not entry["sparse_rank"] and entry["dense"] < 0.20:
                confidence = min(confidence, 0.24)
            entry["confidence"] = round(confidence, 3)

    # --- Enrichment & Graph ---------------------------------------------

    def allied(
        self, is_number: str, query: str, depth: int = 2
    ) -> dict[str, list[dict]]:
        """
        Traverse citation graph for Tier 1 standards.
        Tier 2 standards safely return empty taxonomy without failure.
        """
        record = self.adapter.get_by_number(is_number)
        if not record or record.get("tier") != "enriched":
            return {}

        seen: dict[str, dict] = {}
        frontier = [(record["is_number"], 0)]

        depth = max(0, min(depth, 2))
        while frontier and len(seen) < 30:
            current, hop = frontier.pop(0)
            if hop >= depth:
                continue
            for ref in self.graph.get(current, [])[:30]:
                if len(seen) >= 30:
                    break
                target = ref["is_number"]
                if target == is_number or target in seen:
                    continue
                target_rec = self.adapter.get_by_number(target) or {}
                seen[target] = {
                    "is_number": target,
                    "title": target_rec.get("title") or ref.get("title"),
                    "status": target_rec.get("status", "unknown"),
                    "source_url": target_rec.get("source_url"),
                    "evidence": "corpus_record" if target_rec else "reference_only",
                    "ref_type": ref["ref_type"],
                    "role": ROLE_LABELS.get(ref["ref_type"], "Related product"),
                    "hop": hop + 1,
                }
                frontier.append((target, hop + 1))

        if seen:
            query_vector = self.dense_vec.transform([query])
            for item in seen.values():
                item_rec = self.adapter.get_by_number(item["is_number"]) or {}
                text = f"{item['title'] or ''} {item_rec.get('scope', '')}"
                similarity = float(
                    (self.dense_vec.transform([text]) @ query_vector.T).toarray().ravel()[0]
                )
                item["relevance"] = round(0.6 * (1 / item["hop"]) + 0.4 * similarity, 3)

        by_role: dict[str, list[dict]] = {}
        for item in sorted(seen.values(), key=lambda i: -i.get("relevance", 0)):
            role_label = ROLE_LABELS.get(item["ref_type"], "Related product")
            by_role.setdefault(role_label, []).append(item)
        return by_role

    def justify(self, query: str, record: dict) -> str:
        """
        Generate contextual justification for recommendation.
        Distinguishes Tier 1 scope matching from Tier 2 catalogue matching.
        """
        tier = record.get("tier", "catalogue")
        if tier == "enriched" and record.get("scope"):
            terms = set(re.findall(r"[a-z]{4,}", query.lower()))
            text = f"{record.get('title','')} {record.get('scope','')}".lower()
            overlap = sorted(t for t in terms if t in text)[:4]
            if overlap:
                return (
                    f"Retrieved scope shares these terms with the specification: {', '.join(overlap)}. Verify applicability in the source."
                )
            return "Closest semantic match; review the scope before citing."

        # Tier 2 justification (honest and transparent about evidence source)
        dept = record.get("department_name") or record.get("department") or "BIS"
        aspect = record.get("aspect") or "Standard"
        return (
            f"National catalogue match from BIS {dept} ({aspect}). "
            f"Catalogue status in this snapshot: {record.get('status', 'unknown')}. Full scope and current applicability are not verified."
        )

    # --- Public Endpoints -----------------------------------------------

    def recommend(self, query: str, top_k: int = 5) -> dict:
        """
        Recommend standards matching a query across both Tier 1 and Tier 2.
        Preserves Tier-1 rich dossiers and Tier-2 national catalogue coverage.
        """
        # Exact dated lookups share the same no-substitution behavior as staged API.
        exact_key, _ = exact_designation(query)
        if exact_key:
            from pipeline.engine.recommender import recommend as staged_recommend
            return staged_recommend(self, query, top_k=top_k)
        ranked = self.retrieve(query, top_k=max(1, min(top_k, 10)))
        if not ranked or ranked[0]["confidence"] < 0.25:
            return {
                "query": query,
                "state": "low_confidence",
                "message": "No confident match. Add material, rating or application detail.",
                "recommendations": [],
            }

        recommendations = []
        for entry in ranked:
            record = self.by_number[entry["is_number"]]
            tier = record.get("tier", "catalogue")
            certification = record.get("certification")
            amendments = record.get("amendments") or []
            year = record.get("year")

            base, embedded_year = split_number_and_year(record["is_number"])
            version = f"{base}:{year}" if base and year else record["is_number"]
            if amendments:
                version += f" (Amdt {amendments[-1]['number']}, {amendments[-1].get('date','')})"

            recommendations.append(
                {
                    "is_number": record["is_number"],
                    "canonical_key": record.get("canonical_key", record["is_number"]),
                    "title": record.get("title"),
                    "title_hindi": record.get("title_hindi"),
                    "tier": tier,
                    "is_enriched": tier == "enriched",
                    "status": record.get("status", "unknown"),
                    "department": record.get("department"),
                    "department_name": record.get("department_name"),
                    "aspect": record.get("aspect"),
                    "published_on": record.get("published_on"),
                    "valid_upto": record.get("valid_upto"),
                    "superseded_by": record.get("superseded_by"),
                    "latest_version": version,
                    "source_url": record.get("source_url"),
                    "evidence_note": record.get("evidence_note"),
                    "newer_catalogue_edition": record.get("newer_catalogue_edition"),
                    "confidence": entry["confidence"],
                    "band": (
                        "High"
                        if entry["confidence"] >= 0.75
                        else "Medium"
                        if entry["confidence"] >= 0.50
                        else "Low"
                    ),
                    "justification": self.justify(query, record),
                    "certification": certification,
                    "amendments": amendments,
                    "allied": self.allied(record["is_number"], query)
                    if tier == "enriched"
                    else {},
                    "signals": {
                        "dense_rank": entry["dense_rank"],
                        "sparse_rank": entry["sparse_rank"],
                    },
                }
            )

        return {"query": query, "state": "ok", "recommendations": recommendations}

    def validate(self, spec_text: str) -> dict:
        """
        Validate cited IS designators against the unified corpus.
        Resolves both Tier 1 and Tier 2 standards using canonical matching.
        """
        cited = extract_all_is_references(spec_text)
        cited_versions = extract_versioned_is_references(spec_text)
        issues, suggestions, suggested_additions = [], [], []

        for designation in cited_versions:
            is_number, _ = split_number_and_year(designation)
            record = self.adapter.get_by_number(designation)
            if not record:
                issues.append(
                    {
                        "is_number": is_number,
                        "severity": "info",
                        "issue": f"Edition or designation {designation} not found in unified corpus",
                        "action": ("Verify on the BIS portal (bis.gov.in → Know Your Standards). "
                                   "Check the exact year/part — catalogue coverage is incomplete."),
                    }
                )
                # Beyond-corpus help: same-family records that DO exist, clearly
                # labeled as neighbours to verify — never as replacements.
                family = get_standard_family(is_number)
                if family:
                    for cand in self.records:
                        if len([s for s in suggested_additions
                                if s.get("referenced_by") == is_number]) >= 3:
                            break
                        if (get_standard_family(cand.get("is_number")) == family
                                and cand.get("is_number") not in cited):
                            suggested_additions.append({
                                "is_number": cand["is_number"],
                                "title": cand.get("title"),
                                "role": "Same family — verify applicability",
                                "referenced_by": is_number,
                            })
                continue

            status = record.get("status", "unknown")
            tier = record.get("tier", "catalogue")

            # Check withdrawn / superseded status
            if status in ("withdrawn", "superseded"):
                successor = record.get("superseded_by")
                issues.append(
                    {
                        "is_number": is_number,
                        "severity": "high",
                        "issue": f"{designation} is recorded as {status} in the corpus snapshot",
                        "action": f"Verify possible successor {successor} with BIS before replacing."
                        if successor
                        else "Consult latest BIS catalogue for active successor.",
                    }
                )

            # Check review date expiration
            valid_upto = record.get("valid_upto")
            try:
                review_lapsed = bool(valid_upto) and date.fromisoformat(str(valid_upto)) < date.today()
            except ValueError:
                review_lapsed = False
            if review_lapsed:
                issues.append(
                    {
                        "is_number": is_number,
                        "severity": "low",
                        "issue": f"Standard review window lapsed on {valid_upto}",
                        "action": "Confirm whether BIS has issued reaffirmation or revision.",
                    }
                )

            # Check certification requirements for Tier 1
            certification = record.get("certification") or {}
            if certification.get("mandatory"):
                issues.append(
                    {
                        "is_number": is_number,
                        "severity": "medium",
                        "issue": f"Snapshot records {certification.get('scheme', 'BIS')} certification as mandatory; current QCO applicability is unverified",
                        "action": f"Verify applicable BIS {certification.get('scheme_label', 'certification')} requirements, effective dates and exemptions before drafting criteria.",
                    }
                )

            # Positive acknowledgment
            suggestions.append(
                {
                    "is_number": is_number,
                    "canonical_key": record.get("canonical_key"),
                    "cited_edition": designation,
                    "source_url": record.get("source_url"),
                    "title": record.get("title"),
                    "tier": tier,
                    "status": status,
                    "department": record.get("department_name") or record.get("department"),
                }
            )

        for designation in cited_versions:
            is_num, _ = split_number_and_year(designation)
            rec = self.adapter.get_by_number(designation)
            if rec and rec.get("tier") == "enriched":
                for ref in self.graph.get(rec.get("is_number", is_num), []):
                    target = ref["is_number"]
                    if target not in cited and not any(s["is_number"] == target for s in suggested_additions):
                        target_rec = self.adapter.get_by_number(target) or {}
                        suggested_additions.append({
                            "is_number": target,
                            "title": target_rec.get("title") or ref.get("title"),
                            "role": ROLE_LABELS.get(ref.get("ref_type"), "Related product"),
                            "referenced_by": is_num,
                        })

        order = {"high": 0, "medium": 1, "low": 2, "info": 3}
        issues.sort(key=lambda i: order.get(i["severity"], 4))

        return {
            "cited": cited,
            "cited_versions": cited_versions,
            "standards_checked": len(cited),
            "valid_standards": len(suggestions),
            "issues": issues,
            "suggested_additions": suggested_additions[:10],
            "matched_standards": suggestions,
        }

