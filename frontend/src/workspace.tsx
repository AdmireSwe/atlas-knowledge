import {
  Activity,
  ArrowDown,
  ArrowDownRight,
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  BarChart3,
  BookOpen,
  Boxes,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  CircleHelp,
  Clipboard,
  Clock3,
  Copy,
  Database,
  Download,
  Ellipsis,
  ExternalLink,
  File,
  FileJson,
  FileSearch,
  FileText,
  Filter,
  FlaskConical,
  Folder,
  FolderOpen,
  Gauge,
  Grid2X2,
  Hash,
  Info,
  Layers3,
  LayoutDashboard,
  Link2,
  List,
  LoaderCircle,
  LockKeyhole,
  LogIn,
  LogOut,
  Menu,
  MessageSquare,
  Moon,
  PanelLeft,
  Play,
  Plus,
  RefreshCw,
  Search,
  Settings2,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Sun,
  Terminal,
  TriangleAlert,
  Upload,
  UserRound,
  X,
  type LucideIcon,
} from "lucide-react";

export type Collection = { id: string; name: string };
export type Workspace = Collection & {
  can_admin: boolean;
  can_write?: boolean;
  scope_revision?: string;
  collections: Collection[];
};
export type Session = {
  principal: string;
  role?: "reader" | "writer" | "admin";
  workspaces: Workspace[];
};
export type Defaults = {
  strategy: "lexical" | "semantic" | "hybrid";
  limit: number;
  embedding_profile: string | null;
  generation_profile: string | null;
  reranker_profile: string | null;
  chunk_strategy: "fixed" | "word";
  chunk_size: number;
  chunk_overlap: number;
};
export type Settings = {
  revision: number;
  defaults: Defaults;
  profiles: { embeddings: string[]; generators: string[]; rerankers: string[] };
};
export type SourceRef = {
  collection_id: string;
  source_key: string;
  revision: number;
  section_ordinal?: number;
  start?: number;
  end?: number;
  chunk_ordinal?: number;
  page?: number | null;
};
export type PageProps = {
  token: string;
  workspace: Workspace;
  collection: string;
  settings: Settings | null;
  onSource: (source: SourceRef) => void;
};

export const base = (workspaceId: string) =>
  "/api/v1/workspaces/" + encodeURIComponent(workspaceId);

export function settingsPath(workspaceId: string, collectionId: string) {
  const query = collectionId
    ? "?collection_id=" + encodeURIComponent(collectionId)
    : "";
  return base(workspaceId) + "/settings" + query;
}

type Denial = 401 | 403;
let workspaceAccess:
  | { token: string; denied: (status: Denial) => void }
  | undefined;

export function observeWorkspaceAccess(
  token: string,
  denied: (status: Denial) => void,
) {
  const observer = { token, denied };
  workspaceAccess = observer;
  return () => {
    if (workspaceAccess === observer) workspaceAccess = undefined;
  };
}

// Admission limits are shared by the client address. Stage capacity has a narrower scope.
const retryAt = new Map<string, number>();
function capacityGroup(path: string, method: string | undefined) {
  const route = path.split("?", 1)[0];
  if (
    method === "POST" &&
    /^\/api\/v1\/workspaces\/[^/]+\/(answers|rerank)$/.test(route)
  )
    return "inference";
  if (method === "POST" && route.endsWith("/embeddings")) return "embeddings";
  if (method === "PUT" && route.includes("/documents/")) return "ingestion";
  return "service";
}

function retryDeadline(header: string | null, now: number) {
  if (!header) return 0;
  const seconds = /^\d+$/.test(header);
  const deadline = seconds ? now + Number(header) * 1000 : Date.parse(header);
  return Number.isFinite(deadline) && deadline > now ? deadline : 0;
}

function retryMessage(deadline: number) {
  return `Try again in ${Math.max(1, Math.ceil((deadline - Date.now()) / 1000))} seconds.`;
}

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    message: string,
    public readonly code?: string,
    public readonly trace?: unknown,
  ) {
    super(message);
  }
}

