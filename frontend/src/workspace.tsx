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

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    message: string,
    public readonly code?: string,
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
    throw new ApiError(
      reply.status,
      detail ||
        fallback[reply.status] ||
        `Request failed (HTTP ${reply.status}).`,
      typeof body?.code === "string" ? body.code : undefined,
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
