import type { OrchestraRun } from "./orchestraApi";
import type { Project, Suggestion } from "./model";
import { reviewFor, withExtractedReviewNote } from "./reviewMatrix";

export function reviewedRunPatch(project: Project, run: OrchestraRun): Partial<Project> {
  if (run.decision !== "accepted" || run.task === "verify") return {};
  const outline = run.artifacts?.find(artifact => artifact.role === "outline")?.data.section_plan;
  const titles = outline ? [...new Map(outline.map(row => row.title.trim()).filter(Boolean)
    .map(title => [title.toLocaleLowerCase(), title])).values()] : [];
  const canApplyOutline = titles.length > 0 && !project.sections.some(row => row.body.trim()) &&
    !project.suggestions.some(item => item.state === "pending");
  const sections = canApplyOutline ? titles.map(title => project.sections.find(section =>
    section.title.trim().toLocaleLowerCase() === title.toLocaleLowerCase()) ??
    { id: crypto.randomUUID(), title, body: "" }) : [...project.sections];
  const additions: Suggestion[] = [];
  let matrix = reviewFor(project);
  const originalMatrix = matrix;
  for (const artifact of run.artifacts ?? []) {
    const data = artifact.data;
    for (const cell of data.cells ?? []) {
      if (!project.approved.includes(cell.source_id) || matrix.notes[cell.source_id]?.[cell.column]?.trim()) continue;
      const location = cell.page ? `Page ${cell.page}` : cell.section;
      if (location) matrix = withExtractedReviewNote(matrix, cell.source_id, cell.column, `“${cell.quote}” · ${location}`);
    }
    if (artifact.role === "results" && artifact.section && data.text && sections.some(row => row.id === artifact.section)) {
      const id = `${run.id}:${artifact.section}`;
      if (!project.suggestions.some(item => item.id === id)) {
        additions.push({ id, task: "Author-provided results", sectionId: artifact.section, text: data.text, state: "pending" });
      }
      continue;
    }
    if (artifact.role !== "verify" || !data.text || !data.claims?.length ||
        data.claims.some(row => row.status !== "Supported" || !row.support.length)) continue;
    let sectionId = artifact.section ?? project.sections.find(section => /literature|related work/i.test(section.title))?.id;
    if (!sectionId && run.task === "literature") {
      sectionId = crypto.randomUUID();
      sections.push({ id: sectionId, title: "Literature review", body: "" });
    }
    if (!sectionId || !sections.some(row => row.id === sectionId)) continue;
    const id = `${run.id}:${sectionId}`;
    if ([...project.suggestions, ...additions].some(item => item.id === id)) continue;
    const evidence = (data.evidence ?? []).filter(row => project.approved.includes(row.source_id));
    const claims = data.claims.flatMap(claim => claim.support.flatMap(support => {
      const passage = evidence.find(row => row.alias === support.alias);
      return passage ? [{ text: claim.text, passage_id: passage.id, source_id: passage.source_id,
        page: passage.page ?? undefined, supporting_quote: support.quote, status: "Supported" as const }] : [];
    }));
    if (data.claims.some(row => !claims.some(claim => claim.text === row.text))) continue;
    const target = sections.find(section => section.id === sectionId);
    additions.push({ id, task: "PaperOrchestra reviewed draft", sectionId, text: data.text, state: "pending",
      ...(run.task === "refine" && target?.body && { selection: { start: 0, end: target.body.length, text: target.body } }),
      preview: { text: data.text, missing: data.missing ?? [], claims, evidence, section_kind: "draft",
        metadata_only_or_unavailable: 0, failed_source_count: 0, possible_conflict: false,
        project_version: run.project_version, provider: "PaperOrchestra", dispatch_count: run.dispatches,
        semantic_verification: "completed" } });
  }
  return { ...((canApplyOutline || sections.length !== project.sections.length) && { sections }),
    ...(canApplyOutline && !sections.some(section => section.id === project.current) && { current: sections[0].id }),
    ...(matrix !== originalMatrix && { literatureReview: matrix }),
    ...(titles.length > 0 && { preparedOutline: titles }),
    ...(additions.length && { suggestions: [...additions, ...project.suggestions] }) };
}
