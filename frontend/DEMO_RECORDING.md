# CiteWise recording demo

Build the isolated recording branch with `npm ci && npm run build` from this directory, then run
`npm run preview`. This uses the actual frontend snapshot, a fail-closed local API adapter,
bundled PDFs, and versioned browser storage. The Reset workspace control clears the recording workspace.
Deploy only the generated static output to the existing Vercel demo project `citewise-mentor-demo`.

## Recording path

The demo opens on the real CiteWise homepage. Explore workspace leads to Welcome to CiteWise (`/demo-mode`); Open workspace
opens the Dashboard, and Back to home returns to the homepage.

1. Open the demo workspace. In Library, open the Neves et al. paper and select Ask this paper.
2. Ask “How many published findings were used per simulation?” and open the page 14 evidence.
   Two other prepared choices are “How did the authors simulate each experiment?” and
   “How were continuous and dichotomous effects modeled differently?”
3. In Research Studio, select Start New Research and enter “Retrieval-augmented generation for
   reducing factual errors in large language models”. Analyze the topic, continue to Research,
   approve the prepared sources and generate the manuscript in Write.
4. Open a section evidence popover, then visit Review & Export. The manuscript has 13 sections,
   four verified references and a literature comparison table.
5. In Library, open “Effects of Social Media Use on Youth and Adolescent Mental Health:
   A Scoping Review of Reviews”. Choose Write Similar Research Paper and Use This Topic.
   The prepared comparative narrative review has 12 sections and two verified references.
6. Download a PDF and Markdown from each project. Both also offer DOCX, LaTeX, BibTeX and a
   source archive. Edited text is included in Markdown. Other formats offer the prepared
   original when manuscript content, disclosure, citation style or accepted visuals change.

Both manuscripts use offline editorial review records. The percentages are calculated by the
product's confidence code from those records. The adolescent mental-health citations point to
the original bundled publisher PDFs. The RAG manuscript uses retained passages and previously
verified identities, including two preprints. The manuscript review is distinct from the
author-review confirmation, which remains available to the recorder.

Source-selection diagram suggestions and accepted literature comparison tables use project
records. Creating new figure files, open-ended LLM actions and processing arbitrary new
documents are outside the recording dataset.

## Regenerating export artifacts

Run `render-recording-exports.py` with the backend virtual environment, backend directory on
`PYTHONPATH`, and local pdfLaTeX and BibTeX available. The script uses the real backend
formatters without starting a server or calling providers. The recorded LaTeX bibliography
uses citation order so its numbering agrees with the DOCX and Markdown.

## External research Q&A

Open the Neves paper in Research. Use the actual recommendation cards or enter one of these prompts:

- “Where did Goodman and Greenland disagree with Ioannidis in the 2007 exchange?” shows the disagreement with separately attributed external citations.
- “What did Ioannidis say in his reply about significant p-values near 0.05?” uses only the published reply.
- “How does Neves’s effect-size threshold differ from the p-value threshold discussed by Ioannidis?” shows evidence from the selected PDF and from the published reply.
- “How did the simulations define true effects, and what was the false-positive rate at my institution?” shows a partial answer and identifies the missing evidence.
- Ask “How were continuous and dichotomous effects modeled differently?” to reveal “Why would that threshold matter?” as a contextual follow-up.

The current product checks PDF evidence first and allows external fallback by default. The recording
adapter honors this existing request flag and replays prepared results without contacting a search
service. The source links identify the original publications. Opening a DOI explicitly navigates to the
publisher. For other questions, the demo reports when a prepared answer is unavailable.

## Library deletion example

Use **Why Most Published Research Findings Are False.pdf** by John P. A. Ioannidis,
PLOS Medicine (2005), six pages. Select **Delete**, cancel once to show the confirmation,
then confirm. **Reset workspace** restores it and resets browser edits in the workspace.
The example question is “What does the Type I error rate represent in this model?”

## Exact Library inputs

**Neves et al. (2022) - Continuous universe.pdf**

- Which factors led to more false positives in the simulations?
- How did the authors simulate each experiment?
- How were continuous and dichotomous effects modeled differently?
- Why would that threshold matter? (Use immediately after the preceding comparison.)
- Why should the effect size threshold matter when interpreting true effects?
- What assumptions limit how broadly the results apply?
- How many published findings were used per simulation?
- Where did Goodman and Greenland disagree with Ioannidis in the 2007 exchange?
- What did Ioannidis say in his reply about significant p-values near 0.05?
- How does Neves’s effect-size threshold differ from the p-value threshold discussed by Ioannidis?
- How did the simulations define true effects, and what was the false-positive rate at my institution?
- What was the false-positive rate at my institution in 2025? (Type this to demonstrate insufficient evidence.)

**Effects of Social Media Use on Youth and Adolescent Mental Health: A Scoping Review of Reviews.pdf**

- Which patterns of social media use were most strongly associated with adverse outcomes?
- Did the review also find any potential benefits of social media use?

**Social Media Use and Depression in Adolescents: A Scoping Review.pdf**

- How many papers did the adolescent depression scoping review analyze?

## Recording the complete writing flows

For **Start New Research**, select the prepared topic **Retrieval-augmented generation for reducing
factual errors in large language models**, then click **Analyze topic**. This is the sole complete
prepared Start New manuscript. Continue through source approval, **Approve and open manuscript**,
and **Generate Full Manuscript**. The editor fills 13 sections. Review shows four verified references.

