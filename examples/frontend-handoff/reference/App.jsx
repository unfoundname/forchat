import React, { useEffect, useState } from "react";
import design from "./design-handoff.json";

export default function App() {
  const [status, setStatus] = useState("loading");
  const [items, setItems] = useState([]);
  const labels = design.components.results;

  async function loadQueue() {
    setStatus("loading");
    try {
      const response = await fetch("/api/queue");
      if (!response.ok) throw new Error("Queue API error");
      const { items: records } = await response.json();
      setItems(records);
      setStatus(records.length ? "ready" : "empty");
    } catch {
      setStatus("error");
    }
  }

  useEffect(() => { void loadQueue(); }, []);

  return (
    <main className="board">
      <section id="filters">
        <button id="apply-filter" type="button" onClick={loadQueue} disabled={status === "loading"}>
          应用筛选
        </button>
      </section>
      <section id="results" aria-live="polite">
        <p>{labels[status]}</p>
        {status === "error" && <button id="retry" type="button" onClick={loadQueue}>重试</button>}
        {status === "ready" && <ul>{items.map(item => <li key={item.id}>{item.label}</li>)}</ul>}
      </section>
    </main>
  );
}
