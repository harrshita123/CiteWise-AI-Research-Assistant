import { Component, FormEvent, type ComponentProps, type ReactNode, useEffect, useRef, useState } from "react";
import { Link, Navigate, useOutletContext, useSearchParams } from "react-router-dom";
import { AuthApiError, getCurrentUser, SignedInUser } from "../services/authApi";
import { getPaper, listPapers, paperFileUrl, Paper } from "../services/papersApi";
import WorkspaceIcon from "../components/WorkspaceIcon";
import { alternativeQuestions, answerGenerationAvailable, askPaper, AskResult, followUpQuestions, getConversation, listConversations, RecommendationRequestError, RecommendationResult, RecommendedQuestion, ResearchApiError, RetrievedPassage, SavedMessage, saveAnswerFeedback, searchPaper, starterQuestions, retryVerification } from "../services/researchApi";
import { evidenceText } from "../utils/evidenceOutcome";
import { matchesAnswerRequest } from "../utils/answerRequest";
import { deadlineFromRetry, formatRetryDuration, remainingSeconds } from "../utils/providerCooldown";
import CitedAnswer from "../components/CitedAnswer";
import type { ConversationState } from "../components/WorkspaceLayout";
import { recommendationView, researchQuestionMode, shareRecommendationRequest, validRecommendationResponse } from "../utils/recommendations";

class RecommendationRenderBoundary extends Component<
  { requestId?: string; operationId?: string | null; children: ReactNode }, { failed: boolean }
> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidCatch() {
    console.error("[FRONTEND RENDER] Recommendations failed", {
      request_id: this.props.requestId, operation_id: this.props.operationId,
    });
  }
  render() {
    return this.state.failed
      ? <p role="alert">Suggestions could not be displayed. You can still enter a question.</p>
      : this.props.children;
  }
}