For **Write Similar Paper**, select **Effects of Social Media Use on Youth and Adolescent
Mental Health: A Scoping Review of Reviews.pdf** in Library. If you removed it, download and upload the
[exact bundled PDF](https://citewise-research-demo.vercel.app/demo/social-effects.pdf).
Open **View PDF**, then use the single **Write Similar Paper** action directly above the
viewer. In Studio, select **Social media use and adolescent mental health: a narrative review of depression
and anxiety measures** with **Use This Topic**. Review the brief and click **Continue to research**.
Under **Research tools → Reference paper structure → Advanced Template Trace**, see the reference
headings and excerpt page links. Approve the remaining recommended source, then **Approve and open
manuscript → Generate Full Manuscript**. The generated comparative narrative review has 12 sections
and two verified references.

In **Write**, open an evidence percentage or its information button. For **Review & Export**, open
**Suggested figures and tables** to inspect the included literature comparison table. For the prepared
**Source selection** diagram, choose **Edit and preview → Create figure → Add to manuscript export**.
Choose **PDF** to show the illustrated manuscript or **Source archive** to get the TeX, references
and image together. The demo can replay this diagram with its original labels and counts.

Return through the **Research Studio** link and select the title in **My Research Projects** to reopen
the saved manuscript. Use the sidebar **Reset workspace** only when you want to clear edits and restart.

## Recording evidence recovery

In Research, open the Evidence section. Use **Find more accessible sources** for a manual replay,
or enable **Automatically find and approve relevant open-access sources when coverage is low**.
The prepared source, publication, passage and comparison records become part of the saved project.
Repeating the manual action after the available sources have been added shows an explicit demo
limit. Recovery expands the research context without rewriting or changing the reviewed manuscript’s
citations. The existing indexed source target remains eight for a review. Both recording fixtures reach that target after recovery.

Additional passages were checked against the ACL Anthology versions of [FLARE](https://aclanthology.org/2023.emnlp-main.495/),
[RAGTruth](https://aclanthology.org/2024.acl-long.585/) and [FRAMES](https://aclanthology.org/2025.naacl-long.243/),
the publisher version of [Keles et al.](https://doi.org/10.1080/02673843.2019.1590851), and the
full text of [Shannon et al.](https://pmc.ncbi.nlm.nih.gov/articles/PMC9052033/),
[Kelly et al.](https://pmc.ncbi.nlm.nih.gov/articles/PMC6537508/) and
[Nagata et al.](https://pmc.ncbi.nlm.nih.gov/articles/PMC12096259/),
[Fassi et al.](https://pmc.ncbi.nlm.nih.gov/articles/PMC11197453/), and
[Orben et al.](https://doi.org/10.1073/pnas.1902058116).
The demo bundles their prepared evidence records. Opening an original publisher link explicitly leaves the demo.

### Recording manuscript generation

Use **Generate Full Manuscript** once. The demo reveals the saved text in
dependency order, saves each completed section, and then loads its saved
evidence checks. The Abstract is written after the main sections; Keywords
and References come from the prepared project. Use **Skip animation** to
load the remaining sections immediately. The assistant starts collapsed.

Coverage badges show both the percentage and the number of directly
supported statements. Both reviewed fixtures have sections where all assessed
statements were supported; the demo does not alter scores for visual variety.
An alternate rewrite or expansion is offered only when corresponding reviewed
text exists. Edited files can still be downloaded as Markdown.

### Full Research Studio recording

1. In **Library**, choose the prepared discovery search **DuetRAG** or **social media**.
   To demonstrate PDF reading and external research, select the Neves paper, open its
   viewer, and use **Ask this paper**.
2. For **Start New Research**, choose **Retrieval-augmented generation for reducing
   factual errors in large language models**. For **Build on Existing Research**, open
   **Effects of Social Media Use on Youth and Adolescent Mental Health: A Scoping
   Review of Reviews** from the Library and choose **Write Similar Paper**.
3. Continue through Research, approve the sources, and choose **Generate Full
   Manuscript**. Leave the animation running to demonstrate saved section progress.
4. In Write, select **Introduction** and open the assistant. Use **Improve writing**,
   **Rewrite section**, or **Expand section** to preview a revision. **Apply changes**
   saves a new section version, and **Discard** keeps the current text. Restore an
   applied revision under **Section review and versions**.
5. Under **Evidence and research**, compare the studies, identify missing information,
   highlight a passage to explain it, or find additional prepared research. Try
   **How do the two main studies differ?**, **What limits the conclusions we can draw?**,
   or **What should a follow-up study measure?**. Open **Supporting sources** to read
   the retained passages. Typed questions outside these examples receive a limitation
   message with the same suggested questions.
6. Open **Review practice: claims about social media and adolescent mental health**
   from Research Studio to demonstrate draft-only export. In **Comparative Analysis**,
   the coverage badge shows 2 of 5 assessed statements supported, with one additional
   statement unchecked. Use the cleared manuscripts for final exports.
7. Fresh projects use the expanded reviewed manuscripts. Earlier saved projects
   and user edits are preserved. After editing, Markdown includes the current
   document. Other formats can download the clearly labeled original prepared file.
