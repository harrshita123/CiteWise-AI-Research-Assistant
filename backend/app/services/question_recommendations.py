"""PDF-grounded question recommendations without changing answer generation."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from threading import Lock
import re
import unicodedata
import time
from typing import Callable, Iterable

from pymongo.errors import PyMongoError
from requests import RequestException

from ..telemetry import event, stage
from ..paper_models import ChunkResponse
from ..providers.answers import AnswerRateLimitError, Evidence
from ..repositories.vectors import VectorRepository
from .pdf_processing import PdfTextUnavailable


@dataclass(frozen=True)
class RecommendedQuestion:
    id: str
    text: str
    recommendation_type: str
    source: ChunkResponse


class RecommendationIndexMissing(RuntimeError):
    """A ready paper has no readable records at its indexed positions."""


class QuestionRecommendationService:
    """Build small, verifiable suggestions from chunks already stored in ChromaDB.

    OpenRouter is optional: a provider can supply more specific candidates through
    ``recommend_questions``. Every candidate is still checked against PDF
    retrieval before it reaches the client.
    """

    _cache: OrderedDict[tuple, tuple[float, tuple[RecommendedQuestion, ...], bool, str]] = OrderedDict()
    _cache_lock = Lock()
    _generation_locks = [Lock() for _ in range(64)]
    _rules_version = 4  # 4: no fragment topics; contribution, metric, cost and equation questions
    _local_fallback_seconds = 60
    _cache_limit = 128
    _cache_seconds = 60 * 60

    def __init__(self, vectors: VectorRepository, embed: Callable[[list[str]], list[list[float]]], provider: object | None,
                 *, local_only: bool = False, load_original: Callable[[dict], list[ChunkResponse]] | None = None):
        self.vectors = vectors
        self.embed = embed
        self.provider = provider
        self.local_only = local_only
        self.load_original = load_original
        self.evidence_source = "index"
        self.provider_used = False
        self.used_local_fallback = False
        self.cache_hit = False
        self.rate_limited = False

    @staticmethod
    def _normalise(value: str) -> str:
        return " ".join(re.findall(r"[^\W_]+", value.casefold()))

    @classmethod
    def _different(cls, candidate: str, existing: Iterable[str]) -> bool:
        candidate_terms = VectorRepository._terms(candidate)
        if len(cls._normalise(candidate).split()) < 3:
            return False
        for item in existing:
            other_terms = VectorRepository._terms(item)
            if cls._normalise(candidate) == cls._normalise(item):
                return False
            union = candidate_terms | other_terms
            if union and len(candidate_terms & other_terms) / len(union) >= 0.8:
                return False
        return True

    @staticmethod
    def _question_type(question: str) -> str:
        lowered = question.casefold()
        if re.search(r"\b(?:method\w*|design\w*|participant\w*|sample\w*|data|procedure\w*)\b", lowered):
            return "methodology"
        if re.search(r"\b(?:limit\w*|caveat\w*|bias\w*|generaliz\w*)\b", lowered):
            return "limitations"
        if re.search(r"\b(?:result\w*|finding\w*|outcome\w*|effect\w*)\b", lowered):
            return "findings"
        return "paper"

    def _provider_candidates(self, mode: str, context: str, samples: list[ChunkResponse], limit: int) -> list[str]:
        recommend = getattr(self.provider, "recommend_questions", None)
        available = getattr(self.provider, "available", None)
        if not callable(recommend) or (callable(available) and not available()):
            raise RuntimeError("Question suggestions are temporarily unavailable.")
        evidence = [Evidence(f"c{item.chunk_index}", item.text[:1200]) for item in samples]
        self.provider_used = True
        result = recommend(mode, context[:3000], evidence, limit)
        return [item.strip() for item in result if isinstance(item, str)]

    def _supported(self, owner_id: str, paper_id: str, question: str) -> ChunkResponse | None:
        if not question.endswith("?") or len(question) < 12 or len(question) > 240:
            return None
        if re.search(r"\b(?:tell me more|anything else|what about it)\b", question, re.I):
            return None
        try:
            vector = self.embed([question])[0]
            result = self.vectors.search(owner_id, paper_id, vector, limit=1, question=question, candidate_limit=12)
        except Exception as exc:
            raise RuntimeError("Question suggestions could not be checked.") from exc
        if not result:
            return None
        terms = VectorRepository._terms(question) - {
            "author", "method", "design", "describe", "result", "report", "limit", "objective",
            "about", "present", "show", "discuss", "use", "used", "evidence", "target",
        }
        evidence_terms = VectorRepository._terms(result[0].text)
        numbers = re.findall(r"\d+(?:[.,]\d+)*", question)
        return result[0] if (len(terms & evidence_terms) >= max(2, (len(terms) + 1) // 2)
                             and all(re.search(rf"(?<!\d){re.escape(n)}(?!\d)", result[0].text)
                                     for n in numbers)) else None

    @staticmethod
    def _identifier(paper_id: str, kind: str, question: str) -> str:
        return "rq-" + sha256(f"{paper_id}\0{kind}\0{question.casefold()}".encode()).hexdigest()[:16]

    @staticmethod
    def _usable(source: ChunkResponse) -> bool:
        return (len(re.findall(r"[^\W\d_]+", source.text)) >= 6
                and not re.search(r"\b(?:references|bibliography|acknowledg\w*|reporting summary)\b",
                                  source.section or "", re.I)
                and len(re.findall(r"\b[A-Z][a-z-]+,\s+[A-Z]\.", source.text)) < 2)

    _CATEGORY_RULES = (
        ("objective", r"\b(?:(?:the )?aims? (?:of (?:this|the|our) (?:study|paper|review|work) )?(?:was|were|is|are) to|"
         r"objectives? (?:of (?:this|the|our) (?:study|paper|review|work) )?(?:was|were|is|are) to|"
         r"purpose of (?:this|the|our) (?:study|paper|review|work) (?:was|is) to|we (?:aimed|sought|set out) to)\b",
         "What was the main objective of the study?"),
        ("methodology", r"\b(?:randomi[sz]ed (?:controlled )?trials?|cluster[- ]randomi[sz]ed|cohort study|cross-sectional|"
         r"case-control|longitudinal (?:study|design)|semi-structured interviews|(?:survey|study|experimental|mixed-methods) design|"
         r"systematic review|meta-analysis|ablation stud(?:y|ies))\b",
         "What study design and methods did the authors use?"),
        ("participants", r"\b\d[\d,]*\s+(?:participants|patients|adults|children|adolescents|respondents|students|"
         r"subjects|individuals|households|volunteers)\b",
         "Who took part in the study, and how many participants were included?"),
        ("data", r"\b(?:trained|evaluated|tested|benchmarked) on (?:the |a |two |three |several )?[\w-]+(?: [\w-]+){0,3} "
         r"(?:datasets?|corpus|corpora|benchmarks?)\b",
         "Which datasets were used, and how was the approach evaluated?"),
        ("numerical", r"\(\s*95\s*%\s*(?:CI|confidence interval)|\bp\s*[<=]\s*0?\.\d|\b(?:odds|hazard|risk) ratio\b|"
         r"\beffect size\b",
         "What effect sizes and confidence intervals does the paper report for its main outcomes?"),
        ("metrics", r"\b(?:evaluation )?metrics?\b.{0,90}\b(?:accuracy|precision|recall|F1|BLEU|ROUGE|latency|throughput|"
         r"inference time|cost|correctness|conciseness|error rate|AUC)\b",
         "Which evaluation metrics does the paper use, and what do they measure?"),
        ("cost", r"\b(?:cost|latency|inference time|throughput|computational (?:cost|budget)|price|token(?:s)? generated)\b"
         r".{0,80}\b(?:accuracy|performance|quality|correctness|effectiveness)\b|\btrade-?offs?\b.{0,60}\b(?:cost|accuracy|latency)\b",
         "How does the paper weigh cost or speed against accuracy?"),
        ("limitations", r"\b(?:limitations? (?:of (?:this|the|our) (?:study|work|analysis) )?(?:is|was|were|are|include)|"
         r"(?:this|our) (?:study|work|analysis) has (?:several |some |a few )?limitations?|a (?:key |main |major )?limitation)\b",
         "What limitations do the authors acknowledge?"),
        ("future", r"\b(?:future (?:research|work|studies) (?:should|could|is needed|are needed|will)|"
         r"further (?:research|studies|work) (?:is|are) (?:needed|required|warranted))\b",
         "What future research do the authors recommend?"),
    )

    _TOPIC_OPENING = re.compile(
        r"^(?:this|that|these|those|such|its|their|his|her|our|there|here|after|before|during|when|while|although|"
        r"because|if|whether|how|why|what|which|who|for|in|on|at|by|of|with|from|to|as|than|both|each|all|some|"
        r"most|many|numerous|several|various|other|according|based|due|given|using|regarding|compared|relative|"
        r"versus|together|along|among|between|within|across|over|under|about|against|no|not|even|also|"
        r"moreover|furthermore|nevertheless|however|therefore|thus|hence|additionally|finally|first|second|third|"
        r"following|considering|submitted|published|received|revised|accepted|besides|but|almost|nearly|key|version|through|apart|since|despite|without|just|only|once|one|any|correct|latter|former|employees|abstract|corresponding|lations|estine|h|s)\b", re.I)
    # Finite verbs, modals, contractions and adverbs mark a clause fragment rather than a subject.
    _TOPIC_VERB = re.compile(
        r"\b(?:may|might|can|could|would|should|will|must|is|are|was|were|be|been|being|has|have|had|does|do|did|"
        r"include[sd]?|including|encompass(?:es|ed)?|suggest(?:s|ed)?|show(?:s|ed)?|indicate[sd]?|means|involves?|"
        r"requires?|provides?|leads?|allows?|enables?|makes?|takes?|gives?|remains?|seems?|appears?|becomes?|"
        r"helps?|contains?|consists?|depends?|refers?|focuses|employs?|highlights?|summari[sz]es|presents|"
        r"enhances?|offers?|identif(?:y|ies)|combines?|explains?|describes?|examines?|investigates?|discusses?|"
        r"reveals?|preceded|underscore|analy[sz]e|assist|arises|exhibits?|affects?|cannot|often|even|also|further|[a-z]{3,}ly)\b|n't\b|\b(?:we|us|our|that)\b", re.I)
    _OBJECTIVE_VERB = re.compile(
        r"^(?:[a-z]+(?:i[sz]e|ify)|change|raise|improve|increase|reduce|explore|identify|determine|compare|develop|"
        r"understand|describe|estimate|measure|establish|provide|investigate|analy[sz]e|test|assess|evaluate|"
        r"examine|review|address|propose|design|build|create|promote|support|uncover|present|achieve|combine|"
        r"unify|enable|apply|use|show|demonstrate|introduce|discuss|outline|bridge|fill|gain|obtain|learn|"
        r"predict|detect|classify|offer|help|make)\b", re.I)
    _GENERIC_TOPIC = re.compile(
        r"^(?:an? |the )?(?:\w+ )?(?:studies|study|research|work|literature|papers?|articles?|authors|researchers|"
        r"branch of research|trends|advantages|results|findings|issues)$", re.I)

    @classmethod
    def _clean_topic(cls, topic: str, kind: str) -> str | None:
        """Keep a short noun phrase a reader can ask about; refuse clause fragments, names and headings."""
        topic = unicodedata.normalize("NFKC", topic).strip(" ,.;:\u2022\u00b7-*\"'\u201c\u201d\u2018\u2019")
        words = topic.split()
        if (not words or len(words) > 10 or not re.match(r"[^\W\d_]", topic)
                or cls._TOPIC_OPENING.match(topic) or cls._TOPIC_VERB.search(topic) or cls._GENERIC_TOPIC.match(topic)
                or cls._OBJECTIVE_VERB.match(topic) or re.match(r"[a-z]+ing\b", topic) and len(words) > 1
                or topic.count("(") != topic.count(")")
                or re.search(r"\[\d|\w- \w|&|\bet al\b|\bstudy by\b|\b(?:table|figure|fig|section|equations?|eqs?|theorem|lemma|"
                             r"corollary|proposition|appendix|algorithm \d)\b", topic, re.I)
                or len(words) > 1 and re.fullmatch(r"[A-Za-z]+(?:ing|ed|able|ible)", words[0])
                or re.match(r"(?:another|other|additional|further|two|three|four|five|six|several|some|various|different)\b",
                            topic, re.I) and not re.search(r"[A-Z]{2,}|\w-\w|\d", " ".join(words[1:]))
                or re.match(r"(?:seconds?|minutes?|hours?|percent|points?|tokens?|ms|words?)\b", topic, re.I)
                or re.search(r"\b(?:capable of|able to|used to|in order to|according to)\b", topic, re.I)
                or re.search(r"\b(?:and|or|but|nor|of|with|for|by|to|in|on|at|the|a|an|such as|respect)$", topic, re.I)
                or re.search(r"\b\w$|-(?:based|driven|related|like|oriented)$", topic)
                or re.search(r"\bwith respect to\b|\bthe success of\b", topic, re.I)
                or any(len(word) >= 6 and word.isalpha() and word.isupper() for word in words)
                or sum(bool(re.fullmatch(r"[A-Z][a-z]{2,}", word)) for word in words) >= 3
                or re.fullmatch(r"[A-Z][a-z]+(?: (?:and|&) [A-Z][a-z]+)?", topic)):
            return None
        first, _, rest = topic.partition(" ")
        if first in {"A", "An", "The"} and rest:
            topic, (first, _, rest) = first.lower() + " " + rest, ("", "", "")
        if re.fullmatch(r"[A-Z][a-z]+", first) and not re.search(r"[A-Z]", rest[:1]):
            # A sentence-initial capital ("Pedometer interventions") reads as a fragment; acronyms keep their case.
            topic = first.lower() + (" " + rest if rest else "")
        return topic

    @staticmethod
    def _local_candidates(samples: list[ChunkResponse]):
        # Each template needs a specific subject or object taken from the same source clause.
        patterns = (
            ("objective", r"\b(?:aim(?:ed|s)? to|objective .{0,28}?(?:is|was) to|purpose .{0,28}?(?:is|was) to) (.+)",
             "What was the research objective concerning {topic}?"),
            ("methodology", r"\b(?:we|the (?:authors|study|team)) (?:used|trained|evaluated|measured|validated|tested|"
             r"enrolled|randomized|analysed|analyzed|sampled|interviewed|included|reviewed|surveyed) (.+)",
             "What role did {topic} play in the study?"),
            ("comparison", r"\b(?:we|the (?:authors|study|review)) (?:compared|contrast(?:ed|s)) (.+)",
             "How does the paper compare {topic}?"),
            ("theory", r"\b(?:we|the (?:authors|paper|model|framework)) (?:propose[sd]?|derive[sd]?|"
             r"introduce[sd]?|formalize[sd]?|assume[sd]?|define[sd]?) (.+)",
             "How does the paper describe {topic}?"),
            ("review", r"\b(?:the|this) (?:systematic review|review|meta-analysis) (?:synthesizes|summarizes|evaluates|examines)"
             r" (?:evidence (?:on|about) )?(.+)",
             "What does the review report about {topic}?"),
            ("limitations", r"\b(?:limitation|caveat|drawback) (?:is|was|includes?) (.+)",
             "What limitation does the paper identify concerning {topic}?"),
            ("findings", r"\b(?:we found|(?:the|this) study reports) that (.+)",
             "What does the paper report about {topic}?"),
            ("findings", r"\b(?P<metric>[A-Za-z][\w -]{4,65}?)\s+(?:was|were|is|reached|of)\s+\d[\d,.]*\s*(?:%|percent\b|seconds?\b|minutes?\b|points?\b)",
             "What value does the paper report for {topic}?"),
            ("findings", r"^(.+?)\s+(?:achieve[ds]?|improve[ds]?|reduce[ds]?|outperform\w*|"
             r"increase[ds]?|decrease[ds]?|predict\w*|produce[ds]?|yield(?:s|ed)?|reached|"
             r"showed|reported|estimated|remained|concluded)\s+\S",
             "What does the paper report about {topic}?"),
            ("conflict", r"\b(?:mixed|conflicting|contradictory|inconsistent) (?:results|findings|evidence) (?:on|for|about) (.+)",
             "What conflicting evidence does the paper describe about {topic}?"),
            ("findings", r"\b(?:results|findings) (?:show(?:ed)?|indicate[ds]?) (?:that )?(.+)",
             "What evidence does the paper report about {topic}?"),
            ("conclusion", r"\b(?:we conclude|our results suggest) that (.+)",
             "What conclusion does the paper draw about {topic}?"),
            ("methodology", r"\b(?:se utilizó|se utilizaron|se analizaron|el estudio evaluó) (.+)",
             "¿Cómo se estudió {topic} en el documento?"),
        )
        # A named contribution ("we propose CEBench, ..."): ask what it is and how it works.
        named = set()
        for source in samples:
            if not QuestionRecommendationService._usable(source):
                continue
            text = " ".join((source.text or "").split())
            for match in re.finditer(r"\b(?:[Ww]e|[Tt]his (?:paper|work|study)) (?:propose|present|introduce|develop)s?,?\s+(?:a |an |the )?"
                                     r"(?:(?:new|novel|refined|simple|open-source)\s+){0,2}(?:[\w-]+\s+){0,4}?(?:called |named )?"
                                     r"(?P<name>[A-Z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+|[A-Z][a-z]*[A-Z][A-Za-z0-9]*)\b", text):
                name = match["name"]
                if name not in named and len(named) < 2:
                    named.add(name)
                    yield f"What is {name}, and how does it work?", source, "method"
            for match in re.finditer(r"\b(?:Equation|Eq\.?)\s*\(?(\d+)\)?\s+(?:defines?|gives?|expresses?|measures?|computes?|"
                                     r"formali[sz]es?|quantifies?)\s+(?:the |a |an )?([a-z][\w -]{3,60}?)(?=[,.;]|\s+(?:as|by|for|in|of|when|where)\b)", text):
                yield f"How does Equation ({match[1]}) define the {match[2].strip()}?", source, "equation"
        # Research-category questions, each emitted only when a sentence states that kind of content outright.
        # They come first; topic-specific questions below add what they leave uncovered; none quotes a sentence fragment.
        emitted = set()
        for source in samples:
            if not QuestionRecommendationService._usable(source):
                continue
            text = " ".join((source.text or "").split())
            for kind, pattern, question in QuestionRecommendationService._CATEGORY_RULES:
                if kind not in emitted and re.search(pattern, text, re.I):
                    emitted.add(kind)
                    yield question, source, kind
        for source in samples:
            text = " ".join((source.text or "").split())
            if not QuestionRecommendationService._usable(source):
                continue
            for sentence in re.split(r"(?<=[.!?])\s+", text):
                if not 6 <= len(sentence.split()) or len(sentence) > 1200:
                    continue
                for kind, pattern, template in patterns:
                    match = re.search(pattern, sentence.rstrip(".?!"), re.I)
                    if not match:
                        continue
                    topic = re.split(r"[;:()]|,(?=\s)|\b(?:because|whereas|which)\b", match[1], 1)[0].strip(" ,.")
                    if kind == "objective":
                        topic = re.sub(r"^(?:study|investigate|evaluate|examine|assess|determine|test)\s+", "", topic, flags=re.I)
                    if kind == "findings" and re.search(r"\b(?:students|participants|respondents) reported\b", topic, re.I):
                        topic = re.split(r"\breported\b", topic, maxsplit=1, flags=re.I)[1].strip()
                    if kind == "findings":
                        topic = re.split(r"\b(?:produce[sd]?|help[sd]?|increase[sd]?|decrease[sd]?|reduce[sd]?)\b",
                                         topic, 1, flags=re.I)[0].strip()
                    if kind != "comparison":
                        topic = re.split(r"\b(?:was|were|has|have|showed|reported)\b", topic, 1)[0].strip(" ,.")
                    if kind == "objective":
                        break
                    topic = QuestionRecommendationService._clean_topic(topic, kind)
                    if topic is None:
                        continue
                    words = topic.split()
                    if (not words or len(words) > 14 or len(topic) > 100
                            or (len(words) == 1 and (kind != "findings" or len(topic) < 6))
                            or not re.search(r"[^\W\d_]", topic)
                            or re.fullmatch(r"(?:the |our )?(?:results|findings|authors|study|paper)(?: and (?:results|findings))?", topic, re.I)
                            or re.search(r"^(?:we|they|it|that|and|from|however)\b|\b(?:the|of|and|to|in)$", topic, re.I)):
                        continue
                    yield template.format(topic=topic), source, kind
                    break

    def _recommend(self, owner_id: str, paper_id: str, mode: str, samples: list[ChunkResponse],
                   context: str, previous_questions: list[str], limit: int) -> list[RecommendedQuestion]:
        samples = [source for source in samples if self._usable(source)]
        if not samples:
            event("recommendation_local_generation", outcome="skipped", reason="no_usable_evidence",
                  chunks_examined=0, candidate_count=0, grounded_count=0, exploratory_count=0)
            return []
        with stage("recommendation_local_generation") as metrics:
            local = self._local_questions(paper_id, samples, previous_questions, limit, metrics)
        if len(local) >= limit or self.local_only or self.evidence_source == "original_pdf":
            event("recommendations_local", mode=mode, recommendation_count=len(local),
                  reason="original_pdf_local_only" if self.evidence_source == "original_pdf" else "local_first")
            return local
        history = "\n".join(previous_questions[-10:])
        try:
            with stage("recommendation_model") as metrics:
                raw = self._provider_candidates(mode, f"{context}\nPreviously asked questions:\n{history}", samples, limit + 2)
                metrics["candidate_count"] = len(raw)
                if not raw:
                    raise ValueError("No candidates returned.")
        except (AnswerRateLimitError, RequestException, PyMongoError, RuntimeError, ValueError) as exc:
            if not local:
                raise
            self.used_local_fallback = True
            self.rate_limited = isinstance(exc, AnswerRateLimitError)
            event("recommendations_local", mode=mode, recommendation_count=len(local), error_type=type(exc).__name__)
            return local
        result: list[RecommendedQuestion] = []
        rejected = duplicates = 0
        seen = [*previous_questions, *(item.text for item in local)]
        for candidate in raw:
            candidate = " ".join(candidate.split())
            if not candidate.endswith("?"):
                candidate += "?"
            kind = self._question_type(candidate)
            if not self._different(candidate, seen):
                duplicates += 1
                continue
            source = self._supported(owner_id, paper_id, candidate)
            if source is None:
                rejected += 1
                continue
            result.append(RecommendedQuestion(self._identifier(paper_id, kind, candidate), candidate, "exploratory", source))
            seen.append(candidate)
            if len(result) == limit:
                break
        event("recommendation_validation", outcome="ok" if result else "rejected",
              rejected_count=rejected, duplicate_count=duplicates, exploratory_count=len(result))
        if not result:
            self.used_local_fallback = True
            if not local:
                raise ValueError("No usable recommendation candidates.")
        return (local + result)[:limit]

    @classmethod
    def _local_questions(cls, paper_id: str, samples: list[ChunkResponse],
                         previous_questions: list[str], limit: int, metrics: dict | None = None) -> list[RecommendedQuestion]:
        with stage("recommendation_topic_extraction") as extracted:
            candidates = list(cls._local_candidates(samples))
            extracted.update(chunks_examined=len(samples), candidate_count=len(candidates))
        seen = list(previous_questions)
        questions = []
        duplicates = 0
        # Prefer distinct categories before taking additional candidates of a category.
        kinds = set()
        ranked = []
        for item in candidates:
            ranked.append((item[2] in kinds, item))
            kinds.add(item[2])
        for _, (question, source, kind) in sorted(ranked, key=lambda row: row[0]):
            if not cls._different(question, seen):
                duplicates += 1
                continue
            questions.append(RecommendedQuestion(cls._identifier(paper_id, kind, question), question, kind, source))
            seen.append(question)
        event("recommendation_deduplication", outcome="ok", duplicate_count=duplicates)
        if metrics is not None:
            metrics.update(chunks_examined=len(samples), candidate_count=len(candidates), rejected_count=0,
                           duplicate_count=duplicates,
                           grounded_count=sum(item.recommendation_type != "exploratory" for item in questions[:limit]),
                           exploratory_count=sum(item.recommendation_type == "exploratory" for item in questions[:limit]))
        return questions[:limit]

    def local_suggestions(self, owner_id: str, paper_id: str, chunk_count: int,
                          previous_questions: list[str], limit: int) -> list[RecommendedQuestion]:
        if chunk_count <= 0:
            return []
        opening = self.vectors.preview(owner_id, paper_id, limit=6)
        samples = self.vectors.sample(owner_id, paper_id, chunk_count, 16)
        chunks = list({chunk.chunk_index: chunk for chunk in [*opening, *samples]}.values())
        return self._local_questions(paper_id, chunks, previous_questions, limit)

    def _samples(self, owner_id: str, paper_id: str, paper: dict) -> list[ChunkResponse]:
        count = int(paper.get("chunk_count") or 0)
        with stage("recommendation_evidence_retrieval") as metrics:
            opening = self.vectors.preview(owner_id, paper_id, limit=min(count, 6) if count else 6)
            spread = self.vectors.sample(owner_id, paper_id, count, 32)
            samples = list({chunk.chunk_index: chunk for chunk in [*opening, *spread]
                            if chunk.text and chunk.text.strip()}.values())
            metrics.update(indexed_chunk_count=count, retrieved_chunk_count=len(samples))
            if not samples:
                metrics["reason"] = "missing_index" if count and not opening and not spread else "no_usable_text"
                metrics["outcome"] = "empty"
            else:
                return samples
        if self.load_original and paper.get("_id") and paper.get("file_hash"):
            with stage("recommendation_original_pdf") as metrics:
                self.evidence_source = "original_pdf"
                try:
                    pages = self.load_original(paper)
                except PdfTextUnavailable:
                    metrics.update(outcome="empty", reason="original_pdf_has_no_readable_text")
                    return []
                metrics.update(retrieved_chunk_count=len(pages), evidence_source=self.evidence_source)
                return pages
        if count and not opening and not spread:
            event("recommendation_evidence_retrieval", outcome="failed", reason="missing_index")
            raise RecommendationIndexMissing()
        return []

    def _cached(self, owner_id, paper_id, paper, mode, context_key, generate):
        self.cache_hit = self.provider_used = self.used_local_fallback = self.rate_limited = False
        self.evidence_source = "index"
        version = (paper.get("file_hash"), paper.get("updated_at"), paper.get("embedding_model"),
                   paper.get("embedding_dimensions"), paper.get("chunk_count"))
        provider = None if self.local_only else self.provider
        key = (self.vectors, owner_id, paper_id, version, self._rules_version, self.local_only,
               id(provider), mode, context_key)
        with self._generation_locks[hash(key) % len(self._generation_locks)]:
            with stage("recommendation_cache") as metrics:
                with self._cache_lock:
                    cached = self._cache.get(key)
                    valid = (isinstance(cached, tuple) and len(cached) == 4
                             and isinstance(cached[0], (int, float)) and isinstance(cached[1], tuple)
                             and bool(cached[1]) and all(isinstance(item, RecommendedQuestion) for item in cached[1])
                             and isinstance(cached[2], bool) and cached[3] in ("index", "original_pdf"))
                    if valid and cached[0] > time.monotonic():
                        self._cache.move_to_end(key)
                        self.cache_hit = True
                        self.used_local_fallback = cached[2]
                        self.evidence_source = cached[3]
                        metrics["cache"] = "hit"
                        return list(cached[1])
                    self._cache.pop(key, None)
                metrics["cache"] = "miss"
                if cached is not None:
                    metrics["reason"] = "expired" if valid else "invalid_cache_entry"
            recommendations = generate()
            if recommendations and (not self.used_local_fallback or self.rate_limited):
                # A 429 may reuse the independently valid local subset briefly.
                # Invalid, empty, or malformed model results never enter the cache.
                ttl = self._local_fallback_seconds if self.rate_limited or self.evidence_source == "original_pdf" else self._cache_seconds
                with self._cache_lock:
                    self._cache[key] = (time.monotonic() + ttl, tuple(recommendations),
                                        self.used_local_fallback, self.evidence_source)
                    self._cache.move_to_end(key)
                    if len(self._cache) > self._cache_limit:
                        self._cache.popitem(last=False)
            return recommendations

    def starter(self, owner_id: str, paper_id: str, paper: dict) -> list[RecommendedQuestion]:
        return self._cached(owner_id, paper_id, paper, "starter", "", lambda: self._recommend(
            owner_id, paper_id, "starter", self._samples(owner_id, paper_id, paper), "", [], 4))

    def follow_up(self, owner_id: str, paper_id: str, question: str, answer: str,
                  sources: list[dict], previous_questions: list[str], paper: dict | None = None) -> list[RecommendedQuestion]:
        samples = [ChunkResponse(**{key: item[key] for key in ("chunk_index", "page_number", "text", "content_hash")})
                   for item in sources if all(key in item for key in ("chunk_index", "page_number", "text", "content_hash"))]
        context = f"User question: {question}\nAnswer: {answer}"
        if paper is None:
            return self._recommend(owner_id, paper_id, "follow_up", samples, context, previous_questions, 3)
        context_key = sha256(repr((question, answer, previous_questions,
                                   [item.content_hash for item in samples])).encode()).hexdigest()

        def generate():
            indexed = self._samples(owner_id, paper_id, paper)
            available = {item.content_hash: item for item in indexed}
            focused = [available[item.content_hash] for item in samples if item.content_hash in available]
            combined = list({item.chunk_index: item for item in [*focused, *indexed]}.values())
            return self._recommend(owner_id, paper_id, "follow_up", combined, context, previous_questions, 3)

        return self._cached(owner_id, paper_id, paper, "follow_up", context_key, generate)

    def alternatives(self, owner_id: str, paper_id: str, question: str, paper: dict,
                     previous_questions: list[str]) -> list[RecommendedQuestion]:
        context_key = sha256(repr((question, previous_questions)).encode()).hexdigest()
        return self._cached(owner_id, paper_id, paper, "alternative", context_key, lambda: self._recommend(
            owner_id, paper_id, "alternative", self._samples(owner_id, paper_id, paper),
            f"The user asked an unsupported question: {question}", previous_questions + [question], 3))
