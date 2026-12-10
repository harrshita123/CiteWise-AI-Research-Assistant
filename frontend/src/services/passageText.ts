// Display-only clean-up of retrieved PDF passages: show whole sentences instead of a chunk's cut-off edges.
// The stored passage, its quotes and every verification step are unchanged; trimmed text is marked with an ellipsis.

const SENTENCE_START = /[.!?][)"”’\]]*\s+(?=[A-Z(“"0-9])/g;

export type PassageView = { text: string; start: number; trimmedStart: boolean; trimmedEnd: boolean };

/** The span of ``text`` from its first full sentence to its last, never cutting into [keepFrom, keepTo). */
export function wholeSentences(text: string, keepFrom = -1, keepTo = -1): PassageView {
  const trimmed = text.trim();
  const offset = text.indexOf(trimmed);
  let start = 0;
  let end = trimmed.length;
  const keepStart = keepFrom >= 0 ? keepFrom - offset : Number.POSITIVE_INFINITY;
  const keepEnd = keepTo >= 0 ? keepTo - offset : -1;
  // A chunk that begins mid-sentence ("al., 2024a)). Starting from ...") starts at its first full sentence.
  if (/^[a-z,;:)\]]/.test(trimmed) || /^[A-Za-z]{1,4}\.,/.test(trimmed)) {
    SENTENCE_START.lastIndex = 0;
    const match = SENTENCE_START.exec(trimmed);
    const next = match ? match.index + match[0].length : -1;
    if (next > 0 && next <= keepStart && next < trimmed.length * 0.6) start = next;
  }
  // A chunk that stops mid-sentence ends at its last full sentence.
  if (!/[.!?:][)"”’\]]*$/.test(trimmed)) {
    let last = -1;
    for (const match of trimmed.matchAll(/[.!?][)"”’\]]*(?=\s)/g)) last = match.index + match[0].length;
    if (last > start && last >= keepEnd && last > trimmed.length * 0.4) end = last;
  }
  return { text: trimmed.slice(start, end), start: offset + start, trimmedStart: start > 0, trimmedEnd: end < trimmed.length };
}
