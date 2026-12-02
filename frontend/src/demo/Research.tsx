import { useState } from "react";
import questions from "./questions.json";
import { sample } from "./App";

export default function Research() {
  const [question, setQuestion] = useState("");
  const [submitted, setSubmitted] = useState("");
  const [citation, setCitation] = useState(false);
  const normalize = (value: string) => value.trim().toLowerCase().replace(/[?!.]+$/, "");
  const match = questions.find(item => normalize(item.question) === normalize(submitted));
  function ask(value: string) { setQuestion(value); setSubmitted(value); setCitation(false); }
  return <div className="demo-page demo-research"><h1>Ask your paper</h1><p>{sample}</p>
    <section className="demo-card"><h2>Prepared questions</h2><div className="demo-question-list">
      {questions.map(item => <button className="demo-button" key={item.question} onClick={() => ask(item.question)}>{item.question}</button>)}
    </div></section>
    {submitted && <article className="demo-card" aria-live="polite"><h2>{submitted}</h2>
      {match ? <><span className="demo-badge">Prepared answer</span><p>{match.answer} <button className="demo-pill" onClick={() => setCitation(!citation)} aria-expanded={citation}>PDF page {match.page}</button></p>
        {citation && <div className="demo-source"><blockquote>{match.excerpt}</blockquote>
          <a href={`/demo/neves-2022.pdf#page=${match.page}`} target="_blank" rel="noreferrer">Open the source page ↗</a></div>}</>
        : <p>This question has no prepared answer. Choose one of the questions above.</p>}
    </article>}
    <form className="demo-composer" onSubmit={event => { event.preventDefault(); if (question.trim()) ask(question); }}>
      <input aria-label="Ask a question" value={question} onChange={event => setQuestion(event.target.value)} placeholder="Ask a prepared question…" />
      <button className="demo-primary" disabled={!question.trim()}>Ask</button>
    </form>
  </div>;
}
