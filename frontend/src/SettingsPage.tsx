import { useEffect, useState, type FormEvent } from "react";
import {
  api,
  base,
  Icon,
  settingsPath,
  type Defaults,
  type PageProps,
  type Settings,
} from "./workspace";

export function SettingsPage({
  ctx,
  reload,
  onSettings,
}: {
  ctx: PageProps;
  reload: () => Promise<void>;
  onSettings: (s: Settings) => void;
}) {
  const { workspace: w, collection, settings, token } = ctx;
  const [values, setValues] = useState<Defaults | null>(
    settings?.defaults ?? null,
  );
  const [name, setName] = useState(w.name),
    [collectionName, setCollectionName] = useState(
      w.collections.find((c) => c.id === collection)?.name ?? "",
    );
  const [busy, setBusy] = useState(""),
    [message, setMessage] = useState(""),
    [error, setError] = useState("");
  useEffect(() => {
    setValues(settings?.defaults ?? null);
  }, [settings?.revision]);
  // Operator profiles can change independently of the workspace's saved revision.
  const profiles = settings?.profiles;
  useEffect(() => {
    if (!profiles) return;
    setValues((draft) => {
      if (!draft) return draft;
      const next = { ...draft };
      if (
        next.embedding_profile &&
        !profiles.embeddings.includes(next.embedding_profile)
      ) {
        next.embedding_profile = null;
        next.strategy = "lexical";
      }
      if (
        next.generation_profile &&
        !profiles.generators.includes(next.generation_profile)
      )
        next.generation_profile = null;
      if (
        next.reranker_profile &&
        !profiles.rerankers.includes(next.reranker_profile)
      )
        next.reranker_profile = null;
      return next;
    });
  }, [profiles]);
  const activeCollectionName =
    w.collections.find((c) => c.id === collection)?.name ?? "";
  useEffect(() => {
    setName(w.name);
  }, [w.name]);
  useEffect(() => {
    setCollectionName(activeCollectionName);
  }, [activeCollectionName]);
  const endpoint = base(w.id);
  function update<K extends keyof Defaults>(k: K, v: Defaults[K]) {
    setValues((prev) => (prev ? { ...prev, [k]: v } : null));
  }
  async function submit(e: FormEvent, task: string) {
    e.preventDefault();
    if (!w.can_admin || busy) return;
    setError("");
    setMessage("");
    setBusy(task);
    try {
      if (task === "defaults" && settings && values) {
        if (values.chunk_overlap >= values.chunk_size)
          throw new Error("Overlap must be smaller than chunk size.");
        if (values.strategy !== "lexical" && !values.embedding_profile)
          throw new Error(
            "Select an embedding model for semantic or hybrid retrieval.",
          );
        const saved = await api<Settings>(
          token,
          settingsPath(w.id, collection),
          {
            method: "PUT",
            body: JSON.stringify({
              expected_revision: settings.revision,
              defaults: values,
            }),
          },
        );
        onSettings(saved);
      } else {
        await api(
          token,
          task === "workspace"
            ? endpoint
            : endpoint + "/collections/" + encodeURIComponent(collection),
          {
            method: "PUT",
            body: JSON.stringify({
              name: task === "workspace" ? name.trim() : collectionName.trim(),
            }),
          },
        );
        await reload();
      }
      setMessage(
        task === "defaults"
          ? "Configuration saved."
          : task === "workspace"
            ? "Workspace name saved."
            : "Collection name saved.",
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : "The update failed.");
    } finally {
      setBusy("");
    }
  }
  const disabled = !w.can_admin || Boolean(busy);
  return (
    <div className="settings-page">
      <div className="page-intro">
        <div>
          <h1>Settings</h1>
          <p>Manage workspace labels and defaults for new requests.</p>
        </div>
      </div>
      {!w.can_admin && (
        <div className="notice">
          <Icon name="lock" /> View only. Your workspace administrator manages
          these settings.
        </div>
      )}
      {error && (
        <div className="notice error" role="alert">
          {error}{" "}
          <button
            className="soft-btn"
            onClick={() =>
              void reload().catch((e) => setError(String(e.message)))
            }
          >
            Reload settings
          </button>
        </div>
      )}
      {message && (
        <p className="notice" role="status">
          {message}
        </p>
      )}
      <section className="data-panel settings-section">
        <div className="eyebrow section-kicker">Directory</div>
        <h2>Workspace and collection</h2>
        <form onSubmit={(e) => void submit(e, "workspace")}>
          <label>
            Workspace name
            <input
              required
              maxLength={120}
              value={name}
              onChange={(e) => setName(e.target.value)}
              disabled={disabled}
            />
          </label>
          <button
            className="soft-btn"
            disabled={disabled || !name.trim() || name.trim() === w.name}
          >
            Save workspace name
          </button>
        </form>
        {collection && (
          <form onSubmit={(e) => void submit(e, "collection")}>
            <label>
              Collection name
              <input
                required
                maxLength={120}
                value={collectionName}
                onChange={(e) => setCollectionName(e.target.value)}
                disabled={disabled}
              />
            </label>
            <button
              className="soft-btn"
              disabled={
                disabled ||
                !collectionName.trim() ||
                collectionName.trim() ===
                  w.collections.find((c) => c.id === collection)?.name
              }
            >
              Save collection name
            </button>
          </form>
        )}
        <p className="field-note">
          Workspace and collection access follows operator-issued grants.
        </p>
      </section>
      {settings && values ? (
        <form
          className="data-panel settings-section"
          onSubmit={(e) => void submit(e, "defaults")}
        >
          <div className="panel-heading">
            <div>
              <div className="eyebrow section-kicker">Configuration</div>
              <h2>Request defaults</h2>
            </div>
            <code>Revision {settings.revision}</code>
          </div>
          <fieldset disabled={disabled}>
            <legend className="sr-only">
              Retrieval, model and chunking settings
            </legend>
            <div className="form-grid">
              <label>
                Retrieval strategy
                <select
                  value={values.strategy}
                  onChange={(e) =>
                    update("strategy", e.target.value as Defaults["strategy"])
                  }
                >
                  <option value="lexical">Lexical</option>
                  <option value="semantic">Semantic</option>
                  <option value="hybrid">Hybrid</option>
                </select>
              </label>
              <label>
                Result limit
                <input
                  type="number"
                  min={1}
                  max={100}
                  required
                  value={values.limit}
                  onChange={(e) => update("limit", Number(e.target.value))}
                />
              </label>
              {(
                [
                  ["embedding_profile", "embeddings", "Embedding model"],
                  ["generation_profile", "generators", "Generation model"],
                  ["reranker_profile", "rerankers", "Reranking model"],
                ] as const
              ).map(([field, list, label]) => (
                <label key={field}>
                  {label}
                  <select
                    value={values[field] ?? ""}
                    onChange={(e) => update(field, e.target.value || null)}
                  >
                    <option value="">None selected</option>
                    {settings.profiles[list].map((s) => (
                      <option key={s}>{s}</option>
                    ))}
                  </select>
                </label>
              ))}
              <label>
                Chunking strategy
                <select
                  value={values.chunk_strategy}
                  onChange={(e) =>
                    update(
                      "chunk_strategy",
                      e.target.value as Defaults["chunk_strategy"],
                    )
                  }
                >
                  <option value="fixed">Fixed length</option>
                  <option value="word">Word boundaries</option>
                </select>
              </label>
              <label>
                Chunk size (characters)
                <input
                  type="number"
                  min="1"
                  max="8192"
                  required
                  value={values.chunk_size}
                  onChange={(e) => update("chunk_size", Number(e.target.value))}
                />
              </label>
              <label>
                Chunk overlap (characters)
                <input
                  type="number"
                  min="0"
                  max={values.chunk_size - 1}
                  required
                  value={values.chunk_overlap}
                  onChange={(e) =>
                    update("chunk_overlap", Number(e.target.value))
                  }
                />
              </label>
            </div>
          </fieldset>
          <button
            className="primary-btn"
            disabled={
              disabled ||
              JSON.stringify(settings.defaults) === JSON.stringify(values)
            }
          >
            {busy === "defaults" ? "Saving…" : "Save configuration"}
          </button>
        </form>
      ) : (
        <div className="notice">Workspace configuration is unavailable.</div>
      )}
    </div>
  );
}
