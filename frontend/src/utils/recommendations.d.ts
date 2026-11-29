export function recommendationView(state: { loading: boolean; error: boolean; count: number; settled?: boolean }): "loading" | "error" | "questions" | "empty" | "hidden";
export function researchQuestionMode(state: { demoMode: boolean; demoSample: boolean; canAnswer: boolean; retryRemaining: number }): "ask" | "search";
export function validRecommendationResponse(payload: unknown): boolean;
export function shareRecommendationRequest<T>(pending: Map<string, Promise<T>>, key: string, start: () => Promise<T>): Promise<T>;
