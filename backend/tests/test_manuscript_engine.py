"""Unified writing engine: outline rules, evidence filters, matrix validation, mappings, verification, references."""
import json
from types import SimpleNamespace
import unittest

from app.providers.ollama_studio import OllamaRESTTransport, estimate_tokens
from app.services.literature_matrix import NOT_FOUND, NOT_REPORTED, accept, assisted_cells, cell_summary, extract_paper, rejected
from app.services.manuscript_engine import (apply_verification, build_references, pending_claims, verification_summary,
                                            write_generated_section, write_references)
from app.services.manuscript_plan import build_outline, clean_heading, search_methods_text, section_role, valid_domain
from app.services.orchestra_export import manuscript_files, verification_state, with_claim_citations
from app.services.orchestra_runs import _validate_draft
from app.services.studio_writing import WritingProviderError, is_bibliography, looks_like_reference_list


REFERENCE_LIST = (
    "Lewis, P., Perez, E., Piktus, A. (2020). Retrieval-augmented generation for knowledge-intensive NLP tasks. "
    "Advances in Neural Information Processing Systems, 33, 9459-9474. Ji, Z., Lee, N., Frieske, R. (2023). Survey of "
    "hallucination in natural language generation. ACM Computing Surveys, 55(12): 1-38. doi:10.1145/3571730. "
    "Shuster, K., Poff, S. (2021). Retrieval augmentation reduces hallucination in conversation. In Proceedings of EMNLP, "
    "pp. 3784-3803. Gao, Y., Xiong, Y. (2023). Retrieval-augmented generation for large language models. arXiv preprint "
    "arXiv:2312.10997."
)
PROSE = ("Retrieval-augmented generation reduced unsupported answers in the open-domain benchmark (Lewis et al., 2020). "
         "We found that grounding the generator in retrieved passages lowered the hallucination rate from 21% to 9%, "
         "although the effect was smaller for multi-hop questions. This suggests that retrieval quality remains a "
         "bottleneck for factual consistency.")


class OutlineTests(unittest.TestCase):
    def test_review_outline_has_standard_sections_and_short_valid_themes(self):
        topic = "The impact of microplastic pollution on marine ecosystems"
        outline = build_outline("Review", topic, [
            "The impact of microplastic pollution on marine ecosystems",  # the topic itself
            "What are the effects of microplastics on fish?",           # a research question
            "Ingestion by marine fauna", "Results", "Introduction", "Ingestion by Marine Fauna",
            "Sources and transport pathways in coastal waters",
        ])
        self.assertEqual(outline[:5], ["Abstract", "Keywords", "Introduction", "Literature Search and Selection", "Background"])
        self.assertIn("Ingestion by marine fauna", outline)
        self.assertIn("Sources and transport pathways in coastal waters", outline)
        self.assertEqual(outline[-6:], ["Comparative Analysis", "Discussion", "Limitations",
                                        "Research Gaps and Future Directions", "Conclusion", "References"])
        self.assertNotIn("Results", outline)
        self.assertNotIn(topic, outline)
        self.assertEqual(len(outline), len({title.casefold() for title in outline}))

    def test_headings_and_domains_reject_questions_titles_and_long_text(self):
        self.assertEqual(clean_heading("2.1 Sampling methods"), "Sampling methods")
        self.assertEqual(clean_heading("How does social media affect adolescents?"), "")
        self.assertEqual(clean_heading("P1"), "")
        self.assertEqual(clean_heading("E2, P3"), "")
        self.assertEqual(clean_heading("This paper examines the role of retrieval in reducing hallucination"), "")
        self.assertEqual(valid_domain("Environmental Science", "Microplastic pollution in oceans"), "Environmental Science")
        self.assertEqual(valid_domain("Microplastic pollution in marine ecosystems", "Microplastic pollution in marine ecosystems"), "")
        self.assertEqual(section_role("Research Gaps and Future Directions"), "gaps")
        self.assertEqual(section_role("Literature Search and Selection"), "search_methods")
        self.assertEqual(section_role("Ingestion by marine fauna"), "theme")

    def test_search_methods_reports_recorded_facts_and_disclaims_systematic_protocol(self):
        project = {"approved": ["a", "b"], "keywords": ["microplastics", "marine fauna"], "candidates": [
            {"id": "a", "paperId": "pa", "providers": ["OpenAlex"], "date": "2021"},
            {"id": "b", "providers": ["Crossref"], "date": "2019"}]}
        text = search_methods_text(project, {"pa": {}})
        self.assertIn("Of 2 publications selected for review, 1 had full text", text)
        self.assertIn("not a systematic review", text)
        self.assertIn("microplastics", text)


