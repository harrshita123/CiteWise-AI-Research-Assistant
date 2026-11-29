export function recommendationView({ loading, error, count, settled = false }) {
  if (loading) return "loading";
  if (error) return "error";
  return count > 0 ? "questions" : settled ? "empty" : "hidden";
}

export function researchQuestionMode({ demoMode, demoSample, canAnswer, retryRemaining }) {
  return (demoMode ? demoSample : canAnswer && retryRemaining === 0) ? "ask" : "search";
}


export function validRecommendationResponse(payload) {
  const items = payload?.recommendations;
  return Array.isArray(items) && items.every((item) => item && typeof item.id === "string"
    && typeof item.text === "string" && item.text.trim().length > 0
    && typeof item.recommendation_type === "string")
    && new Set(items.map((item) => item.id)).size === items.length
    && (payload.evidence_source === undefined || payload.evidence_source === "index"
      || payload.evidence_source === "original_pdf" && items.every((item) =>
        Number.isInteger(item.page_number) && item.page_number > 0))
    && (payload.status === undefined || payload.status === (items.length ? "ready" : "insufficient_evidence"));
}

export function shareRecommendationRequest(pending, key, start) {
  const existing = pending.get(key);
  if (existing) return existing;
  const request = start();
  pending.set(key, request);
  const release = () => { if (pending.get(key) === request) pending.delete(key); };
  void request.then(release, release);
  return request;
}
