import type { Source } from "../studio/model";
import type { ResearchPreparation } from "../studio/studioApi";

type RecoveryPaper = {
  source: Source;
  evidence: ResearchPreparation["evidence"][number];
  comparison: Record<string, string>;
};

function indexedPublication(doi: string, title: string, authors: string, year: string, venue: string,
  publicationUrl: string, location: { page?: number; section?: string }, text: string,
  methods: string, findings: string, limitations: string): RecoveryPaper {
  const id = `doi:${doi}`;
  return {
    source: { id, paperId: id, title, authors, date: year, venue, doi, url: publicationUrl,
      identity: "verified_published", provenance: "Academic discovery", providers: ["Prepared publisher record"],
      access: "open_access", fullTextStatus: "evidence_indexed", recovered: true },
    evidence: { id: `prepared:${doi}`, sourceId: id, paperId: id, page: location.page ?? null,
      section: location.section, text },
    comparison: { methods, findings, limitations, locator: location.page ? `PDF page ${location.page}` : location.section ?? "" },
  };
}

export const recoveryByFixture: Record<string, RecoveryPaper[]> = {
  rag: [
    indexedPublication("10.18653/v1/2023.emnlp-main.495", "Active Retrieval Augmented Generation",
      "Zhengbao Jiang, Frank F. Xu, Luyu Gao, Zhiqing Sun, Qian Liu, Jane Dwivedi-Yu, Yiming Yang, Jamie Callan, Graham Neubig",
      "2023", "Proceedings of EMNLP", "https://aclanthology.org/2023.emnlp-main.495/", { page: 1 },
      "FLARE achieves superior or competitive performance on all tasks, demonstrating the effectiveness of our method.",
      "Retrieves during generation when the next sentence is uncertain", "Reports competitive or better performance on the evaluated tasks", "Evidence is tied to the selected long-form tasks"),
    indexedPublication("10.18653/v1/2024.acl-long.585", "RAGTruth: A Hallucination Corpus for Developing Trustworthy Retrieval-Augmented Language Models",
      "Cheng Niu, Yuanhao Wu, Juno Zhu, Siliang Xu, KaShun Shum, Randy Zhong, Juntong Song, Tong Zhang",
      "2024", "Proceedings of ACL", "https://aclanthology.org/2024.acl-long.585/", { page: 1 },
      "RAGTruth comprises nearly 18,000 naturally generated responses from diverse LLMs using RAG.",
      "Manually annotates generated responses at response and word level", "Reports unsupported claims even with retrieval", "Results depend on the models, tasks and annotation scheme in the corpus"),
    indexedPublication("10.18653/v1/2025.naacl-long.243", "Fact, Fetch, and Reason: A Unified Evaluation of Retrieval-Augmented Generation",
      "Satyapriya Krishna, Kalpesh Krishna, Anhad Mohananey, Steven Schwarcz, Adam Stambler, Shyam Upadhyay, Manaal Faruqui",
      "2025", "Proceedings of NAACL", "https://aclanthology.org/2025.naacl-long.243/", { page: 1 },
      "We propose FRAMES (Factuality, Retrieval, And reasoning MEasurement Set)",
      "Evaluates factuality, retrieval and reasoning in a single benchmark", "Studies multi-step retrieval and reasoning", "Benchmark results are bounded by the evaluation tasks"),
  ],
  social: [
    indexedPublication("10.1080/02673843.2019.1590851", "A systematic review: the influence of social media on depression, anxiety and psychological distress in adolescents",
      "Betul Keles, Niall McCrae, Annmarie Grealish", "2020", "International Journal of Adolescence and Youth",
      "https://doi.org/10.1080/02673843.2019.1590851", { page: 3 },
      "This systematic review synthesized evidence on the influence of social media use on depression, anxiety and psychological distress in adolescents.",
      "Systematic review of adolescent studies", "Identifies associations across several measures of social media use", "Most included studies were cross-sectional"),
    indexedPublication("10.2196/33450", "Problematic Social Media Use in Adolescents and Young Adults: Systematic Review and Meta-analysis",
      "Holly Shannon, Katie Bush, Paul J. Villeneuve, Kim G.C. Hellemans, Synthia Guimond",
      "2022", "JMIR Mental Health", "https://pmc.ncbi.nlm.nih.gov/articles/PMC9052033/", { section: "Strengths and Limitations" },
      "the results are based on cross-sectional correlational data.",
      "Meta-analysis of correlations from validated problematic-use measures", "Reports associations with depression, anxiety and stress", "The cross-sectional design cannot establish causality"),
    indexedPublication("10.1016/j.eclinm.2018.12.005", "Social Media Use and Adolescent Mental Health: Findings From the UK Millennium Cohort Study",
      "Yvonne Kelly, Afshin Zilanawala, Cara Booker, Amanda Sacker", "2018", "EClinicalMedicine",
      "https://pmc.ncbi.nlm.nih.gov/articles/PMC6537508/", { section: "Abstract — Methods" },
      "Multivariate regression and path models were used to examine associations between social media use and depressive symptoms.",
      "Regression and path models in a UK population cohort", "Reports associations with depressive symptoms and examines potential pathways", "Observational associations cannot by themselves establish causation"),
    indexedPublication("10.1001/jamanetworkopen.2025.11704", "Social Media Use and Depressive Symptoms During Early Adolescence",
      "Jason M. Nagata, Christopher D. Otmar, Joan Shim, Priyadharshini Balasubramanian, Chloe M. Cheng, Elizabeth J. Li, Abubakr A.A. Al-Shoaibi, Iris Y. Shao, Kyle T. Ganson, Alexander Testa, Orsolya Kiss, Jinbo He, Fiona C. Baker",
      "2025", "JAMA Network Open", "https://pmc.ncbi.nlm.nih.gov/articles/PMC12096259/", { section: "Strengths and Limitations" },
      "Limitations include the observational design of the study, leading to susceptibility to residual and unmeasured confounders",
      "Prospective cohort with repeated assessments and cross-lagged models", "Reports within-person associations with subsequent depressive symptoms", "Residual confounding and reporting biases remain possible"),
    indexedPublication("10.1001/jamapediatrics.2024.2078", "Social Media Use and Internalizing Symptoms in Clinical and Community Adolescent Samples: A Systematic Review and Meta-Analysis",
      "Luisa Fassi, Kirsten Thomas, Douglas A. Parry, Amelia Leyland-Craggs, Tamsin J. Ford, Amy Orben",
      "2024", "JAMA Pediatrics", "https://pmc.ncbi.nlm.nih.gov/articles/PMC11197453/", { section: "Abstract — Objective" },
      "To synthesize, quantify, and compare evidence on the association between social media use and internalizing symptoms in adolescent clinical and community samples.",
      "Pooled observational studies and compared clinical and community samples", "Reports positive associations in both settings", "Few included studies focused on clinical populations"),
    indexedPublication("10.1073/pnas.1902058116", "Social media’s enduring effect on adolescent life satisfaction",
      "Amy Orben, Tobias Dienlin, Andrew K. Przybylski", "2019", "Proceedings of the National Academy of Sciences",
      "https://doi.org/10.1073/pnas.1902058116", { section: "Abstract" },
      "We found that social media use is not, in and of itself, a strong predictor of life satisfaction across the adolescent population.",
      "Longitudinal panel study of adolescents in the United Kingdom", "Reports small longitudinal associations with life satisfaction", "Life satisfaction is a distinct outcome from depressive symptoms"),
  ],
};
