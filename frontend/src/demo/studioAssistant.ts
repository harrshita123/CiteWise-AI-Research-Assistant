import { manuscriptSources, matchManuscriptSources } from "../studio/recordingSources";
import type { Claim, Project, Section } from "../studio/model";
import type { OrchestraArtifact, OrchestraEvidence } from "../studio/orchestraApi";

export const recordingQuestions = [
  "How do the two main studies differ?",
  "What limits the conclusions we can draw?",
  "What should a follow-up study measure?",
];

const studies = {
  social: {
    comparison: "The depression-focused scoping review used primary articles and reported associations with depressive symptoms across a range of survey measures. The broader review used reviews and meta-analyses as its evidence and reported both adverse associations and benefits such as social support. These results cover different exposures and outcomes. They do not show an opposing effect measured in the same population, and the underlying studies may overlap.",
    limits: "The saved passages do not establish the direction of causation or demonstrate a common effect. The depression-focused review used a range of survey scales. The broader synthesis includes both adverse associations and benefits in some settings. Use the evidence to compare patterns and measurement choices without pooling them as one effect.",
    next: "A follow-up should measure depressive symptoms at baseline and repeatedly thereafter. Distinguish passive viewing, problematic use and supportive interaction. Record how each exposure was measured before comparing changes within participants. The saved reviews do not report such a matched analysis.",
    explanation: "An association means that two things were observed together. The reviewed passages do not show that one caused the other. Social support and problematic use can describe different experiences, so they can appear in the same review without the findings cancelling one another.",
  },
  rag: {
    comparison: "DuetRAG combines question answering, domain adaptation and retrieval, then assesses performance on question-answering tasks. The lay-language study evaluates generated text against human-authored targets with ROUGE-L and BERTScore. Different goals and scoring rules prevent a direct comparison of factual error. The lay-language experiment also reports a context-length limit at abstract level.",
    limits: "The prepared passages use measures with different targets. Similarity to a human-authored explanation can miss whether an individual factual statement is supported, and a question-answering score cannot establish performance on explanations. The articles do not provide a common estimate of error reduction.",
    next: "Use the same questions and generator with and without retrieval. Record whether a relevant passage was retrieved, then independently check whether each factual statement is supported by that passage. Score readability separately. This would isolate effects that the saved studies do not compare on a shared scale.",
    explanation: "Retrieval provides documents for a model to use while answering. Whether the finished answer accurately reflects those documents is a separate question. For example, similarity to a human-written explanation can indicate a close match in wording or meaning, without directly checking each statement against a passage.",
  },
};

type RecordingAction = "improve" | "expand" | "rewrite" | "explain" | "compare" | "missing" | "question";
function key(text: string) {
  return text.toLowerCase().trim().replace(/[?.!]+$/, "").replace(/\s+/g, " ");
}

