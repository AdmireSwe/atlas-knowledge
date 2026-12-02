import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";

import {
  api,
  ApiError,
  Icon,
  observeWorkspaceAccess,
  settingsPath,
  type PageProps,
  type Session,
  type Settings,
  type SourceRef,
  type Workspace,
} from "./workspace";
import { Overview } from "./Overview";
import { Documents, SourceInspector } from "./documents/Documents";
import { Research } from "./research/Research";
import { Evaluations } from "./evaluations/Evaluations";
import { SettingsPage } from "./SettingsPage";
import { checkApiHealth } from "./health";

const pages = {
  overview: ["Overview", "overview"],
  documents: ["Documents", "folder"],
  research: ["Research", "search"],
  evaluations: ["Evaluations", "chart"],
  settings: ["Settings", "sliders"],
} as const;
type Page = keyof typeof pages;
const publicWorkspace: Workspace = {
  id: "",
  name: "Field Manual",
  collections: [],
  can_admin: false,
};
function currentPage(): Page {
  const hash = window.location.hash.slice(1).toLowerCase();
  return Object.hasOwn(pages, hash) ? (hash as Page) : "overview";
}
function go(p: Page) {
  window.location.hash = p;
}
function AtlasMark() {
  return (
    <span className="atlas-mark" aria-hidden="true">
      <i />
      <b />
    </span>
  );
}
function Health() {
  const [status, setStatus] = useState("Checking"),
    [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const c = new AbortController();
    // React may dispose and restart the effect synchronously in development.
    queueMicrotask(async () => {
      if (c.signal.aborted) return;
      const ok = await checkApiHealth(
        AbortSignal.any([c.signal, AbortSignal.timeout(5000)]),
      );
      if (!c.signal.aborted) setStatus(ok ? "Connected" : "Unavailable");
    });
    return () => c.abort();
  }, [attempt]);
  return (
    <div className="health">
      <span className={"health-light " + status.toLowerCase()} />
      <div>
        <span className="health-label">API connection</span>
        <span role="status">{status}</span>
      </div>
      <button
        title="Check again"
        aria-label="Check again"
        onClick={() => {
          setStatus("Checking");
          setAttempt((i) => i + 1);
        }}
        disabled={status === "Checking"}
      >
        <Icon name="refresh" size={14} />
      </button>
    </div>
  );
}
function Modal({
  title,
  children,
  onClose,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current;
    d?.showModal();
    return () => d?.close();
  }, []);
  return (
    <dialog
      className="shell-modal"
      ref={ref}
      aria-label={title}
      onCancel={onClose}
    >
      <div className="modal-top">
        <span className="eyebrow">Atlas Knowledge</span>
        <button
          className="icon-btn"
          onClick={onClose}
          aria-label="Close dialog"
        >
          <Icon name="close" />
        </button>
      </div>
      <h2>{title}</h2>
      {children}
    </dialog>
  );
}
function Connect({
  onDone,
  onClose,
}: {
  onDone: (token: string, session: Session) => void;
  onClose: () => void;
}) {
  const [val, setVal] = useState(""),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!val.trim() || busy) return;
    setBusy(true);
    setError("");
    const c = new AbortController();
    controller.current = c;
    try {
      const session = await api<Session>(val.trim(), "/api/v1/session", {
        signal: c.signal,
      });
      if (!c.signal.aborted) onDone(val.trim(), session);
    } catch (e) {
      if (!c.signal.aborted)
        setError(e instanceof Error ? e.message : "Unable to connect.");
    } finally {
      if (!c.signal.aborted) setBusy(false);
    }
  }
  return (
    <Modal title="Connect workspace" onClose={onClose}>
      <p>
        Use your operator-issued credential to open your authorized workspaces.
      </p>
      <form onSubmit={(e) => void submit(e)}>
        <label>
          Access token
          <input
            autoFocus
            autoComplete="off"
            type="password"
            maxLength={1024}
            required
            value={val}
            onChange={(e) => setVal(e.target.value)}
          />
        </label>
        {error && (
          <p role="alert" className="field-error">
            {error}
          </p>
        )}
        <button className="primary-btn" disabled={busy || !val.trim()}>
          {busy ? "Connecting…" : "Connect"}
          <Icon name="arrow-right" size={15} />
        </button>
      </form>
      <small>
        <Icon name="lock" size={13} /> Credentials stay in this tab’s memory.
      </small>
    </Modal>
  );
}