class EvidenceFilterTests(unittest.TestCase):
    def test_reference_lists_without_heading_are_excluded_but_cited_prose_is_kept(self):
        self.assertTrue(looks_like_reference_list(REFERENCE_LIST))
        self.assertTrue(is_bibliography("4 Discussion", REFERENCE_LIST))
        self.assertFalse(looks_like_reference_list(PROSE))
        self.assertFalse(is_bibliography("Results", PROSE))

    def test_matrix_rejects_author_lists_affiliations_and_reference_entries(self):
        self.assertEqual(rejected("Smith, J. A., Brown, K. L., and Patel, R. (2021). Microplastics in coastal sediments."), "bibliography")
        self.assertEqual(rejected("Department of Marine Biology, University of Plymouth, Plymouth, United Kingdom."), "affiliation")
        self.assertIsNone(rejected("We collected 240 sediment samples from twelve coastal stations between 2018 and 2020."))
        population = "We collected 240 sediment samples from twelve coastal stations between 2018 and 2020."
        self.assertGreater(accept("population", population, "2 Methods"), 0)
        self.assertEqual(accept("metrics", "In conclusion, coastal pollution is an important problem for society.", "Conclusion"), 0)
        self.assertGreater(accept("metrics", "Model accuracy and F1 score were measured on the held-out test set.", "Evaluation"), 0)

    def test_matrix_extraction_reports_missing_fields_and_quotes_with_locators(self):
        passage = SimpleNamespace(text=PROSE, section="Results", page_number=5, chunk_index=3, content_hash="h")
        bibliography = SimpleNamespace(text=REFERENCE_LIST, section=None, page_number=9, chunk_index=8, content_hash="r")
        ingestion = SimpleNamespace(embeddings=SimpleNamespace(embed=lambda values: [[0.0]] * len(values)),
                                    vectors=SimpleNamespace(search=lambda *args, **kwargs: [bibliography, passage]))
        cells, failures = extract_paper(ingestion, "owner", {"_id": "paper"})
        self.assertEqual(failures, 0)
        self.assertIn("hallucination rate", cells["findings"]["quote"])
        self.assertEqual(cells["findings"]["page"], 5)
        self.assertNotIn("population", cells)  # no participants, dataset or sample is described
        for cell in cells.values():
            self.assertNotIn("Lewis, P.", cell["quote"])
        self.assertEqual(NOT_REPORTED, "Not reported")


class MatrixFieldPrecisionTests(unittest.TestCase):
    """Cases observed in a live RAG run whose cells were filed under the wrong field."""

    def test_sparse_model_selection_keeps_strong_section_matched_candidates(self):
        common = {"page": 2, "chunk_index": 1, "evidence_id": "paper:1:hash"}
        candidates = {
            "e1": {**common, "field_hint": "methods", "section": "Methods",
                   "quote": "We collected 240 sediment samples from coastal stations during the study."},
            "e2": {**common, "field_hint": "findings", "section": "Background",
                   "quote": "We found that plastic fragments were present in downstream river samples."},
            "e3": {**common, "field_hint": "contribution", "section": "Author Contributions",
                   "quote": "The authors contributed equally and approved the final published version."},
        }
        cells = assisted_cells(candidates, [])
        self.assertEqual(list(cells), ["methods"])
        self.assertEqual(cells["methods"]["page"], 2)
        self.assertEqual(list(assisted_cells(candidates, [{"column": "contribution", "extract_id": "e3"}])),
                         ["methods"])

    def test_explicit_absence_is_distinct_from_missing_retrieval(self):
        passage = SimpleNamespace(text="The sample size was not reported. The evaluation metrics were not applicable to this study.",
                                  section="Methodology", page_number=3, chunk_index=2, content_hash="test")
        ingestion = SimpleNamespace(embeddings=SimpleNamespace(embed=lambda values: [[0.0]] * len(values)),
                                    vectors=SimpleNamespace(search=lambda *args, **kwargs: [passage]))
        cells, failures = extract_paper(ingestion, "owner", {"_id": "paper"})
        self.assertEqual(failures, 0)
        self.assertEqual(cell_summary("sample_size", cells["sample_size"]),
                         "Not reported · “The sample size was not reported.” · p. 3")
        self.assertEqual(cell_summary("metrics", cells["metrics"]),
                         "Not applicable · “The evaluation metrics were not applicable to this study.” · p. 3")
        self.assertEqual(cell_summary("contribution", cells.get("contribution")), NOT_FOUND)

    def test_technique_limitations_and_output_inconsistency_are_not_study_fields(self):
        self.assertEqual(accept("limitations", "These errors arise from the limitations of soft attention, where attention becomes "
                                "diluted across positions as sequence length increases.", "Causes"), 0)
        self.assertEqual(accept("conflict", "These inconsistencies can lead to outputs that reflect conflicting viewpoints "
                                "or factual errors in the generated text.", "Background"), 0)
        self.assertEqual(accept("population", "Benchmarks such as PopQA and Head-to-Tail are constructed based on entity "
                                "popularity derived directly from Wikipedia.", "Benchmarks"), 0)
        self.assertEqual(accept("findings", "Therefore, subtle factual drifts are not distinguished, which limits diagnostic "
                                "granularity and reduces the benchmark value.", "Evaluation"), 0)

    def test_genuine_study_fields_are_still_accepted(self):
        self.assertGreater(accept("limitations", "A key limitation of this study is the small sample drawn from two "
                                  "universities in a single region.", "Limitations"), 0)
        self.assertGreater(accept("conflict", "In contrast to previous studies, the association between screen time and "
                                  "anxiety was not significant in older adolescents.", "Discussion"), 0)
        self.assertGreater(accept("findings", "Our results show that daily social media use above three hours was associated "
                                  "with higher depressive symptoms.", "Results"), 0)
        self.assertGreater(accept("population", "The sample of 1,204 adolescents was recruited from twelve public schools "
                                  "across the region.", "Methods"), 0)

    def test_chunk_boundary_fragments_are_rejected(self):
        self.assertEqual(rejected("both long-range and short-range dependencies, which potentially arise from the limitations "
                                  "of soft attention."), "fragment")