/** Resolve actions against the saved passages and current approved source IDs. */
export function assistantArtifact(kind: string, reference: Project, project: Project, section: Section,
  action: RecordingAction, question: string, selection: string): OrchestraArtifact | string {
  const material = studies[kind as keyof typeof studies];
  const original = reference.sections.find(row => row.title === section.title);
  if (!material || !original) return "Choose a section from one of the prepared manuscripts.";
  const approved = new Map(project.candidates.filter(row => project.approved.includes(row.id)).map(row => [row.id, row]));
  const sourceIds = matchManuscriptSources(manuscriptSources(reference), project);
  const saved = reference.claims.filter(claim => claim.status === "Supported" && claim.passage && sourceIds.has(claim.sourceId))
    .map(claim => ({ ...claim, sourceId: sourceIds.get(claim.sourceId)! }));
  const inSection = saved.filter(claim => claim.sectionId === original.id);
  if (!saved.length) return "Approve the prepared sources in Research before using the assistant.";
  const data: OrchestraArtifact["data"] = { kind: "assist" };
  function cite(rows: Claim[]) {
    const unique = [...new Map(rows.map(row => [`${row.sourceId}:${row.passage}`, row])).values()].slice(0, 6);
    data.evidence = unique.map((claim, index): OrchestraEvidence => {
      const source = approved.get(claim.sourceId)!;
      return { id: claim.passageId!, alias: `source-${index + 1}`, source_id: source.id, paper_id: source.paperId ?? "",
        identity: claim.identity ?? source.identity ?? "", title: source.title, page: /^\d+$/.test(claim.locator) ? Number(claim.locator) : null,
        section: /^\d+$/.test(claim.locator) ? null : claim.locator, source_format: claim.sourceFormat ?? "pdf",
        version: claim.evidenceVersion ?? [], text: claim.passage };
    });
    data.claims = unique.map((claim, index) => ({ claim_id: claim.id, text: claim.text, status: claim.status,
      passages: [data.evidence![index].alias], support: [{ alias: data.evidence![index].alias, quote: claim.passage }] }));
  }
  const compare = saved.filter(row => {
    const source = approved.get(row.sourceId);
    return kind === "social" ? /43 papers|units of evidence|Surveys were|social support/.test(row.text) :
      /DuetRAG|lay language/i.test(source?.title ?? "") && /combines retrieval|compared generated|512 tokens/.test(row.text);
  });
  if (action === "question") {
    const index = recordingQuestions.findIndex(prompt => key(prompt) === key(question));
    if (index < 0) return "That question is outside the prepared demo. Try one of the suggested questions to see an answer with source passages.";
    action = index === 0 ? "compare" : "missing";
    if (index === 2) { data.text = material.next; cite(compare); }
  }
  if (action === "compare") {
    if (new Set(compare.map(row => row.sourceId)).size < 2) return "Approve both main references in Research to compare them.";
    data.text = material.comparison;
    cite(compare);
  }
  if (action === "missing" && !data.text) {
    const existing = section.generated?.missing?.join(" ");
    data.text = [`${section.title}: ${existing || (kind === "rag" ? "The section does not report a common statement-level error measure across both tasks." :
      "The section does not provide a pooled estimate or trace the direction of the reported associations.")}`, material.limits].join("\n\n");
    cite([...inSection, ...compare]);
  }
  if (action === "explain") {
    if (!selection || !section.body.includes(selection)) return "Highlight a passage from the current section first.";
    const excerpt = inSection.find(claim => claim.text.includes(selection) || selection.includes(claim.text));
    if (!excerpt && !original.body.includes(selection)) return "This selection has no prepared explanation. Highlight a passage from the prepared manuscript or try a suggested question.";
    const subject = excerpt?.text ?? selection;
    const explanations: [RegExp, string][] = [
      [/43 papers|databases/i, "These are counts of publications and places searched for them. They are not counts of participants or independent experiments."],
      [/512 tokens|context.length|BART/i, "The models can read only a limited amount of text at once. The study did not test retrieval for full abstracts under those input limits, so the result cannot answer how well it would work on that longer task."],
      [/ROUGE|BERTScore|similarity/i, "The study compared machine-written text to human-written examples. One score looks at shared words, while the other measures similarity in meaning. A similar explanation can still contain an unsupported detail."],
      [/systematic reviews|units of evidence|meta.analyses/i, "This review compared previous reviews. A finding summarized in two of them might come from the same underlying study, so it should not automatically be counted twice."],
      [/surveys|instruments|scales/i, "The studies used questionnaires, but the questionnaires did not all measure symptoms or usage the same way. A point on one scale may not mean the same thing on another."],
      [/fine.tuning|collaborative/i, "The design combines a model adapted to the subject with information looked up for the question. The passage describes the combination, so it does not tell us how much each part contributed on its own."],
    ];
    const explanation = explanations.find(([pattern]) => pattern.test(subject))?.[1] ?? material.explanation;
    data.text = `Selected passage from ${section.title}: “${selection}”\n\n${explanation}`;
    cite(excerpt ? [excerpt] : inSection.length ? inSection : compare);
  }
  if (action === "improve" || action === "expand" || action === "rewrite") {
    if (!section.body.trim()) return "Write or generate this section first.";
    const paragraphs = section.body.split(/\n\s*\n/);
    const context = reference.claims.find(row => row.id === `editorial-context-${original.id}`)?.text;
    const live = project.claims.filter(row => row.sectionId === section.id && section.body.includes(row.text));
    const scope = kind === "social"
      ? `For ${section.title.toLowerCase()}, distinguish the measured outcome from the pattern of use before interpreting the two reviews together.`
      : `For ${section.title.toLowerCase()}, separate evidence retrieval from the claim-level check used to assess the generated answer.`;
    if (action === "expand") {
      const addition = saved.find(row => !section.body.includes(row.text) && row.sourceId === inSection[0]?.sourceId) ??
        saved.find(row => !section.body.includes(row.text));
      if (!addition) return "All prepared evidence for this section is already present.";
      const bridge = kind === "social"
        ? "This comparison can inform which outcomes and use patterns to measure in a follow-up. It does not supply evidence that changing exposure would change symptoms."
        : "For a follow-up, use this design as a comparison condition and add independent source checks. Keep scores for answer quality separate from scores for factual support.";
      data.text = [section.body.trim(), `Additional context: ${addition.text} ${bridge}`].join("\n\n");
      data.recording_claims = [...live, { ...addition, id: crypto.randomUUID(), sectionId: section.id },
        { id: crypto.randomUUID(), text: bridge, sectionId: section.id, status: "Framing", sourceId: "", locator: "", passage: "" }];
      cite([addition]);
    } else {
      const rest = context && paragraphs.includes(context) ? paragraphs.filter(value => value !== context) : paragraphs;
      const hasEditorialContext = context && paragraphs.includes(context);
      if (action === "improve" && hasEditorialContext && rest.length) {
        // Establish the analytical purpose ahead of the findings, then use the section’s own exact evidence.
        data.text = [context, ...rest].join("\n\n");
      } else if (action === "rewrite" && hasEditorialContext && rest.length) {
        // Start with the reviewed study descriptions, then make the interpretation a distinct paragraph.
        data.text = [`${scope} ${rest[0]}`, ...rest.slice(1), context].join("\n\n");
      } else {
        data.text = paragraphs.includes(scope) ? section.body : [scope, ...paragraphs].join("\n\n");
      }
      const addedScope = data.text.startsWith(scope) && !live.some(row => row.text === scope);
      data.recording_claims = [...live, ...(addedScope ? [{ id: crypto.randomUUID(), text: scope, sectionId: section.id,
        status: "Framing" as const, sourceId: "", locator: "", passage: "" }] : [])];
      cite(inSection);
    }
    if (data.text === section.body) return "This section already uses the prepared alternative.";
    data.kind = "draft";
  }
  return data.text ? { role: data.kind === "draft" ? "refine" : "assist", section: section.id, data }
    : "Try a suggested question from the prepared manuscript.";
}