function RevealedAnswer({ animate, text, ...citationProps }: ComponentProps<typeof CitedAnswer> & { animate: boolean }) {
  const [shown, setShown] = useState(0);
  useEffect(() => {
    if (!animate || window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      setShown(text.length);
      return;
    }
    const started = performance.now();
    const duration = Math.min(1200, Math.max(300, text.length * 2));
    const timer = window.setInterval(() => {
      const elapsed = performance.now() - started;
      setShown(Math.min(text.length, Math.ceil(text.length * elapsed / duration)));
      if (elapsed >= duration) window.clearInterval(timer);
    }, 32);
    return () => window.clearInterval(timer);
  }, [animate, text]);
  return <p aria-busy={animate && shown < text.length}>
    <CitedAnswer {...citationProps} text={animate && shown < text.length ? text.slice(0, shown).replace(/\[(?:[pe]\d*)?$/, "") : text} />
  </p>;
}

function highlightedSource(text: string, excerpt: string) {
  const start = excerpt ? text.indexOf(excerpt) : -1;
  if (start < 0) return text;
  return <>{text.slice(0, start)}<mark className="source-highlight">{excerpt}</mark>{text.slice(start + excerpt.length)}</>;
}

type ResearchDraft = {
  paperId: string;
  result: { paperId: string; passages: RetrievedPassage[] } | null;
  answerResult: AskResult | null;
  conversationId?: string | null;
  messages?: SavedMessage[];
};

const pendingQuestionKey = (userId: string) => `citewise-pending-question:${userId}`;

function readResearchDraft(userId: string, paperId?: string): ResearchDraft | null {
  try {
    const saved = sessionStorage.getItem(`citewise-research:${userId}${paperId ? `:${paperId}` : ""}`);
    return saved ? JSON.parse(saved) as ResearchDraft : null;
  } catch {
    return null;
  }
}

function saveResearchDraft(userId: string, draft: ResearchDraft) {
  try {
    sessionStorage.setItem(`citewise-research:${userId}:${draft.paperId}`, JSON.stringify(draft));
    sessionStorage.setItem(`citewise-research:${userId}`, JSON.stringify({ paperId: draft.paperId }));
  } catch {
    // Research still works when browser storage is unavailable.
  }
}

export default function ResearchPage() {
  const [params, setParams] = useSearchParams();
  const { conversations, refreshConversations, demoMode } = useOutletContext<ConversationState>();
  const recording = import.meta.env.MODE === "recording";
  const [user, setUser] = useState<SignedInUser | null>(null);
  const [papers, setPapers] = useState<Paper[]>([]);
  const [paperId, setPaperId] = useState(params.get("paper") ?? "");
  const [question, setQuestion] = useState("");
  const [result, setResult] = useState<{ paperId: string; passages: RetrievedPassage[] } | null>(null);
  const [answerResult, setAnswerResult] = useState<AskResult | null>(null);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [messages, setMessages] = useState<SavedMessage[]>([]);
  const [revealing, setRevealing] = useState<string>();
  const [canAnswer, setCanAnswer] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [pendingQuestion, setPendingQuestion] = useState<string | null>(null);
  const [failedQuestion, setFailedQuestion] = useState<{
    text: string; mode: "ask" | "search"; paperId: string; conversationId: string | null;
    retrieved?: ResearchApiError["retrieved"];
    rateLimitMessage?: string;
  } | null>(null);
  const [expired, setExpired] = useState(false);
  const [error, setError] = useState("");
  const [retryUntil, setRetryUntil] = useState(0);
  const [retryRemaining, setRetryRemaining] = useState(0);
  const [feedbackError, setFeedbackError] = useState("");
  const [feedbackBusy, setFeedbackBusy] = useState<string | null>(null);
  const [feedbackReasons, setFeedbackReasons] = useState<Record<string, "wrong_page" | "unsupported_answer" | "other">>({});
  const [recommendations, setRecommendations] = useState<RecommendedQuestion[]>([]);
  const [expandedSuggestions, setExpandedSuggestions] = useState(false);
  const [recommendationLabel, setRecommendationLabel] = useState("Suggested questions");
  const [recommendationsLoading, setRecommendationsLoading] = useState(false);
  const [recommendationError, setRecommendationError] = useState(false);
  const [suggestionLimitMessage, setSuggestionLimitMessage] = useState("");
  const [recommendationAttempt, setRecommendationAttempt] = useState({ id: 0, remote: false });
  const [suggestionRun, setSuggestionRun] = useState<RecommendationResult | null>(null);
  const suggestionRequests = useRef(new Map<string, Promise<RecommendationResult>>());
  const remoteSuggestionScope = useRef<string | null>(null);
  const [suggestionDeadline, setSuggestionDeadline] = useState(0);
  const [suggestionRemaining, setSuggestionRemaining] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const transcriptRef = useRef<HTMLDivElement>(null);
  const retryScrollRef = useRef<number | null>(null);
  const openedFromRouteRef = useRef<string | null>(null);
  const questionRef = useRef<HTMLTextAreaElement>(null);
  const paperSelectRef = useRef<HTMLSelectElement>(null);
  const activeRequestRef = useRef<string | null>(null);
  const contextVersionRef = useRef(0);
  const capabilityVersionRef = useRef(0);
  const recommendationVersionRef = useRef(0);
  const suggestionRetryRef = useRef(false);

  function invalidateRequest() {
    retryScrollRef.current = null;
    contextVersionRef.current += 1;
    recommendationVersionRef.current += 1;
    suggestionRetryRef.current = false;
    setRecommendationAttempt({ id: 0, remote: false });
    setRecommendations([]);
    setSuggestionRun(null);
    setRecommendationsLoading(false);
    setRecommendationError(false);
    setSuggestionLimitMessage("");
    setFailedQuestion(null);
    activeRequestRef.current = null;
    setPendingQuestion(null);
    setBusy(false);
  }

  useEffect(() => {
    let active = true;
    const refreshCapability = () => {
      const version = ++capabilityVersionRef.current;
      void answerGenerationAvailable().then((capability) => {
        if (!active || version !== capabilityVersionRef.current) return;
        setCanAnswer(capability.available);
        const deadline = deadlineFromRetry(capability.retryAfterSeconds);
        setRetryUntil(deadline);
        setRetryRemaining(remainingSeconds(deadline));
      }).catch(() => { /* Passage search remains available if capabilities cannot load. */ });
    };
    refreshCapability();
    window.addEventListener("focus", refreshCapability);
    Promise.all([getCurrentUser(), listPapers(0, 100, "ready"),
      recording && !params.get("conversation") ? listConversations().catch(() => []) : []]).then(
      ([currentUser, readyPapers, savedConversations]) => {
        if (!active) return;
        setUser(currentUser);
        setPapers(readyPapers);
        const previousSelection = readResearchDraft(currentUser.id);
        const requestedPaper = params.get("paper");
        const selectedPaper = [requestedPaper, previousSelection?.paperId].find((id) =>
          id && readyPapers.some((paper) => paper.id === id)) ?? "";
        const draft = readResearchDraft(currentUser.id, selectedPaper)
          ?? (previousSelection?.paperId === selectedPaper ? previousSelection : null);
        setPaperId(selectedPaper);
        try {
          setQuestion(sessionStorage.getItem(pendingQuestionKey(currentUser.id)) ?? "");
          sessionStorage.removeItem(pendingQuestionKey(currentUser.id));
        } catch { setQuestion(""); }
        if (!params.get("conversation")) {
          const saved = savedConversations.filter(row => row.paper_id === selectedPaper)
            .sort((a, b) => b.updated_at.localeCompare(a.updated_at))[0];
          if (saved) setParams({ conversation: saved.id }, { replace: true });
          else if (draft) setResult(draft.result?.paperId === selectedPaper ? draft.result : null);
        }
        setLoading(false);
      },
      (caught: unknown) => {
        if (!active) return;
        if (caught instanceof AuthApiError && caught.status === 401) setExpired(true);
        else setError(caught instanceof Error ? caught.message : "Research could not be loaded.");
        setLoading(false);
      },
    );
    return () => { active = false; window.removeEventListener("focus", refreshCapability); };
  }, [attempt]);

  useEffect(() => {
    if (!user || loading) return;
    if (paperId) saveResearchDraft(user.id, { paperId, result, answerResult, conversationId, messages });
  }, [user, loading, paperId, result, answerResult, conversationId, messages]);

  useEffect(() => {
    const transcript = transcriptRef.current;
    if (!transcript) return;
    const latest = transcript.querySelector(pendingQuestion ? ".research-pending" : ".research-message:last-child");
    const top = latest ? transcript.scrollTop + latest.getBoundingClientRect().top - transcript.getBoundingClientRect().top - 8 : transcript.scrollHeight;
    transcript.scrollTop = retryScrollRef.current ?? top;
  }, [messages.length, conversationId, result, pendingQuestion]);

  useEffect(() => {
    const field = questionRef.current;
    if (!field) return;
    field.style.height = "auto";
    field.style.height = `${Math.min(field.scrollHeight, 180)}px`;
  }, [question]);

  useEffect(() => {
    if (!retryUntil) return;
    const update = () => setRetryRemaining(remainingSeconds(retryUntil));
    update();
    const timer = window.setInterval(update, 1000);
    return () => window.clearInterval(timer);
  }, [retryUntil]);

  useEffect(() => {
    const update = () => setSuggestionRemaining(remainingSeconds(suggestionDeadline));
    update();
    if (!suggestionDeadline) return;
    const timer = window.setInterval(update, 1000);
    return () => window.clearInterval(timer);
  }, [suggestionDeadline]);

  const requestedConversation = params.get("conversation");
  const latestSuggestionMessage = messages.at(-1);
  const suggestionMessageId = latestSuggestionMessage?.id;
  const suggestionQuestion = latestSuggestionMessage?.question;
  const suggestionUnavailable = latestSuggestionMessage?.verification_status === "unavailable";
  const suggestionSupported = latestSuggestionMessage?.status === "answered" ||
    !!latestSuggestionMessage?.claims?.some((claim) =>
      claim.section === "pdf" && claim.status === "supported" && claim.supporting.length > 0);
  const suggestionScope = JSON.stringify([user?.id, paperId, conversationId, suggestionMessageId,
    papers.find(paper => paper.id === paperId)?.publication_identity?.checked_at ?? null]);

  useEffect(() => {
    if (loading || !paperId || (requestedConversation && requestedConversation !== conversationId)
        || (conversationId && (!suggestionMessageId || suggestionUnavailable))) {
      setRecommendations([]);
      setSuggestionRun(null);
      setRecommendationsLoading(false);
      return;
    }
    let active = true;
    const version = ++recommendationVersionRef.current;
    const remote = recommendationAttempt.remote && remoteSuggestionScope.current === suggestionScope && !demoMode;
    setRecommendations([]);
    setExpandedSuggestions(false);
    setSuggestionRun(null);
    setRecommendationError(false);
    setSuggestionLimitMessage("");
    setRecommendationLabel(!conversationId ? "Suggested questions"
      : suggestionSupported ? "Suggested follow-up questions" : recording ? "Other prepared questions" : "Questions this paper may answer");
    setRecommendationsLoading(true);
    const request = shareRecommendationRequest(suggestionRequests.current,
      JSON.stringify([suggestionScope, suggestionSupported, recommendationAttempt.id, remote]), async () => {
        const cacheKey = `citewise-suggestions-v1:${suggestionScope}`;
        if (recommendationAttempt.id === 0 && suggestionMessageId) {
          try {
            const cached = JSON.parse(sessionStorage.getItem(cacheKey) ?? "null");
            if (validRecommendationResponse(cached)) return cached as RecommendationResult;
          } catch { /* Ask for local suggestions when browser storage is unavailable. */ }
        }
        const requestId = crypto.randomUUID();
        const suggestions = !conversationId ? await starterQuestions(paperId, requestId, remote)
          : suggestionSupported && suggestionMessageId ? await followUpQuestions(conversationId, suggestionMessageId, requestId, remote)
          : await alternativeQuestions(paperId, suggestionQuestion ?? "", conversationId, requestId, remote);
        if (suggestionMessageId) {
          try { sessionStorage.setItem(cacheKey, JSON.stringify(suggestions)); } catch { /* Suggestions still render. */ }
        }
        return suggestions;
      });
    void request.then((response) => {
      if (!active || version !== recommendationVersionRef.current) return;
      const seen = new Set<string>();
      setRecommendations(response.recommendations.filter(item => {
        const text = item.text.normalize("NFKC").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
        if (seen.has(text)) return false;
        seen.add(text);
        return true;
      }));
      setSuggestionRun(response);
      console.info("[FRONTEND STATE] Recommendations received", {
        request_id: response.requestId, operation_id: response.operationId,
        state: response.status, count: response.recommendations.length,
      });
    }).catch((caught: unknown) => {
      if (!active || version !== recommendationVersionRef.current) return;
      setRecommendationError(true);
      setSuggestionLimitMessage(caught instanceof Error ? caught.message : "Suggestions are temporarily unavailable.");
      const failure = caught instanceof RecommendationRequestError ? caught : null;
      const apiError = failure?.cause instanceof ResearchApiError ? failure.cause : null;
      if (apiError?.retryAfterSeconds) {
        setSuggestionDeadline(deadlineFromRetry(apiError.retryAfterSeconds));
      }
      console.warn("[FRONTEND STATE] Recommendations failed", {
        request_id: failure?.requestId, operation_id: failure?.operationId, status: apiError?.status,
      });
    }).finally(() => {
      if (active && version === recommendationVersionRef.current) {
        suggestionRetryRef.current = false;
        setRecommendationsLoading(false);
      }
    });
    return () => { active = false; suggestionRetryRef.current = false; };
  }, [loading, paperId, conversationId, suggestionScope, requestedConversation, suggestionMessageId,
    suggestionQuestion, suggestionUnavailable, suggestionSupported, recommendationAttempt, demoMode]);

  useEffect(() => {
    if (suggestionRun && !busy) {
      console.info("[FRONTEND RENDER] Recommendations rendered", {
        request_id: suggestionRun.requestId, operation_id: suggestionRun.operationId,
        state: recommendations.length ? "questions" : "insufficient_evidence", count: recommendations.length,
      });
    }
  }, [suggestionRun, busy, recommendations.length]);

  useEffect(() => {
    if (loading) return;
    const targetId = params.get("conversation");
    if (!targetId) {
      if (openedFromRouteRef.current) {
        setConversationId(null); setMessages([]); setAnswerResult(null); setResult(null);
        setQuestion(""); setError("");
      }
      openedFromRouteRef.current = null;
      return;
    }
    if (targetId === openedFromRouteRef.current) return;
    openedFromRouteRef.current = targetId;
    invalidateRequest();
    setConversationId(null); setMessages([]); setAnswerResult(null); setResult(null);
    setQuestion(""); setError("");
    void openSaved(targetId);
  }, [loading, params]);

  function selectPaper(nextPaperId: string) {
    if (nextPaperId === paperId) return;
    openedFromRouteRef.current = null;
    const saved = recording && conversations.filter(row => row.paper_id === nextPaperId)
      .sort((a, b) => b.updated_at.localeCompare(a.updated_at))[0];
    setParams(saved ? { conversation: saved.id } : nextPaperId ? { paper: nextPaperId } : {}, { replace: true });
    retryScrollRef.current = null;
    invalidateRequest();
    if (user && paperId) saveResearchDraft(user.id, { paperId, result, answerResult, conversationId, messages });
    const draft = user ? readResearchDraft(user.id, nextPaperId) : null;
    setPaperId(nextPaperId);
    setQuestion("");
    setResult(draft?.result?.paperId === nextPaperId ? draft.result : null);
    setAnswerResult(null);
    setConversationId(null);
    setMessages([]);
    setRecommendations([]);
    setError("");
  }

  async function submit(mode: "search" | "ask", questionText = question, preserveScroll = false) {
    if (!paperId || !questionText.trim() || activeRequestRef.current || (mode === "ask" && retryUntil > Date.now())) return;
    retryScrollRef.current = preserveScroll ? transcriptRef.current?.scrollTop ?? null : null;
    const askedQuestion = questionText.trim();
    const selectedPaperId = paperId;
    const selectedConversationId = conversationId;
    const replyToMessageId = messages.at(-1)?.id;
    const requestId = crypto.randomUUID();
    const contextVersion = contextVersionRef.current;
    activeRequestRef.current = requestId;
    ++recommendationVersionRef.current;
    setRecommendations([]);
    setRecommendationsLoading(false);
    setRecommendationError(false);
    setBusy(true);
    setFailedQuestion(null);
    if (mode === "ask") { setPendingQuestion(askedQuestion); setQuestion(""); }
    setError("");
    setResult(null);
    setAnswerResult(null);
    try {
      if (mode === "ask") {
        const answer = await askPaper(selectedPaperId, askedQuestion, selectedConversationId ?? undefined,
          requestId, replyToMessageId);
        if (activeRequestRef.current !== requestId || contextVersionRef.current !== contextVersion) return;
        if (!matchesAnswerRequest(answer, { requestId, paperId: selectedPaperId,
          question: askedQuestion, conversationId: selectedConversationId, contextVersion },
          activeRequestRef.current, contextVersionRef.current)) {
          throw new Error("The answer did not match this question. Please try again.");
        }
        capabilityVersionRef.current += 1;
        const deadline = deadlineFromRetry(answer.retry_after_seconds ?? 0);
        setRetryUntil(deadline);
        setRetryRemaining(remainingSeconds(deadline));
        setAnswerResult(answer);
        setConversationId(answer.conversation_id);
        if (answer.conversation_id) {
          openedFromRouteRef.current = answer.conversation_id;
          setParams({ conversation: answer.conversation_id }, { replace: true });
        }
        const messageId = answer.message_id ?? crypto.randomUUID();
        if (recording) setRevealing(messageId);
        setMessages((current) => [...current, {
          id: messageId, question: askedQuestion, status: answer.status,
          answer: answer.answer, sources: answer.sources, external_sources: answer.external_sources,
          assessment: answer.assessment, claims: answer.claims, verification_status: answer.verification_status,
          answer_state: answer.answer_state,
          retry_after_seconds: answer.retry_after_seconds, created_at: new Date().toISOString(),
        }]);
        void refreshConversations().catch(() => {});
      } else {
        const passages = await searchPaper(selectedPaperId, askedQuestion);
        if (activeRequestRef.current !== requestId || contextVersionRef.current !== contextVersion) return;
        setResult({ paperId: selectedPaperId, passages });
        setQuestion("");
      }
    } catch (caught) {
      if (activeRequestRef.current !== requestId || contextVersionRef.current !== contextVersion) return;
      const verificationFailure = caught instanceof ResearchApiError && caught.message.includes("claim verification is temporarily unavailable");
      const retryable = !(caught instanceof ResearchApiError) || [429, 500, 502, 503, 504].includes(caught.status);
      if (retryable && !verificationFailure) {
        const retrieved = caught instanceof ResearchApiError && caught.retrieved?.paperId === selectedPaperId
          ? caught.retrieved : null;
        setFailedQuestion({ text: askedQuestion, mode, paperId: selectedPaperId, conversationId: selectedConversationId,
          retrieved, rateLimitMessage: caught instanceof ResearchApiError && caught.status === 429 ? caught.message : undefined });
        setQuestion("");
      } else {
        setQuestion(askedQuestion);
      }
      if (caught instanceof ResearchApiError && caught.status === 401) {
        try { if (user) sessionStorage.setItem(pendingQuestionKey(user.id), askedQuestion); } catch { /* Storage is optional. */ }
        setExpired(true);
      }
      if (caught instanceof ResearchApiError && caught.status === 429 && caught.retryAfterSeconds) {
        ++capabilityVersionRef.current;
        const deadline = deadlineFromRetry(caught.retryAfterSeconds);
        setRetryUntil((current) => Math.max(current, deadline));
      }
      setError(retryable && !verificationFailure ? "The request failed. Please try again." : caught instanceof Error ? caught.message : "Research could not finish.");
    } finally {
      if (activeRequestRef.current === requestId) {
        activeRequestRef.current = null;
        setPendingQuestion(null);
        setBusy(false);
      }
    }
  }

  async function verifyAgain(message: SavedMessage) {
    if (!conversationId || busy || activeRequestRef.current || retryUntil > Date.now()) return;
    const version = contextVersionRef.current;
    const conversation = conversationId;
    const requestId = crypto.randomUUID();
    activeRequestRef.current = requestId;
    setBusy(true);
    setError("");
    try {
      const verified = await retryVerification(conversation, message.id);
      if (activeRequestRef.current !== requestId || contextVersionRef.current !== version) return;
      setMessages((current) => current.map((item) => item.id === message.id ? verified : item));
    } catch (caught) {
      if (activeRequestRef.current !== requestId || contextVersionRef.current !== version) return;
      if (caught instanceof ResearchApiError && caught.status === 429 && caught.retryAfterSeconds) {
        setRetryUntil(deadlineFromRetry(caught.retryAfterSeconds));
      }
      setError(caught instanceof ResearchApiError ? caught.message : "Claim verification is temporarily unavailable.");
    } finally {
      if (activeRequestRef.current === requestId) { activeRequestRef.current = null; setBusy(false); }
    }
  }

  async function openSaved(conversationId: string) {
    const contextVersion = ++contextVersionRef.current;
    setBusy(true);
    setError("");
    try {
      const saved = await getConversation(conversationId);
      if (contextVersionRef.current !== contextVersion) return;
      const latest = saved.messages.at(-1);
      if (!papers.some((paper) => paper.id === saved.paper_id)) {
        const detail = await getPaper(saved.paper_id).catch(() => null);
        if (contextVersionRef.current !== contextVersion) return;
        if (!detail || detail.paper.status !== "ready") {
          setError("This conversation's paper is no longer available.");
          return;
        }
        setPapers((items) => [...items, detail.paper]);
      }
      if (saved.paper_id !== paperId) {
        if (user && paperId) saveResearchDraft(user.id, { paperId, result, answerResult, conversationId, messages });
        setPaperId(saved.paper_id);
      }
      setConversationId(saved.id);
      setMessages(saved.messages);
      setQuestion("");
      setResult(null);
      setAnswerResult(latest ? { paper_id: saved.paper_id, conversation_id: saved.id, message_id: latest.id,
        status: latest.status, answer: latest.answer, sources: latest.sources,
        external_sources: latest.external_sources } : null);
    } catch (caught) {
      if (contextVersionRef.current !== contextVersion) return;
      setConversationId(null); setMessages([]); setAnswerResult(null); setResult(null); setQuestion("");
      setError(caught instanceof Error ? caught.message : "Saved answer could not be opened.");
    } finally {
      if (contextVersionRef.current === contextVersion) setBusy(false);
    }
  }

  async function rateAnswer(message: SavedMessage, rating: "helpful" | "incorrect", reason: "wrong_page" | "unsupported_answer" | "other" | null = null) {
    if (!conversationId) return;
    setFeedbackBusy(message.id);
    setFeedbackError("");
    try {
      const feedback = await saveAnswerFeedback(conversationId, message.id, { rating, reason });
      setMessages((current) => current.map((item) => item.id === message.id ? { ...item, feedback } : item));
    } catch (caught) {
      setFeedbackError(caught instanceof Error ? caught.message : "Feedback could not be saved.");
    } finally {
      setFeedbackBusy(null);
    }
  }

  if (expired) return <Navigate to="/login?next=/research" replace />;
  if (loading) return <main className="session-check" role="status">Loading research...</main>;
  if (!user) return <main className="session-check"><p>{error}</p><button className="primary-button" onClick={() => { setLoading(true); setAttempt((value) => value + 1); }}>Try again</button></main>;

  const suggestionView = recommendationView({ loading: recommendationsLoading, error: recommendationError, count: recommendations.length, settled: suggestionRun !== null });
  const waitingForProvider = Boolean(failedQuestion?.retrieved);
  const demoSample = papers.find((paper) => paper.id === paperId)?.publication_identity?.demo_sample === true;
  const submitMode = researchQuestionMode({ demoMode, demoSample, canAnswer, retryRemaining });
  const visiblePassages = failedQuestion?.retrieved ?? result;
  const conversationActive = Boolean(conversationId || requestedConversation || messages.length || pendingQuestion || failedQuestion || answerResult || result);
  const paper = papers.find(item => item.id === paperId);

  const initialSuggestionLimit = 4;
  const suggestionLimit = conversationActive ? 3 : initialSuggestionLimit;
  const suggestionPanel = paperId && !busy && !failedQuestion && suggestionView !== "hidden" &&
    (!recording || recommendations.length > 0 || suggestionView === "error") && <section className="question-recommendations" aria-live="polite">
    <div><h2>{demoMode ? "Suggested research questions" : recommendationLabel}</h2>{recommendationsLoading && <span>Finding useful questions…</span>}</div>
    {demoMode && !demoSample && recommendations.length > 0 &&
      <small>Choose a question to find supporting passages in this PDF.</small>}
    {suggestionView === "empty" && <small role="status">There isn’t enough usable PDF evidence for a grounded suggestion. You can still enter a question.</small>}
    {suggestionRun?.evidence_source === "original_pdf" && recommendations.length > 0 &&
      <small>The search index is unavailable for this PDF. These suggestions open the supporting pages in the original.</small>}
    {!demoMode && !recording && canAnswer && suggestionView === "empty" && suggestionRun?.evidence_source !== "original_pdf" &&
      (!recommendationAttempt.remote || remoteSuggestionScope.current !== suggestionScope) && <button type="button" disabled={suggestionRemaining > 0} onClick={() => {
        if (suggestionRetryRef.current || suggestionDeadline > Date.now()) return;
        suggestionRetryRef.current = true;
        remoteSuggestionScope.current = suggestionScope;
        setRecommendationAttempt(({ id }) => ({ id: id + 1, remote: true }));
      }}>Look for more suggestions using AI</button>}
    {suggestionView === "error" && suggestionLimitMessage && <small role="status">{suggestionLimitMessage}</small>}
    {suggestionView === "error" && <button className="question-recommendation-retry" type="button" aria-label="Retry suggestions" title="Retry suggestions" disabled={recommendationsLoading || suggestionRemaining > 0} onClick={() => {
      if (suggestionRetryRef.current || suggestionDeadline > Date.now()) return;
      suggestionRetryRef.current = true;
      setRecommendationAttempt(({ id }) => ({ id: id + 1, remote: false }));
    }}><WorkspaceIcon name="refresh" size={16} /></button>}
    {recommendations.length > 0 && <RecommendationRenderBoundary key={suggestionRun?.requestId}
      requestId={suggestionRun?.requestId} operationId={suggestionRun?.operationId}>
      <RecommendationCards items={expandedSuggestions && (!recording || !conversationActive) ? recommendations : recommendations.slice(0, suggestionLimit)} busy={busy}
        originalPdfUrl={suggestionRun?.evidence_source === "original_pdf" ? paperFileUrl(paperId) : undefined}
        onSelect={(text) => void submit(submitMode, text)} />
    </RecommendationRenderBoundary>}
    {recommendations.length > suggestionLimit && (!recording || !conversationActive) && <button className="research-more-suggestions" type="button"
      aria-expanded={expandedSuggestions} onClick={() => setExpandedSuggestions(value => !value)}>
      {expandedSuggestions ? "See fewer" : "See more"}
    </button>}
  </section>;

  return <>
    <main className={`paper-main research-main${conversationActive ? " research-active" : ""}`}>
      <header className="research-header">
        <div><h1 title={conversationActive ? paper?.publication_identity?.title || paper?.filename : undefined}>
          {conversationActive ? paper?.publication_identity?.title || paper?.filename || "Research conversation" : "Ask your paper"}</h1>
          {!conversationActive && <p className="research-intro">{demoMode
            ? "Try a sample question on the PLOS ONE paper, or find passages in a PDF you upload."
            : "Get a concise answer, then open its supporting passage when you need to verify it."}</p>}</div>
      </header>
      <div className="research-grid">
        <div className="research-content">
          <div className="research-transcript" ref={transcriptRef} aria-label="Research conversation">
          {messages.length === 0 && !result && !answerResult && !busy && <div className="research-welcome">
            <div className="research-emblem" aria-hidden="true"><i /><i /><span><WorkspaceIcon name="search" size={34} /></span></div>
            <h2>{paperId ? "What would you like to know?" : "Start with a paper."}</h2>
            <p>{paperId ? "Ask a question below and follow the answer back to its source."
              : "Choose a PDF below to ask a question or find a passage."}</p>
            {!papers.length && <Link className="research-library-link" to="/papers?focus=upload">Upload a paper <WorkspaceIcon name="arrow" size={15} /></Link>}
          </div>}
          {messages.length > 0 && <section className="research-results research-conversation" aria-label="Conversation" aria-live="polite">
            {feedbackError && <p className="form-error" role="alert">{feedbackError}</p>}
            <div className="research-message-list">{messages.map((message) => <article className="research-message" key={message.id}>
              <div className="research-message-question"><span>You</span><p>{message.question}</p></div>
              <div className="research-message-answer">
                {!!message.external_sources?.length && <small>{demoMode ? "Sample External Research" : message.sources.length ? "From your PDF and external sources" : "Answer from external sources"}</small>}
                {demoMode && <small>{message.claims?.length ? "Sample answer · Sample claim check" : "Sample response"}</small>}
                {!demoMode && message.answer_state === "VERIFIED" && <small>Verified against cited evidence</small>}
                {message.answer_state === "PARTIALLY_SUPPORTED" && <small>{message.status === "contradictory_evidence" ? "Conflicting evidence" : "Partially supported"}</small>}
                {!demoMode && message.answer_state === "INSUFFICIENT_EVIDENCE" && <small>Insufficient evidence</small>}
                {message.verification_status === "unavailable" && <div role="status">
                  <small>Claim verification is temporarily unavailable. This draft is not verified.</small>
                  <button className="research-retry-icon" type="button" aria-label="Retry verification" title="Retry verification (answer not verified)" disabled={busy || retryRemaining > 0} onClick={() => void verifyAgain(message)}><WorkspaceIcon name="refresh" size={16} /></button>
                </div>}
                {(demoMode || recording) && !!message.assessment?.missing_information && <p>{message.assessment.missing_information}</p>}
                <RevealedAnswer animate={revealing === message.id} text={evidenceText(message.status, message.answer)}
                  sources={message.sources} externalSources={message.external_sources} sourcePrefix={`source-${message.id}`} detailsId={`sources-${message.id}`} />
                {(demoMode || recording) && !!message.external_sources?.length && !!message.claims?.some(claim => claim.explanation) &&
                  <details className="answer-sources">
                    <summary>{recording ? "Evidence assessment" : "Sample claim verification"}</summary>
                    {message.claims.map((claim, index) => <p key={index}>
                      <strong>{claim.status === "contradicted" ? "Disagreement" : "Supported attribution"}</strong> · {claim.explanation}
                    </p>)}
                  </details>}
                {message.sources.length > 0 && <details className="answer-sources" id={`sources-${message.id}`}>
                  <summary><span className="sources-closed-label">View evidence</span><span className="sources-open-label">Hide evidence</span></summary>
                  <p className="research-source-help">{message.verification_status === "unavailable" ? "These passages have not yet been verified as supporting the answer." : "Check the highlighted text against the answer and original PDF."}</p>
                  {message.sources.map((source, index) => <article className="paper-chunk" key={source.id} id={`source-${message.id}-${index}`}>
                    <h3>Page {source.page_number}</h3><p>{highlightedSource(source.text, source.highlight_text)}</p>
                    <a href={`${paperFileUrl(paperId)}#page=${source.page_number}`} target="_blank" rel="noreferrer">Open original PDF ↗</a>
                  </article>)}
                </details>}
                {!!message.external_sources?.length && <div className="external-sources"><strong>External sources</strong><ul>{message.external_sources.map((source) => <li key={source.id}><a href={source.url} target="_blank" rel="noreferrer">[{source.id}] {source.title} ↗</a>{source.verified_publication_date
                  ? <small> · {[source.author, source.publisher, source.verified_publication_date, "Publisher record verified"].filter(Boolean).join(" · ")}</small>
                  : source.published_date && <small> · Search-reported date: {source.published_date}</small>}{source.relevance && <p>{source.relevance}</p>}{source.excerpt && <details><summary>View source excerpt</summary><p>{source.excerpt}</p></details>}</li>)}</ul></div>}
                <div className="answer-feedback">
                  <div className="answer-feedback-actions">
                    <button type="button" title="Helpful" aria-label="Helpful" disabled={feedbackBusy === message.id} aria-pressed={message.feedback?.rating === "helpful"} onClick={() => void rateAnswer(message, "helpful")}><WorkspaceIcon name="thumbUp" size={16} /></button>
                    <button type="button" title="Incorrect" aria-label="Incorrect" disabled={feedbackBusy === message.id} aria-pressed={message.feedback?.rating === "incorrect"} onClick={() => setFeedbackReasons((current) => ({ ...current, [message.id]: current[message.id] ?? "unsupported_answer" }))}><WorkspaceIcon name="thumbDown" size={16} /></button>
                  </div>
                  {feedbackReasons[message.id] && <div className="answer-feedback-reason"><label htmlFor={`reason-${message.id}`}>What was wrong?</label>
                    <select id={`reason-${message.id}`} value={feedbackReasons[message.id]} onChange={(event) => setFeedbackReasons((current) => ({ ...current, [message.id]: event.target.value as "wrong_page" | "unsupported_answer" | "other" }))}>
                      <option value="unsupported_answer">Answer does not match the source</option><option value="wrong_page">Wrong page</option><option value="other">Other</option>
                    </select><button type="button" disabled={feedbackBusy === message.id} onClick={() => void rateAnswer(message, "incorrect", feedbackReasons[message.id])}>Send feedback</button></div>}
                  {message.feedback && <small role="status">Feedback saved: {message.feedback.rating === "helpful" ? "Helpful" : "Incorrect"}.</small>}
                </div>
              </div>
            </article>)}</div>
          </section>}
          {pendingQuestion && <div className="research-pending" role="status">
            <div className="research-message-question"><span>You</span><p>{pendingQuestion}</p></div>
            <p className="research-pending-status">Checking your paper and, if needed, external sources…</p>
          </div>}
          {failedQuestion && !pendingQuestion && <div className="research-pending">
            <div className="research-message-question"><span>You</span><p>{failedQuestion.text}</p></div>
            {(waitingForProvider || failedQuestion.rateLimitMessage) && <p className="research-pending-status" role="status">
              {failedQuestion.rateLimitMessage ?? "Answer generation is temporarily unavailable."}
              {retryRemaining > 0 ? ` Retry available in ${formatRetryDuration(retryRemaining)}.` : ""}
            </p>}
            <button className="research-retry-icon" type="button" aria-label="Retry answer" title="Retry answer" disabled={busy || retryRemaining > 0 || failedQuestion.paperId !== paperId || failedQuestion.conversationId !== conversationId}
              onClick={() => void submit(failedQuestion.mode, failedQuestion.text, true)}><WorkspaceIcon name="refresh" size={16} /></button>
          </div>}
          {busy && !pendingQuestion && <p className="research-progress" role="status">Checking your paper and external sources if needed…</p>}
          {answerResult && messages.length === 0 && <section className="research-results research-answer-card" aria-live="polite">
            <div className="research-result-heading"><span className="research-step">02</span><div><p className="label">{answerResult.external_sources?.length ? "External sources" : "From your paper"}</p><h2>Answer</h2></div></div>
            <p className="research-answer"><CitedAnswer text={evidenceText(answerResult.status, answerResult.answer)} sources={answerResult.sources} externalSources={answerResult.external_sources} sourcePrefix="fallback-source" detailsId="fallback-sources" /></p>
            {answerResult.sources.length > 0 && <details className="answer-sources" id="fallback-sources">
              <summary><span className="sources-closed-label">Show</span><span className="sources-open-label">Hide</span> supporting {answerResult.sources.length === 1 ? "passage" : "passages"}</summary>
              <p className="research-source-help">Highlighted text supports the answer. Open the original PDF to check its context.</p>
              {answerResult.sources.map((source, index) => <article className="paper-chunk" key={source.id} id={`fallback-source-${index}`}>
                <h3>Page {source.page_number}</h3>
                <p>{highlightedSource(source.text, source.highlight_text)}</p>
                <a href={`${paperFileUrl(answerResult.paper_id)}#page=${source.page_number}`} target="_blank" rel="noreferrer">Open page {source.page_number} in original PDF ↗</a>
              </article>)}
            </details>}
            {!!answerResult.external_sources?.length && <div className="external-sources"><strong>External sources</strong><ul>{answerResult.external_sources.map((source) => <li key={source.id}><a href={source.url} target="_blank" rel="noreferrer">[{source.id}] {source.title} ↗</a>{source.published_date && <small> · Search-reported date: {source.published_date}</small>}{source.excerpt && <details><summary>View source excerpt</summary><p>{source.excerpt}</p></details>}</li>)}</ul></div>}
          </section>}
          {visiblePassages && <section className="research-results research-passages" aria-live="polite">
            <div className="research-result-heading"><span className="research-step">02</span><div><p className="label">Search results</p><h2>Relevant passages</h2></div></div>
            <p>{waitingForProvider ? "These PDF passages were retrieved for your question. No answer was generated."
              : "Most relevant passages first. Open the original page to verify the context."}</p>
            {visiblePassages.passages.length === 0 ? <p>No saved passages were found for this paper.</p> : visiblePassages.passages.map((passage, index) => <article className={`paper-chunk${index === 0 ? " research-top-passage" : ""}`} key={passage.chunk_index}>
              <h3>Page {passage.page_number}{index === 0 && <span>Best match</span>}</h3><p>{highlightedSource(passage.text, passage.highlight_text ?? "")}</p>
              <a href={`${paperFileUrl(visiblePassages.paperId)}#page=${passage.page_number}`} target="_blank" rel="noreferrer">Open page {passage.page_number} in original PDF ↗</a>
            </article>)}
          </section>}
          {conversationActive && suggestionPanel}
          </div>
          {!conversationActive && suggestionPanel}
          <form className="research-form research-composer" aria-label="Ask your paper" onSubmit={(event: FormEvent<HTMLFormElement>) => { event.preventDefault(); void submit(submitMode); }}>
            {error && !failedQuestion && <p className="form-error" role="alert">{error}</p>}
            {!failedQuestion && retryRemaining > 0 && <p className="form-error" role="status">Answer retry available in {formatRetryDuration(retryRemaining)}. You can still find passages.</p>}
            <div className="research-paper-tools">
              <select ref={paperSelectRef} aria-label="Select Library PDF" value={paperId} disabled={busy} onChange={(event) => selectPaper(event.target.value)}>
                <option value="">Select a PDF from Library</option>
                {papers.map((paper) => <option key={paper.id} value={paper.id}>{paper.filename}</option>)}
              </select>
              <button type="button" disabled={busy || !paperId} onClick={() => {
                invalidateRequest(); openedFromRouteRef.current = null; setParams({ paper: paperId }, { replace: true });
                setConversationId(null); setMessages([]); setQuestion(""); setAnswerResult(null); setResult(null);
              }}>New conversation</button>
            </div>
            <div className="research-composer-row">
              <button className="research-attach-button" type="button" title="Choose a Library PDF" aria-label="Choose a Library PDF" disabled={busy} onClick={() => { paperSelectRef.current?.focus(); try { paperSelectRef.current?.showPicker?.(); } catch { /* Keyboard focus remains on the selector. */ } }}><WorkspaceIcon name="plus" size={19} /></button>
              <textarea id="research-question" ref={questionRef} value={question} onChange={(event) => { setQuestion(event.target.value); setResult(null); setAnswerResult(null); }}
                onKeyDown={(event) => { if (event.key === "ArrowUp" && !question && messages.at(-1)?.question) {
                  event.preventDefault(); setQuestion(messages.at(-1)!.question); return;
                } if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  if (paperId && question.trim() && !busy) void submit(submitMode);
                } }} maxLength={1000} required rows={1} aria-label="Your question" aria-keyshortcuts="Enter ArrowUp" placeholder={paperId ? "Ask a question about this paper…" : "Select a Library PDF to ask a question…"} />
              <button className="research-send-button" type="submit" title={submitMode === "ask" ? "Send question" : "Find passages"} aria-label={submitMode === "ask" ? "Send question" : "Find passages"} disabled={busy || !paperId || !question.trim()}><WorkspaceIcon name="arrowUp" size={19} /></button>
            </div>
          </form>
        </div>
      </div>
    </main>
  </>;
}

function RecommendationCards({ items, busy, originalPdfUrl, onSelect }: {
  items: RecommendedQuestion[]; busy: boolean; originalPdfUrl?: string; onSelect: (text: string) => void;
}) {
  return <div className="question-recommendation-list">{items.map((item) => {
    const prefix = item.recommendation_type === "sample_external" ? "External sample · "
      : item.recommendation_type === "exploratory" ? "Explore · " : "";
    if (originalPdfUrl) return <a key={item.id} href={`${originalPdfUrl}#page=${item.page_number}`}
      target="_blank" rel="noreferrer">{prefix}{item.text} · Page {item.page_number}</a>;
    return <button key={item.id} type="button" disabled={busy} onClick={() => onSelect(item.text)}>
      {prefix}{item.text}
    </button>;
  })}</div>;
}
