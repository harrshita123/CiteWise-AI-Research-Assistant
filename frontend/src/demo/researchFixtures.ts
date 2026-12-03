import type { AskResult, ClaimReview, ExternalSource } from "../services/researchApi";
import questions from "./questions.json";

export type PdfEvidence = { page: number; excerpt: string };
export type ResearchCase = {
  id: string; question: string; kind: string; answer: string;
  pdf?: PdfEvidence; external?: ExternalSource[];
  status?: AskResult["status"]; missing?: string; followFrom?: string;
  claims?: ClaimReview[]; suggested?: boolean;
};

const critique = {
  id: "e1", title: "Why Most Published Research Findings Are False: Problems in the Analysis",
  url: "https://doi.org/10.1371/journal.pmed.0040168", publisher: "PLOS Medicine",
  author: "Steven Goodman and Sander Greenland", published_date: "2007-04-24", verified_publication_date: "2007-04-24",
};
const reply = {
  id: "e2", title: "Why Most Published Research Findings Are False: Author's Reply to Goodman and Greenland",
  url: "https://doi.org/10.1371/journal.pmed.0040215", publisher: "PLOS Medicine",
  author: "John P. A. Ioannidis", published_date: "2007-06-26", verified_publication_date: "2007-06-26",
};
const critiqueExcerpt = "the model employed cannot be considered a proof that most published claims are untrue";
const replyRange = "a wide credibility gradient (0.1% to 85%) for different research designs and settings.";
const replyThreshold = "I did not assume that all significant p-values are around 0.05.";
const threshold = questions[4];

export const researchCases: Record<string, ResearchCase[]> = {
  "neves-2022": [
    ...questions.map(({page, excerpt, ...item}, index) => ({ ...item, id: `pdf-${index}`, pdf: { page, excerpt }, answer: item.answer + " [p1]" })),
    {
      id: "simulation-count", question: "How many published findings were used per simulation?", kind: "findings",
      pdf: { page: 14, excerpt: "Each point corresponds to a simulation of 5,000 published findings." },
      answer: "Each simulation used 5,000 published findings in the figure cited here. [p1]",
    },
    {
      id: "disagreement", question: "Where did Goodman and Greenland disagree with Ioannidis in the 2007 exchange?", kind: "sample_external",
      status: "contradictory_evidence",
      missing: "The selected PDF does not establish the positions of both sides in the 2007 exchange.",
      external: [
        { ...critique, excerpt: critiqueExcerpt, relevance: "States the critique of what the model can prove." },
        { ...reply, excerpt: replyRange, relevance: "Gives Ioannidis’s counterexample across study designs." },
      ],
      answer: "Goodman and Greenland argued that the model could not prove that most published claims were false [e1]. Ioannidis replied that his illustrative examples yielded a wide credibility range across study designs and settings [e2]. The correspondence addresses what the model implies. It does not measure the real-world rate of false findings.",
      claims: [{ section: "external", status: "contradicted", text: "The commentaries disagree about what the original model implies.",
        supporting: [{ source_id: "e2", quote: replyRange }], opposing: [{ source_id: "e1", quote: critiqueExcerpt }],
        explanation: "The two positions are attributed to their respective published commentaries." }],
    },
    {
      id: "reply-threshold", question: "What did Ioannidis say in his reply about significant p-values near 0.05?", kind: "sample_external",
      missing: "The selected PDF does not establish what Ioannidis said about this threshold in the published reply.",
      external: [{ ...reply, excerpt: replyThreshold, relevance: "Directly addresses the p-value assumption in the question." }],
      answer: "Ioannidis said he did not assume all statistically significant p-values were near 0.05. [e2]",
    },
    {
      id: "compare-thresholds", question: "How does Neves’s effect-size threshold differ from the p-value threshold discussed by Ioannidis?", kind: "sample_external",
      pdf: { page: threshold.page, excerpt: threshold.excerpt },
      missing: "The PDF establishes the effect-size threshold. The published reply is needed for Ioannidis’s position on p-values.",
      external: [{ ...reply, excerpt: replyThreshold, relevance: "Clarifies the significance-threshold assumption being compared." }],
      answer: "Neves and colleagues use a minimum effect size to define what counts as a true effect in the continuous model [p1]. In the published reply, Ioannidis discusses statistical significance and rejects the assumption that all significant p-values lie near 0.05 [e2]. One threshold concerns effect magnitude. The other concerns statistical significance.",
      claims: [
        { section: "pdf", status: "supported", supporting: [{ source_id: "p1", quote: threshold.excerpt }], explanation: "The passage defines the minimum effect size used to classify true effects." },
        { section: "external", status: "supported", supporting: [{ source_id: "e2", quote: replyThreshold }], explanation: "The reply directly addresses the p-value assumption." },
      ],
    },
    {
      id: "partial", question: "How did the simulations define true effects, and what was the false-positive rate at my institution?", kind: "exploratory",
      pdf: { page: threshold.page, excerpt: threshold.excerpt }, status: "partially_supported",
      missing: "Institution-specific data are absent from the prepared sources.",
      answer: "In the continuous model, hypotheses with effects above the specified minimum size count as true [p1]. The available evidence cannot estimate the false-positive rate at your institution.",
    },
    {
      id: "unsupported", suggested: false, question: "What was the false-positive rate at my institution in 2025?", kind: "exploratory",
      status: "insufficient_evidence", missing: "The prepared sources contain no results for an identified institution in 2025.",
      answer: "The prepared evidence does not establish a false-positive rate for your institution in 2025.",
    },
    {
      id: "threshold-follow-up", question: "Why would that threshold matter?", kind: "methodology", followFrom: "pdf-2",
      pdf: { page: threshold.page, excerpt: threshold.excerpt }, answer: threshold.answer + " [p1]",
    },
  ],
  "doi:10.1371/journal.pmed.0020124": [{
    id: "type-one-error", question: "What does the Type I error rate represent in this model?", kind: "methodology",
    pdf: { page: 1, excerpt: "The probability of claiming a relationship when none truly exists reflects the Type I error rate" },
    answer: "It represents the probability of claiming a relationship when none actually exists. [p1]",
  }],
  "doi:10.3390/bs15050574": [{
    id: "usage-patterns", question: "Which patterns of social media use were most strongly associated with adverse outcomes?", kind: "findings",
    pdf: { page: 1, excerpt: "problematic use and passive consumption of social media were most strongly associated with adverse effects." },
    answer: "The scoping review highlighted problematic use and passive consumption. [p1]",
  }, {
    id: "benefits", question: "Did the review also find any potential benefits of social media use?", kind: "findings",
    pdf: { page: 1, excerpt: "some studies highlighted positive aspects, including enhanced social support and reduced isolation." },
    answer: "Some of the studies highlighted enhanced social support and reduced isolation. [p1]",
  }],
  "doi:10.3390/bs13060475": [{
    id: "study-count", question: "How many papers did the adolescent depression scoping review analyze?", kind: "methodology",
    pdf: { page: 1, excerpt: "The study analyzed 43 papers using five databases to identify articles published from 2012 to August 2022." },
    answer: "The review analyzed 43 papers. [p1]",
  }],
};
