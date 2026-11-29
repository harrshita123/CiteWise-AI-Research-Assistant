import test from "node:test";
import assert from "node:assert/strict";
import { recommendationView, researchQuestionMode, shareRecommendationRequest, validRecommendationResponse } from "../src/utils/recommendations.js";

test("recommendation states distinguish failure from an empty successful response", () => {
  assert.equal(recommendationView({ loading: true, error: false, count: 0 }), "loading");
  assert.equal(recommendationView({ loading: false, error: true, count: 0 }), "error");
  assert.equal(recommendationView({ loading: false, error: false, count: 0 }), "hidden");
  assert.equal(recommendationView({ loading: false, error: false, count: 0, settled: true }), "empty");
  assert.equal(recommendationView({ loading: false, error: false, count: 3 }), "questions");
});

test("recommendation payload validation separates unavailable, empty, and renderable data", () => {
  const suggestion = { id: "local-question", text: "How do coastal wetlands retain sediment?", recommendation_type: "paper" };
  assert.equal(validRecommendationResponse({ status: "ready", recommendations: [suggestion] }), true);
  assert.equal(validRecommendationResponse({ status: "insufficient_evidence", recommendations: [] }), true);
  assert.equal(validRecommendationResponse({ evidence_source: "original_pdf",
    recommendations: [{ ...suggestion, page_number: 3, chunk_index: null }] }), true);
  assert.equal(validRecommendationResponse({ evidence_source: "original_pdf", recommendations: [suggestion] }), false);
  for (const value of [null, {}, { status: "ready", recommendations: [] }, { recommendations: [null] },
    { recommendations: [suggestion, suggestion] }, { recommendations: [{ ...suggestion, text: "" }] }]) {
    assert.equal(validRecommendationResponse(value), false);
  }
});

test("rerenders share in-flight requests while different scopes stay isolated", async () => {
  const pending = new Map();
  let calls = 0;
  const start = () => { calls++; return Promise.resolve([]); };
  const first = shareRecommendationRequest(pending, "user-a-paper-a", start);
  assert.equal(shareRecommendationRequest(pending, "user-a-paper-a", start), first);
  assert.notEqual(shareRecommendationRequest(pending, "user-b-paper-a", start), first);
  assert.equal(calls, 2);
  await first;
  assert.equal(pending.size, 0);
});

test("switching demo papers changes suggestion clicks between sample answers and passage search", () => {
  const demo = { demoMode: true, demoSample: true, canAnswer: false, retryRemaining: 30 };
  assert.equal(researchQuestionMode(demo), "ask");
  assert.equal(researchQuestionMode({ ...demo, demoSample: false, canAnswer: true }), "search");
  assert.equal(researchQuestionMode(demo), "ask");
});

test("production suggestion clicks still respect provider availability and cooldown", () => {
  const live = { demoMode: false, demoSample: false, canAnswer: true, retryRemaining: 0 };
  assert.equal(researchQuestionMode(live), "ask");
  assert.equal(researchQuestionMode({ ...live, retryRemaining: 30 }), "search");
  assert.equal(researchQuestionMode({ ...live, canAnswer: false }), "search");
});