class MappingAndVerificationTests(unittest.TestCase):
    def project(self):
        return {"approved": ["s1"], "candidates": [{"id": "s1", "paperId": "p1", "title": "RAG study", "authors": "A. Author",
                                                     "date": "2022", "doi": "10.1/x"}],
                "sections": [{"id": "intro", "title": "Introduction", "body": ""},
                             {"id": "bg", "title": "Background", "body": "Author text stays."},
                             {"id": "refs", "title": "References", "body": ""}], "claims": []}

    def draft(self, *texts):
        evidence = [{"alias": "p1", "id": "p1:0:h", "source_id": "s1", "text": PROSE, "page": 5, "section": "Results",
                     "identity": "verified_published", "source_format": "pdf", "version": ["v"]}]
        return {"evidence": evidence, "claims": [{"claim_id": f"claim-{index}", "text": text, "passages": ["p1"],
                                                   "kind": "published_claim"} for index, text in enumerate(texts, 1)]}

    def test_generated_text_is_clean_mapped_deduplicated_and_never_overwrites_author_text(self):
        project = self.project()
        first = "Grounding the generator in retrieved passages lowered the hallucination rate from 21% to 9%."
        result = write_generated_section(project, "intro", self.draft(first, first + " ", "Retrieval quality remains a bottleneck."), "run")
        self.assertEqual(result["status"], "written")
        self.assertEqual(result["duplicates_removed"], 1)
        body = project["sections"][0]["body"]
        self.assertNotIn("[@source-", body)
        self.assertEqual({row["passageId"] for row in project["claims"]}, {"p1:0:h"})
        self.assertEqual(project["claims"][0]["status"], "Not checked")
        self.assertEqual(write_generated_section(project, "bg", self.draft("Other text."), "run")["status"], "author_content_preserved")
        self.assertEqual(project["sections"][1]["body"], "Author text stays.")
        self.assertEqual(len(pending_claims(project)), 2)

    def test_final_verification_removes_unsupported_sentences_and_references_use_kept_sources(self):
        project = self.project()
        write_generated_section(project, "intro", self.draft("Supported statement here.", "Unsupported statement here."), "run")
        supported, unsupported = project["claims"]
        removed = apply_verification(project, {supported["id"]: {"status": "Supported", "quote": "q"},
                                               unsupported["id"]: {"status": "Unsupported", "reason": "no_support"}}, "run")
        self.assertEqual([row["text"] for row in removed], ["Unsupported statement here."])
        self.assertEqual(project["sections"][0]["body"], "Supported statement here.")
        self.assertEqual(project["sections"][0]["generated"]["state"], "verified")
        summary = verification_summary(project, removed, "run")
        self.assertEqual(summary["status"], "complete")
        papers = {"p1": {"publication_identity": {"status": "verified_published", "title": "RAG study", "authors": ["A. Author"],
                                                   "year": 2022, "venue": "ACL", "doi": "10.1/x"}}}
        entries, unverified = build_references(project, papers)
        self.assertEqual((len(entries), unverified), (1, 0))
        self.assertEqual(entries[0]["text"], "A. Author (2022). RAG study. ACL. https://doi.org/10.1/x")
        self.assertEqual(write_references(project, papers, "run")["status"], "written")
        self.assertTrue(project["sections"][2]["body"].startswith("[1] A. Author (2022)."))

    def test_export_derives_in_text_citations_from_mappings_and_marks_unverified_drafts(self):
        project = {**self.project(), "title": "T", "topic": "T"}
        write_generated_section(project, "intro", self.draft("Grounding lowered the hallucination rate."), "run")
        self.assertEqual(verification_state(project), ("incomplete", 1))
        cited = with_claim_citations(project)
        self.assertIn("rate [@source-s1].", cited["sections"][0]["body"])
        papers = {"p1": {"publication_identity": {"status": "verified_published", "title": "RAG study", "doi": "10.1/x"}}}
        latex = manuscript_files(project, papers, "article")["manuscript.tex"].decode()
        self.assertIn(r"rate \cite{ref1}.", latex)
        self.assertIn("DRAFT", latex)
        clean = manuscript_files(project, papers, "article", citation_style="none")["manuscript.tex"].decode()
        self.assertIn("hallucination rate.", clean)
        self.assertIn(r"\nocite{*}", clean)

    def test_unknown_source_ids_drop_only_the_segment(self):
        evidence = [{"alias": "p1", "text": PROSE}]
        result = _validate_draft({"segments": [
            {"text": "Valid.", "evidence_ids": ["p1"], "kind": "published_claim"},
            {"text": "Invented.", "evidence_ids": ["p9"], "kind": "published_claim"}], "missing": []}, evidence, "intro")
        self.assertEqual([row["text"] for row in result["claims"]], ["Valid."])
        self.assertEqual(result["rejected_segments"], 1)
        with self.assertRaisesRegex(WritingProviderError, "unknown_citation"):
            _validate_draft({"segments": [{"text": "Invented.", "evidence_ids": ["p9"], "kind": "published_claim"}],
                             "missing": []}, evidence, "intro")