/** A separately labeled editorial review exercise. Exact numbers in its flagged text are deliberate errors. */
export function reviewExercise(source: Project): Project {
  const project = structuredClone(source);
  project.id = "00000000-0000-4000-8000-000000000003";
  project.title = "Review practice: claims about social media and adolescent mental health";
  project.stage = "Review & Export";
  project.editor = false;
  const target = project.sections.find(row => row.title === "Comparative Analysis")!;
  const reference = project.claims.find(row => row.sectionId === target.id && row.status === "Supported" && row.text.includes("43 papers"))!;
  const checks = [
    { text: "The depression-focused review included 43 papers and established an independent effect of social media use on depressive symptoms.", status: "Partially supported",
      reason: "The cited extract confirms the number of papers but supplies no evidence of an independent effect." },
    { text: "Limiting social media use eliminates depressive symptoms.", status: "Unsupported",
      reason: "The recorded studies describe associations, not elimination of symptoms after an intervention." },
    { text: "The depression-focused review included 13 papers.", status: "Conflicting",
      reason: "The saved extract reports 43 papers." },
    { text: "The primary studies may have used similar thresholds for clinically significant symptoms.", status: "Not checked",
      reason: "The primary instruments and thresholds have not been compared." },
  ] as const;
  const additions: Claim[] = checks.map((item, index) => ({ ...reference, ...item, id: `editorial-exercise-${index}` }));
  target.body += "\n\n" + additions.map(row => row.text).join(" ");
  target.generated = { ...target.generated!, state: "needs_review", tally: { drafted: (target.generated?.tally?.drafted ?? 2) + additions.length,
    rejected: 0, removed: 0, revised: 0 } };
  project.claims.push(...additions);
  if (project.verification) {
    project.verification.status = "incomplete";
    for (const row of additions) project.verification.counts[row.status] = (project.verification.counts[row.status] ?? 0) + 1;
  }
  return project;
}
