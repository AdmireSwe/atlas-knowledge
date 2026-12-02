import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { checkApiHealth, healthPath } from "./health";
import "./style.css";

type Status = "Checking" | "Connected" | "Unavailable";

function App() {
  const [status, setStatus] = useState<Status>("Checking");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(5000)]);
    void checkApiHealth(signal).then((healthy) => {
      if (!controller.signal.aborted) setStatus(healthy ? "Connected" : "Unavailable");
    });
    return () => controller.abort();
  }, [attempt]);

  function retry() {
    setStatus("Checking");
    setAttempt((previous) => previous + 1);
  }

  return (
    <>
      <header className="masthead">
        <span className="brand"><strong>ATLAS</strong> Knowledge</span>
        <span className="milestone">M3 · Reranking and grounded generation</span>
      </header>
      <main>
        <h1>Development environment</h1>
        <p className="intro">Check the connection between this client and the ATLAS Knowledge API.</p>
        <section aria-labelledby="connection">
          <div className="service">
            <h2 id="connection">API connection</h2>
            <code>GET {healthPath}</code>
          </div>
          <div className="controls">
            <span className="status" data-state={status} role="status">{status}</span>
            <button type="button" disabled={status === "Checking"} onClick={retry}>Check again</button>
          </div>
        </section>
      </main>
    </>
  );
}

const root = document.getElementById("root");
if (!root) throw new Error("Missing application root.");
createRoot(root).render(<StrictMode><App /></StrictMode>);