class OllamaBudgetTests(unittest.TestCase):
    def test_measured_byte_ratio_keeps_more_evidence_than_byte_counting(self):
        self.assertLess(estimate_tokens("x" * 3000), 3000)
        transport = OllamaRESTTransport(context_tokens=8192, output_tokens=1100)
        passages = [{"id": f"p{index}", "text": PROSE * 2} for index in range(8)]
        data = {"section": "Background", "passages": passages, "written_sections": [{"heading": "Intro", "summary": "s"}]}
        body, tokens, output = transport.prepare({
            "systemInstruction": {"parts": [{"text": "Use only the supplied evidence."}]},
            "contents": [{"parts": [{"text": json.dumps(data)}]}],
            "generationConfig": {"maxOutputTokens": 1100, "responseJsonSchema": {"type": "object"}},
        })
        packed = json.loads(body["messages"][-1]["content"])
        self.assertEqual(len(packed["passages"]), 8)
        self.assertIn("written_sections", packed)
        self.assertLessEqual(tokens + output, 8192)


if __name__ == "__main__":
    unittest.main()


class AssistedMatrixTests(unittest.TestCase):
    def test_guard_rejects_layout_debris_cited_work_and_keyword_only_metrics(self):
        from app.services.literature_matrix import guard
        self.assertFalse(guard("objective", "These inputs are Figure 1: An AI model MATERIALS AND METHODS This review was developed.", None))
        self.assertFalse(guard("methods", "A study by Mohanty used a CNN model trained on 54,000 leaf images to identify diseases.", None))
        self.assertFalse(guard("metrics", "The precision and efficiency of AI in weed management offer a sustainable alternative.", None))
        self.assertFalse(guard("metrics", "Unmanned aircraft systems for precision weed detection and management: prospects and challenges.", None))
        self.assertTrue(guard("metrics", "The model reached a correlation coefficient of .916 and an average error of 280 kg per hectare.", None))
        self.assertTrue(guard("limitations", "Limited digital literacy is another significant barrier; many farmers lack the skills to use apps.", None))
        self.assertFalse(guard("findings", "Earlier work showed that drones reduced spraying by 30 percent in rice fields.", "Related Work"))

    def test_model_choices_become_exact_guarded_quotes(self):
        from app.services.literature_matrix import assisted_cells
        candidates = {
            "e1": {"quote": "This review examines AI technologies used to detect crop diseases in field conditions.", "page": 1,
                   "section": "Abstract", "chunk_index": 0, "evidence_id": "p:0:h", "field_hint": "objective"},
            "e2": {"quote": "The precision and efficiency of AI in weed management offer a sustainable alternative.", "page": 3,
                   "section": "Body", "chunk_index": 4, "evidence_id": "p:4:h", "field_hint": "metrics"}}
        cells = assisted_cells(candidates, [{"column": "objective", "extract_id": "e1.1"}, {"column": "metrics", "extract_id": "e2.1"},
                                            {"column": "findings", "extract_id": "e9.1"}])
        self.assertEqual(list(cells), ["objective"])
        self.assertEqual(cells["objective"]["quote"], candidates["e1"]["quote"])
        self.assertEqual(cells["objective"]["page"], 1)
