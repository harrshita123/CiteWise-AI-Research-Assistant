import type { RecommendedQuestion } from "../services/researchApi";

export function usableResearchSuggestions(items: RecommendedQuestion[], previous?: string) {
  const questionKey = (text: string) => text.normalize("NFKC").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
  const seen = new Set(previous ? [questionKey(previous)] : []);

  return items.flatMap(item => {
    const text = item.text.replace(/\s+/g, " ").trim();
    const key = questionKey(text);
    if (key.split(" ").length < 4 || seen.has(key) || !text.endsWith("?") ||
      /[†‡]|\b(?:about|of|from|for|by|with|to|the|and|or|where|why|whether|how)\?$/iu.test(text)) return [];
    seen.add(key);
    return [{ ...item, text }];
  });
}