export function App() {
  const [page, setPage] = useState<Page>(currentPage),
    [mobile, setMobile] = useState(false),
    [connect, setConnect] = useState(false);
  const [auth, setAuth] = useState<{ token: string; session: Session } | null>(
    null,
  );
  const [ws, setWs] = useState(""),
    [collection, setCol] = useState(""),
    [settings, setSettings] = useState<Settings | null>(null);
  const [problem, setProblem] = useState(""),
    [source, setSource] = useState<SourceRef | null>(null);
  const [sessionProblem, setSessionProblem] = useState("");
  const [loadKey, setLoadKey] = useState(0);
  const [theme, setTheme] = useState<"light" | "dark">(() => {
    try {
      return localStorage.getItem("atlas.theme") === "dark" ? "dark" : "light";
    } catch {
      return "light";
    }
  });
  const workspace =
    auth?.session.workspaces.find((w) => w.id === ws) ?? publicWorkspace;
  const token = auth?.token ?? "";
  const epoch = useRef(0);
  const requestEpoch = epoch.current;
  const stateRef = useRef({ token, ws, collection });
  stateRef.current = { token, ws, collection };
  const sidebarRef = useRef<HTMLElement>(null),
    toggleRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const onHash = () => {
      setPage(currentPage());
      setMobile(false);
      setSource(null);
      window.scrollTo(0, 0);
      requestAnimationFrame(() =>
        document.getElementById("main-content")?.focus({ preventScroll: true }),
      );
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  useEffect(() => {
    document.title = pages[page][0] + " · ATLAS Knowledge";
  }, [page]);
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      localStorage.setItem("atlas.theme", theme);
    } catch {
      /* private mode */
    }
  }, [theme]);
  useEffect(() => {
    if (!mobile) return;
    const nav = sidebarRef.current;
    const els = () =>
      Array.from(
        nav?.querySelectorAll<HTMLElement>(
          "button:not(:disabled),a[href],select",
        ) ?? [],
      ).filter((e) => e.offsetParent !== null);
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    els()[0]?.focus();
    function key(e: KeyboardEvent) {
      const list = els();
      if (e.key === "Escape") {
        setMobile(false);
        toggleRef.current?.focus();
      } else if (e.key === "Tab" && list.length) {
        const target = e.shiftKey ? list[0] : list.at(-1);
        if (document.activeElement === target) {
          e.preventDefault();
          (e.shiftKey ? list.at(-1) : list[0])?.focus();
        }
      }
    }
    const media = window.matchMedia("(min-width: 821px)");
    const change = () => {
      if (media.matches) setMobile(false);
    };
    media.addEventListener("change", change);
    document.addEventListener("keydown", key);
    return () => {
      document.body.style.overflow = previous;
      document.removeEventListener("keydown", key);
      media.removeEventListener("change", change);
    };
  }, [mobile]);
  function invalidateScope() {
    epoch.current++;
    setSource(null);
    setSettings(null);
    setProblem("");
  }
  function selectWorkspace(w: Workspace) {
    invalidateScope();
    setWs(w.id);
    setCol(w.collections[0]?.id ?? "");
    setMobile(false);
  }
  function selectCollection(id: string) {
    if (id === collection) return;
    invalidateScope();
    setCol(id);
  }
  function logout() {
    setAuth(null);
    setSessionProblem("");
    selectWorkspace(publicWorkspace);
    go("overview");
  }
  function expireSession() {
    setAuth(null);
    selectWorkspace(publicWorkspace);
    setSessionProblem(
      "Your credential has expired or was revoked. Reconnect to continue.",
    );
  }
  function suspendSession(token: string, message: string) {
    invalidateScope();
    setAuth({ token, session: { principal: "", workspaces: [] } });
    setSessionProblem(message);
  }
  useLayoutEffect(() => {
    if (!token || !workspace.id) return;
    return observeWorkspaceAccess(token, (status) => {
      if (epoch.current !== requestEpoch) return;
      if (status === 401) expireSession();
      else
        suspendSession(
          token,
          "Access was denied. Recheck your session to load its current grants.",
        );
    });
  }, [token, workspace.id, requestEpoch]);
  const refreshNumber = useRef(0);
  const refresh = useCallback(async () => {
    if (!token) return;
    const startedEpoch = epoch.current;
    const request = ++refreshNumber.current;
    const isCurrent = () =>
      startedEpoch === epoch.current &&
      request === refreshNumber.current &&
      stateRef.current.token === token &&
      stateRef.current.ws === ws &&
      stateRef.current.collection === collection;
    try {
      const s = await api<Session>(token, "/api/v1/session");
      if (!isCurrent()) return;
      setAuth({ token, session: s });
      setSessionProblem("");
      const w = s.workspaces.find((x) => x.id === ws);
      if (!w) {
        selectWorkspace(s.workspaces[0] ?? publicWorkspace);
        return;
      }
      const nextCollection = w.collections.some((c) => c.id === collection)
        ? collection
        : (w.collections[0]?.id ?? "");
      if (
        s.principal !== auth?.session.principal ||
        s.role !== auth?.session.role ||
        w.scope_revision !== workspace.scope_revision ||
        w.can_admin !== workspace.can_admin ||
        w.can_write !== workspace.can_write ||
        nextCollection !== collection
      ) {
        invalidateScope();
        setCol(nextCollection);
      }
      setLoadKey((k) => k + 1);
    } catch (e) {
      if (!isCurrent()) return;
      if (e instanceof ApiError && e.status === 401) {
        expireSession();
      } else {
        const detail =
          e instanceof Error ? e.message : "The service is unavailable.";
        suspendSession(token, "Unable to verify your session. " + detail);
      }
      throw e;
    }
  }, [
    token,
    ws,
    collection,
    auth?.session.principal,
    auth?.session.role,
    workspace.scope_revision,
    workspace.can_admin,
    workspace.can_write,
  ]);
  useEffect(() => {
    if (!token) return;
    const active = () => {
      if (document.visibilityState === "visible")
        void refresh().catch(() => {});
    };
    const timer = window.setInterval(active, 60000);
    document.addEventListener("visibilitychange", active);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", active);
    };
  }, [token, refresh]);
  useEffect(() => {
    if (!token || !workspace.id) return;
    const c = new AbortController();
    const startedEpoch = epoch.current;
    const isCurrent = () => !c.signal.aborted && epoch.current === startedEpoch;
    setProblem("");
    api<Settings>(token, settingsPath(workspace.id, collection), {
      signal: c.signal,
    })
      .then((d) => {
        if (isCurrent())
          setSettings((previous) =>
            previous && previous.revision > d.revision ? previous : d,
          );
      })
      .catch((e) => {
        if (isCurrent()) {
          setSettings(null);
          setProblem(e.message);
        }
      });
    return () => c.abort();
  }, [token, workspace.id, collection, loadKey]);
  const ctx: PageProps = {
    token: workspace.id ? token : "",
    workspace,
    collection: workspace.id ? collection : "",
    settings,
    onSource: setSource,
  };
  const link = (p: Page) => (
    <a
      key={p}
      href={"#" + p}
      onClick={() => setMobile(false)}
      className={"nav-item " + (page === p ? "active" : "")}
      aria-current={page === p ? "page" : undefined}
    >
      <Icon name={pages[p][1]} size={18} />
      {pages[p][0]}
      {page === p && <span className="nav-active-dot" />}
    </a>
  );
  const protectedPage = page !== "overview" && page !== "evaluations";
  const active = !protectedPage || !!(token && workspace.id);
  return (
    <div className="app">
      <a
        href="#main-content"
        className="skip"
        onClick={(e) => {
          e.preventDefault();
          document.getElementById("main-content")?.focus();
        }}
      >
        Skip to content
      </a>
      {mobile && (
        <div
          className="nav-scrim"
          onClick={() => {
            setMobile(false);
            toggleRef.current?.focus();
          }}
        />
      )}
      <aside
        ref={sidebarRef}
        className={"side " + (mobile ? "visible" : "")}
        role={mobile ? "dialog" : undefined}
        aria-modal={mobile || undefined}
        aria-label={mobile ? "Navigation" : "Sidebar"}
      >
        <button
          className="nav-close icon-btn"
          aria-label="Close navigation"
          onClick={() => {
            setMobile(false);
            toggleRef.current?.focus();
          }}
        >
          <Icon name="x" size={18} />
        </button>
        <a
          className="brand"
          href="#overview"
          aria-label="ATLAS Knowledge overview"
        >
          <AtlasMark />
          <span>
            <strong>ATLAS</strong>
            <small>Knowledge</small>
          </span>
        </a>
        <div className="workspace-picker">
          <div className="workspace-symbol">
            <Icon name="layers" size={18} />
          </div>
          <div>
            <span className="picker-caption">Workspace</span>
            <b>{workspace.name}</b>
          </div>
          {auth?.session.workspaces.length ? (
            <>
              <Icon name="chevron-down" size={14} />
              <select
                aria-label="Switch workspace"
                value={ws}
                onChange={(e) => {
                  const w = auth.session.workspaces.find(
                    (x) => x.id === e.target.value,
                  );
                  if (w && w.id !== ws) selectWorkspace(w);
                }}
              >
                {auth.session.workspaces.map((w) => (
                  <option key={w.id} value={w.id}>
                    {w.name}
                  </option>
                ))}
              </select>
            </>
          ) : (
            <button
              aria-label="Select workspace"
              title="Select workspace"
              onClick={() => {
                setConnect(true);
                setMobile(false);
              }}
            >
              <Icon name="chevron-down" size={14} />
            </button>
          )}
        </div>
        <nav aria-label="Primary navigation">
          <div className="nav-heading">Workspace</div>
          {link("overview")}
          {link("documents")}
          {link("research")}
          <div className="nav-heading">Analysis</div>
          {link("evaluations")}
          <div className="nav-heading">Administration</div>
          {link("settings")}
        </nav>
        <div className="side-bottom">
          <Health />
          <div className="account-row">
            <div className="avatar">
              <Icon name={auth ? "user" : "lock"} size={16} />
            </div>
            {auth ? (
              <>
                <div>
                  <b>{auth.session.principal || "Session unverified"}</b>
                  <small>
                    {auth.session.role
                      ? auth.session.role[0].toUpperCase() +
                        auth.session.role.slice(1)
                      : sessionProblem
                        ? "Verification required"
                        : "Authenticated"}
                  </small>
                </div>
                <button title="Sign out" aria-label="Sign out" onClick={logout}>
                  <Icon name="logout" size={17} />
                </button>
              </>
            ) : (
              <button
                className="connect-link"
                onClick={() => {
                  setConnect(true);
                  setMobile(false);
                }}
              >
                Connect workspace <Icon name="arrow-right" size={15} />
              </button>
            )}
          </div>
        </div>
      </aside>
      <div className="shell-body">
        <header className="topbar">
          <button
            ref={toggleRef}
            className="icon-btn nav-toggle"
            onClick={() => setMobile(!mobile)}
            aria-label="Open navigation"
            aria-expanded={mobile}
          >
            <Icon name="menu" />
          </button>
          <div className="breadcrumbs">
            <Icon name="panel" size={15} />
            <span>Workspace</span>
            <span aria-hidden="true">/</span>
            <b>{pages[page][0]}</b>
          </div>
          <div className="top-actions">
            {token && workspace.collections.length > 0 && (
              <label className="collection-select">
                <Icon name="folder" size={15} />
                <select
                  aria-label="Collection"
                  value={collection}
                  onChange={(e) => selectCollection(e.target.value)}
                >
                  {workspace.collections.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <button
              className="icon-btn theme-toggle"
              aria-label={
                "Switch to " + (theme === "light" ? "dark" : "light") + " theme"
              }
              title={
                "Switch to " + (theme === "light" ? "dark" : "light") + " theme"
              }
              onClick={() => setTheme(theme === "light" ? "dark" : "light")}
            >
              <Icon name={theme === "light" ? "moon" : "sun"} size={17} />
            </button>
            <span className="top-divider" />
            <span className="top-wordmark">
              <span className="little-mark" /> Atlas Console
            </span>
          </div>
        </header>
        <main
          id="main-content"
          tabIndex={-1}
          key={JSON.stringify([ws, collection, requestEpoch, !!token, page])}
        >
          {sessionProblem && (
            <div className="notice error" role="alert">
              {sessionProblem}{" "}
              {auth && (
                <button
                  className="soft-btn"
                  onClick={() => void refresh().catch(() => {})}
                >
                  Recheck session
                </button>
              )}
            </div>
          )}
          {problem && (
            <div className="notice error" role="alert">
              {problem}{" "}
              <button
                className="soft-btn"
                onClick={() => setLoadKey((k) => k + 1)}
              >
                Retry configuration
              </button>
            </div>
          )}
          {active ? (
            page === "overview" ? (
              <Overview ctx={ctx} go={go} />
            ) : page === "documents" ? (
              <Documents {...ctx} />
            ) : page === "research" ? (
              <Research {...ctx} />
            ) : page === "evaluations" ? (
              <Evaluations {...ctx} />
            ) : (
              <SettingsPage
                key={JSON.stringify([!!settings, workspace.id, collection])}
                ctx={ctx}
                reload={refresh}
                onSettings={(saved) => {
                  if (
                    epoch.current === requestEpoch &&
                    stateRef.current.ws === ws &&
                    stateRef.current.collection === collection &&
                    stateRef.current.token === token
                  )
                    setSettings((current) =>
                      current && current.revision <= saved.revision
                        ? {
                            ...saved,
                            profiles: {
                              embeddings: saved.profiles.embeddings.filter(
                                (p) => current.profiles.embeddings.includes(p),
                              ),
                              rerankers: saved.profiles.rerankers.filter((p) =>
                                current.profiles.rerankers.includes(p),
                              ),
                              generators: saved.profiles.generators.filter(
                                (p) => current.profiles.generators.includes(p),
                              ),
                            },
                          }
                        : current,
                    );
                }}
              />
            )
          ) : (
            <div className="gated">
              <div className="page-intro">
                <h1>{pages[page][0]}</h1>
              </div>
              <div className="data-panel gate">
                <div className="gate-icon">
                  <Icon name={pages[page][1]} size={28} />
                </div>
                <h2>
                  {auth && sessionProblem
                    ? "Workspace access paused"
                    : auth
                      ? "No workspace grants"
                      : "Connect to your workspace"}
                </h2>
                <p>
                  {auth && sessionProblem
                    ? "Recheck the session or connect with another credential."
                    : auth
                      ? "This credential has no accessible workspace. Contact your operator to request a grant."
                      : "Use your access token to open your authorized " +
                        (page === "documents"
                          ? "document library"
                          : page === "research"
                            ? "research workspace"
                            : "workspace configuration") +
                        "."}
                </p>
                <button
                  className="primary-btn"
                  onClick={() => setConnect(true)}
                >
                  {auth ? "Use another credential" : "Connect workspace"}{" "}
                  <Icon name="arrow-right" size={15} />
                </button>
              </div>
            </div>
          )}
        </main>
      </div>
      {connect && (
        <Connect
          onClose={() => setConnect(false)}
          onDone={(t, s) => {
            setSessionProblem("");
            setAuth({ token: t, session: s });
            selectWorkspace(s.workspaces[0] ?? publicWorkspace);
            setConnect(false);
          }}
        />
      )}
      {source && token && (
        <SourceInspector
          ctx={ctx}
          source={source}
          onClose={() => setSource(null)}
        />
      )}
    </div>
  );
}
