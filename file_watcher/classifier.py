"""ClassifierService: Step 3 of the pipeline.

Takes ExtractionResults from the text extractor (Step 2) and decides a
category using local embedding similarity only -- no LLM calls anywhere in
this step. High-confidence matches auto-file; everything else goes to a
review queue.
"""

from __future__ import annotations

import logging
import time
from typing import Optional

from .config import WatcherConfig
from .corrections import CorrectionManager, CorrectionStore
from .embedding_matcher import EmbeddingMatcher, rank_categories
from .models import ClassificationResult, DecisionPath, ExtractionResult
from .taxonomy import TaxonomyManager

logger = logging.getLogger("file_watcher.classifier")


class ClassifierService:
    def __init__(
        self,
        config: WatcherConfig,
        taxonomy: Optional[TaxonomyManager] = None,
        matcher: Optional[EmbeddingMatcher] = None,
        correction_manager: Optional[CorrectionManager] = None,
    ) -> None:
        self.config = config

        # Model load failure is a hard, loud error -- no LLM fallback exists for this step.
        self.matcher = matcher or EmbeddingMatcher(config.embedding_model_name)

        self.taxonomy = taxonomy or TaxonomyManager(config.resolved_taxonomy_file(), reload_interval=config.taxonomy_reload_interval_seconds)

        if correction_manager is not None:
            self.corrections = correction_manager
        else:
            store = CorrectionStore(config.resolved_corrections_db_file(), max_per_category=config.max_corrections_per_category)
            self.corrections = CorrectionManager(store, self.matcher, self.taxonomy, drift_weight=config.centroid_drift_weight)

        self.taxonomy.on_change(self.corrections.rebuild_centroids)
        self.corrections.rebuild_centroids()
        self.taxonomy.start_watching()

    def shutdown(self) -> None:
        self.taxonomy.stop_watching()

    # -- public API -----------------------------------------------------

    def classify(self, extraction: ExtractionResult) -> ClassificationResult:
        start = time.monotonic()
        try:
            return self._classify_one(extraction, start)
        except Exception as exc:  # noqa: BLE001 -- one bad document must never stop the queue
            logger.exception("Unhandled classification error for %s", extraction.source_path)
            return ClassificationResult(
                source_path=extraction.source_path,
                category=None,
                decision_path=DecisionPath.REVIEW_UNCATEGORIZED,
                processing_time_seconds=round(time.monotonic() - start, 3),
                errors=[f"Unhandled classification exception: {exc}"],
            )

    def classify_batch(self, extractions: list[ExtractionResult]) -> list[ClassificationResult]:
        """Batch-embeds all classifiable documents in one model call, rather
        than one at a time, for backlog processing.
        """
        start = time.monotonic()
        centroids = self.corrections.all_centroids()

        texts: list[str] = []
        indices: list[int] = []
        results: list[Optional[ClassificationResult]] = [None] * len(extractions)

        for i, extraction in enumerate(extractions):
            try:
                text = self._build_classification_text(extraction)
            except Exception as exc:  # noqa: BLE001
                results[i] = ClassificationResult(
                    source_path=extraction.source_path,
                    category=None,
                    decision_path=DecisionPath.REVIEW_UNCATEGORIZED,
                    processing_time_seconds=0.0,
                    errors=[f"Unhandled classification exception: {exc}"],
                )
                continue
            if len(text.strip()) < self.config.min_classification_text_length:
                results[i] = self._make_result(extraction, None, DecisionPath.REVIEW_INSUFFICIENT_TEXT, start_time=start, errors=["Extracted text too short to classify"])
                continue
            texts.append(text)
            indices.append(i)

        if texts:
            if not centroids:
                for i in indices:
                    results[i] = self._make_result(extractions[i], None, DecisionPath.REVIEW_UNCATEGORIZED, start_time=start, errors=["No categories configured in taxonomy"])
            else:
                vectors = self._embed_batch_resilient(texts, indices, extractions, results, start)
                for i, doc_vector in zip(indices, vectors):
                    if doc_vector is None:
                        continue  # already populated with a failure result by _embed_batch_resilient
                    try:
                        results[i] = self._decide_from_vector(extractions[i], doc_vector, centroids, start)
                    except Exception as exc:  # noqa: BLE001
                        logger.exception("Unhandled classification error for %s", extractions[i].source_path)
                        results[i] = ClassificationResult(
                            source_path=extractions[i].source_path,
                            category=None,
                            decision_path=DecisionPath.REVIEW_UNCATEGORIZED,
                            processing_time_seconds=round(time.monotonic() - start, 3),
                            errors=[f"Unhandled classification exception: {exc}"],
                        )

        return results

    def _embed_batch_resilient(self, texts: list[str], indices: list[int], extractions: list[ExtractionResult], results: list, start: float) -> list:
        """Embeds `texts` in one batched model call for speed. If the batch
        call itself raises (e.g. one pathological input), falls back to
        embedding one at a time so a single bad document can't take down
        the rest of the backlog.
        """
        try:
            return list(self.matcher.embed(texts))
        except Exception:  # noqa: BLE001
            logger.warning("Batch embedding failed; falling back to per-document embedding for this backlog")

        vectors: list = []
        for i, text in zip(indices, texts):
            try:
                vectors.append(self.matcher.embed_one(text))
            except Exception as exc:  # noqa: BLE001
                logger.exception("Unhandled embedding error for %s", extractions[i].source_path)
                results[i] = ClassificationResult(
                    source_path=extractions[i].source_path,
                    category=None,
                    decision_path=DecisionPath.REVIEW_UNCATEGORIZED,
                    processing_time_seconds=round(time.monotonic() - start, 3),
                    errors=[f"Unhandled classification exception: {exc}"],
                )
                vectors.append(None)
        return vectors

    def record_correction(self, file_path: str, chosen_category: str, extracted_text: str, content_hash: Optional[str] = None) -> None:
        """Records a user confirmation/correction and blends it into that
        category's centroid (the feedback loop). Requires the extracted text
        so it can be embedded and stored as a snippet.
        """
        self.corrections.record_correction(file_path, chosen_category, extracted_text, content_hash)

    def rebuild_centroids(self) -> None:
        self.corrections.rebuild_centroids()

    def get_classification_text(self, extraction: ExtractionResult) -> str:
        """The exact text `classify()` would embed for this extraction --
        exposed so callers (e.g. the GUI's review queue) can persist it and
        later hand it back to `record_correction` unchanged.
        """
        return self._build_classification_text(extraction)

    # -- internals --------------------------------------------------------

    def _classify_one(self, extraction: ExtractionResult, start: float) -> ClassificationResult:
        text = self._build_classification_text(extraction)
        if len(text.strip()) < self.config.min_classification_text_length:
            return self._make_result(extraction, None, DecisionPath.REVIEW_INSUFFICIENT_TEXT, start_time=start, errors=["Extracted text too short to classify"])

        centroids = self.corrections.all_centroids()
        if not centroids:
            return self._make_result(extraction, None, DecisionPath.REVIEW_UNCATEGORIZED, start_time=start, errors=["No categories configured in taxonomy"])

        doc_vector = self.matcher.embed_one(text)
        return self._decide_from_vector(extraction, doc_vector, centroids, start)

    def _decide_from_vector(self, extraction: ExtractionResult, doc_vector, centroids: dict, start: float) -> ClassificationResult:
        ranked = rank_categories(doc_vector, centroids)
        top_name, top_score = ranked[0]
        runner_up_name, runner_up_score = ranked[1] if len(ranked) > 1 else (None, None)

        decision = self._decide(top_score, runner_up_score)
        category = top_name if decision == DecisionPath.AUTO_FILED else None
        return self._make_result(
            extraction,
            category,
            decision,
            top_category=top_name,
            top_score=top_score,
            runner_up_category=runner_up_name,
            runner_up_score=runner_up_score,
            start_time=start,
        )

    def _decide(self, top_score: float, runner_up_score: Optional[float]) -> DecisionPath:
        # Order matters: "nothing resembles this document at all" is checked
        # first since it's the most severe signal, ahead of a close call
        # between two runner-up scores that are both low.
        if top_score < self.config.uncategorized_floor:
            return DecisionPath.REVIEW_UNCATEGORIZED

        is_close_call = runner_up_score is not None and (top_score - runner_up_score) <= self.config.close_call_margin
        if is_close_call:
            return DecisionPath.REVIEW_CLOSE_CALL

        if top_score >= self.config.auto_file_threshold:
            return DecisionPath.AUTO_FILED

        return DecisionPath.REVIEW_LOW_CONFIDENCE

    def _build_classification_text(self, extraction: ExtractionResult) -> str:
        text = extraction.text or ""
        limit = self.config.classification_text_chars
        truncated = text[:limit]

        first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
        if first_line and len(first_line) < 120 and first_line not in truncated[: len(first_line) + 20]:
            truncated = f"{first_line}\n{truncated}"
        return truncated

    def _make_result(
        self,
        extraction: ExtractionResult,
        category: Optional[str],
        decision: DecisionPath,
        *,
        start_time: float,
        top_category: Optional[str] = None,
        top_score: Optional[float] = None,
        runner_up_category: Optional[str] = None,
        runner_up_score: Optional[float] = None,
        errors: Optional[list[str]] = None,
    ) -> ClassificationResult:
        return ClassificationResult(
            source_path=extraction.source_path,
            category=category,
            decision_path=decision,
            top_category=top_category,
            top_score=top_score,
            runner_up_category=runner_up_category,
            runner_up_score=runner_up_score,
            processing_time_seconds=round(time.monotonic() - start_time, 3),
            errors=errors or [],
        )