export async function api<T>(
  token: string,
  path: string,
  init: RequestInit = {},
): Promise<T> {
  if (!path.startsWith("/api/v1/") || /[\\\r\n]/.test(path))
    throw new Error("Invalid API path.");
  const observer =
    token && path.startsWith("/api/v1/workspaces/")
      ? workspaceAccess
      : undefined;
  const group = capacityGroup(path, init.method);
  const deadline = Math.max(
    retryAt.get("service") ?? 0,
    retryAt.get(group) ?? 0,
  );
  if (deadline > Date.now()) throw new ApiError(429, retryMessage(deadline));
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  if (token) headers.set("Authorization", "Bearer " + token);
  if (typeof init.body === "string" && !headers.has("Content-Type"))
    headers.set("Content-Type", "application/json");
  const reply = await fetch(path, {
    ...init,
    headers,
    cache: "no-store",
    redirect: "error",
    credentials: "omit",
  });
  if (!reply.ok) {
    if (
      (reply.status === 401 || reply.status === 403) &&
      !init.signal?.aborted &&
      observer &&
      observer === workspaceAccess &&
      observer.token === token
    ) {
      observer.denied(reply.status);
    }
    const body = await reply.json().catch(() => null);
    const detail =
      typeof body?.detail === "string"
        ? body.detail
        : typeof body?.message === "string"
          ? body.message
          : "";
    const fallback: Record<number, string> = {
      401: "This credential is invalid or has expired.",
      403: "Your credential does not permit this operation.",
      404: "The requested record is unavailable.",
      409: "The underlying record changed. Refresh and try again.",
      422: "Check the submitted values.",
      503: "The service is temporarily unavailable.",
    };
    let message =
      detail ||
      fallback[reply.status] ||
      `Request failed (HTTP ${reply.status}).`;
    if (reply.status === 429) {
      const deadline = retryDeadline(
        reply.headers.get("Retry-After"),
        Date.now(),
      );
      if (deadline) {
        const key = body?.code === "request_limit" ? "service" : group;
        const until = Math.max(deadline, retryAt.get(key) ?? 0);
        retryAt.set(key, until);
        message += " " + retryMessage(until);
      }
    }
    throw new ApiError(
      reply.status,
      message,
      typeof body?.code === "string" ? body.code : undefined,
      token &&
      group === "inference" &&
      ((reply.status === 502 && body?.code === "invalid_model_output") ||
        (reply.status === 503 && body?.code === "provider_unavailable") ||
        (reply.status === 504 && body?.code === "inference_timeout"))
        ? body.trace
        : undefined,
    );
  }
  return reply.status === 204 ? (undefined as T) : ((await reply.json()) as T);
}

const icons: Record<string, LucideIcon> = {
  activity: Activity,
  arrow: ArrowRight,
  "arrow-right": ArrowRight,
  "arrow-up-right": ArrowUpRight,
  "arrow-left": ArrowLeft,
  "arrow-down": ArrowDown,
  "arrow-down-right": ArrowDownRight,
  benchmark: BarChart3,
  chart: BarChart3,
  book: BookOpen,
  boxes: Boxes,
  check: Check,
  success: CheckCircle2,
  "check-circle": CheckCircle2,
  chevron: ChevronRight,
  "chevron-right": ChevronRight,
  "chevron-left": ChevronLeft,
  "chevron-down": ChevronDown,
  help: CircleHelp,
  clipboard: Clipboard,
  time: Clock3,
  clock: Clock3,
  copy: Copy,
  database: Database,
  download: Download,
  more: Ellipsis,
  external: ExternalLink,
  "external-link": ExternalLink,
  file: FileText,
  document: FileText,
  json: FileJson,
  research: FileSearch,
  filter: Filter,
  flask: FlaskConical,
  folder: Folder,
  "folder-open": FolderOpen,
  gauge: Gauge,
  grid: Grid2X2,
  hash: Hash,
  info: Info,
  layers: Layers3,
  overview: LayoutDashboard,
  link: Link2,
  list: List,
  loading: LoaderCircle,
  lock: LockKeyhole,
  login: LogIn,
  logout: LogOut,
  menu: Menu,
  chat: MessageSquare,
  moon: Moon,
  panel: PanelLeft,
  play: Play,
  plus: Plus,
  refresh: RefreshCw,
  search: Search,
  settings: Settings2,
  shield: ShieldCheck,
  sliders: SlidersHorizontal,
  sparkles: Sparkles,
  sun: Sun,
  terminal: Terminal,
  warning: TriangleAlert,
  upload: Upload,
  user: UserRound,
  x: X,
  close: X,
};
export function Icon({
  name,
  size = 18,
  className = "",
}: {
  name: string;
  size?: number;
  className?: string;
}) {
  const Glyph = icons[name] || File;
  return (
    <Glyph
      aria-hidden="true"
      size={size}
      strokeWidth={1.7}
      className={className}
    />
  );
}
