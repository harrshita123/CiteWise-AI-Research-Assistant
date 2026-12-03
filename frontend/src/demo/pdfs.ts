import type { Paper } from "../services/papersApi";

export const localPdfs: Record<string, {url: string; sha256: string; paper?: Paper; structure?: string}> = {
  "doi:10.1371/journal.pmed.0020124": {
    url: "/demo/ioannidis-2005.pdf",
    sha256: "ffc1005680cb620eec4c913437dfabbf311b535cfe16cbaeb2faec1f92afc362",
    paper: {
      id: "doi:10.1371/journal.pmed.0020124",
      filename: "Why Most Published Research Findings Are False.pdf",
      status: "ready",
      page_count: 6,
      chunk_count: 1,
      embedding_model: "",
      embedding_dimensions: 0,
      created_at: "2026-11-26T00:00:00Z",
      error: null,
      publication_identity: {
        title: "Why Most Published Research Findings Are False",
        authors: ["John P. A. Ioannidis"],
        year: 2005,
        venue: "PLOS Medicine",
        doi: "10.1371/journal.pmed.0020124",
        abstract: "This methodological essay models how study power, bias and the prior probability of a true relationship affect the credibility of published findings.",
        status: "verified_fulltext",
        source: "PLOS Medicine publisher record and PDF masthead",
        source_url: "https://journals.plos.org/plosmedicine/article?id=10.1371/journal.pmed.0020124",
      },
    },
  },
  "doi:10.3390/bs15050574": {
    "url": "/demo/social-effects.pdf",
    "structure": "social-effects-structure-v1.json",
    "sha256": "25f908ff5470f0bea1df286c0593c013d6d55d000ac8ac6b61391d556c618768",
    "paper": {
      "id": "doi:10.3390/bs15050574",
      "filename": "Effects of Social Media Use on Youth and Adolescent Mental Health: A Scoping Review of Reviews.pdf",
      "status": "ready",
      "page_count": 22,
      "chunk_count": 3,
      "embedding_model": "all-MiniLM-L6-v2",
      "embedding_dimensions": 384,
      "created_at": "2026-11-26T00:00:00Z",
      "error": null,
      "publication_identity": {
        "title": "Effects of Social Media Use on Youth and Adolescent Mental Health: A Scoping Review of Reviews",
        "doi": "10.3390/bs15050574",
        "year": 2025,
        "authors": [
          "Nadine Agyapong-Opoku",
          "Felix Agyapong-Opoku",
          "Andrew James Greenshaw"
        ],
        "venue": "Behavioral Sciences",
        "abstract": "Background: The impact of social media on adolescent mental health has become a critical area of research as social media usage has surged among youth. Despite extensive research, findings on this relationship remain inconsistent, with various studies reporting both negative and positive effects. This scoping review aims to clarify the multifaceted nature of this relationship by analyzing the recent literature. Objective: This review aims to analyze the current evidence regarding the effects of social media use on adolescent mental health, identify consistent patterns and discrepancies in the findings, identify gaps in our knowledge, and highlight opportunities for further research. Methods: A scoping review was conducted following Arksey and O'Malley's five-stage approach. Searches were performed in PubMed, MEDLINE, Web of Science, and Scopus for articles published between July 2020 and July 2024. Inclusion criteria were systematic reviews, umbrella reviews, narrative reviews, and meta-analyses written in English focusing on youth/adolescents' mental health and social media. The search strategy identified 1005 articles, of which 43 relevant articles survived the reviewer selection process, from which data were extracted and analyzed to inform this review. Results: The majority of studies linked social media use to adverse mental health outcomes, particularly depression and anxiety. However, the relationship was complex, with evidence suggesting that problematic use and passive consumption of social media were most strongly associated with adverse effects. In contrast, some studies highlighted positive aspects, including enhanced social support and reduced isolation. The mental health impact of social media use, specifically during the COVID-19 pandemic, was mixed, with the full range of neutral, negative, and positive effects reported. Conclusions: The nature of social media's impact on adolescent mental health is highly individualistic and influenced by moderating factors. This review supports the notion that social media's effects on adolescent mental health can be context specific and may be shaped by patterns of usage. A focus on longitudinal studies in future research will be useful for us to understand long-term effects and develop targeted interventions in this context. Enhancing digital literacy and creating supportive online environments are essential to maximizing the benefits of social media while mitigating its risks.",
        "status": "verified_fulltext",
        "source_url": "https://doi.org/10.3390/bs15050574",
        "source": "Bundled publisher PDF masthead"
      }
    }
  },
  "doi:10.3390/bs13060475": {
    "url": "/demo/social-depression.pdf",
    "sha256": "4087a55ec5f1846012cfb0c29fabbbacf79326628fb9a2cfd5b70761d6147e18",
    "paper": {
      "id": "doi:10.3390/bs13060475",
      "filename": "Social Media Use and Depression in Adolescents: A Scoping Review.pdf",
      "status": "ready",
      "page_count": 16,
      "chunk_count": 0,
      "embedding_model": "all-MiniLM-L6-v2",
      "embedding_dimensions": 384,
      "created_at": "2026-11-26T00:00:00Z",
      "error": null,
      "publication_identity": {
        "title": "Social Media Use and Depression in Adolescents: A Scoping Review",
        "doi": "10.3390/bs13060475",
        "year": 2023,
        "authors": [
          "Layan Azem",
          "Rafaa Al Alwani",
          "Augusto Lucas",
          "Balqes Alsaadi",
          "Gilbert Njihia Muchori",
          "Bushra Bibi",
          "Mahmood Saleh Alzubaidi",
          "Mowafa Said Househ"
        ],
        "venue": "Behavioral Sciences",
        "abstract": "This scoping review aimed to investigate the association between depression and social media use among adolescents. The study analyzed 43 papers using five databases to identify articles published from 2012 to August 2022. The results revealed a connection between social media use and depression, as well as other negative outcomes such as anxiety, poor sleep, low self-esteem, and social and appearance anxiety. Surveys were the most used study strategy, with multiple common scales applied to assess depression, social media use, and other factors such as self-esteem and sleep quality. Among the studies, eight reported that females who use social media showed higher depression symptoms than males. This scoping review provides an overview of the current literature on the relationship between social media use and depression among adolescents. The findings emphasize the importance of monitoring social media use and providing support for individuals struggling with depression. However, more research is needed to better understand the factors contributing to this relationship and to develop more standardized assessment methods.",
        "status": "verified_fulltext",
        "source_url": "https://doi.org/10.3390/bs13060475",
        "source": "Bundled publisher PDF masthead"
      }
    }
  },
  "neves-2022": {
    "url": "/demo/neves-2022.pdf",
    "sha256": "4eddb46722638638935cb8a7954867f348d2aa39501454cb3d21ef25d4fced20"
  }
};
