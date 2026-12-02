import type { Project, Source } from "./model";

export function manuscriptSources(fixture: Project) {
  const cited = new Set((fixture.references ?? []).map(row => row.sourceId));
  for (const claim of fixture.claims) if (claim.passageId && claim.status !== "Framing") cited.add(claim.sourceId);
  return fixture.candidates.filter(source => cited.has(source.id));
}

/** Only an approved reference attached to the same indexed prepared paper can support replay. */
export function matchManuscriptSources(required: Source[], project: Project) {
  const approved = new Set(project.approved);
  const matches = new Map<string, string>();
  for (const expected of required) {
    const source = project.candidates.find(row => expected.fullTextStatus === "evidence_indexed" &&
      expected.paperId && row.paperId === expected.paperId && approved.has(row.id) &&
      row.fullTextStatus !== "full_text_unavailable" && row.fullTextStatus !== "processing_failed");
    if (source) matches.set(expected.id, source.id);
  }
  return matches;
}

export function missingManuscriptSources(required: Source[], project: Project) {
  const matches = matchManuscriptSources(required, project);
  return required.filter(source => !matches.has(source.id));
}
