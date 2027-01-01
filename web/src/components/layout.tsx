// The frame: the top bar (team, author or user menu, unpublished changes, settings, theme) and the workspace's side
// rail, one list in the order of the loop: Home, then Review (patterns, fixes, sessions), Results, Instructions, Publish.
import { useQuery } from "@tanstack/react-query";
import { useLocation, useParams } from "@tanstack/react-router";
import {
  ArrowLeft,
  ArrowRight,
  CircleAlert,
  Inbox as InboxIcon,
  Wrench,
  Bot,
  Boxes,
  ChartLine,
  FileText,
  FilePenLine,
  GitCompare,
  ChevronDown,
  Plus,
  House,
  ListOrdered,
  type LucideIcon,
  Menu,
  MessagesSquare,
  Monitor,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  ScrollText,
  Settings,
  Sun,
  Tag as TagIcon,
  TestTube2,
  SlidersHorizontal,
  Grid3x3,
} from "lucide-react";
import { type ReactNode, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { toast } from "sonner";
import { type AuthState, q } from "@/lib/api";
import { rq } from "@/lib/review";
import { KIND, type ListKind } from "@/lib/kinds";
import { lastHeight, useKeepHeight } from "@/lib/last-height";
import { prefs } from "@/lib/prefs";
import { railCols, setRailCollapsed, useRailCollapsed } from "@/lib/rail";
import { useTheme } from "@/lib/theme";
import { cn } from "@/lib/utils";
import { type Ws, itemHref, settingsHref, useSetUiMode, useWs, wsHref } from "@/lib/workspace";
import { UserMenu } from "./account";
import { RailSetUp, RailSetUpSpace } from "./checklist";
import { HrefLink, useGo } from "./href-link";
import { Logo } from "./logo";
import { PublishButton } from "./publish";
import { useNeedsReview } from "@/lib/needs-review";
import { typing } from "@/lib/typing";
import { Button } from "./ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuTrigger } from "./ui/dropdown-menu";
import { Input } from "./ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "./ui/select";
import { Sheet, SheetContent, SheetTitle } from "./ui/sheet";
import { Skeleton, SkeletonRows } from "./ui/skeleton";
import { Tooltip, TooltipContent, TooltipTrigger } from "./ui/tooltip";

/** Workspace-wide settings (tokens, GitHub repository, platforms, defaults), behind a gear. */
function SettingsLink({ ws }: { ws: string }) {
  const { pathname } = useLocation();
  const draft = useQuery(q.draft(ws));
  const changed = draft.data?.items.find((i) => i.kind === "settings");
  const here = routeIsSettings(pathname);
  return (
    <Button asChild variant="ghost" size="icon-sm" className={cn("relative", here && "bg-brand-soft hover:bg-brand-soft")}>
      <HrefLink href={settingsHref(ws)} aria-label="Settings" aria-current={here ? "page" : undefined} title="Settings: tokens, GitHub, platforms, defaults" className="text-foreground hover:no-underline">
        <Settings />
        {changed && <span className={cn("absolute top-1 right-1 size-[7px] rounded-full", changed.change === "deleted" ? "bg-err" : "bg-warn")} aria-label={`settings ${changed.change}, not published`} />}
      </HrefLink>
    </Button>
  );
}

const routeIsSettings = (pathname: string) => /^\/w\/[^/]+\/settings(\/|$)/.test(pathname);

function ThemeMenu() {
  const { theme, resolved, setTheme } = useTheme();
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon-sm" aria-label="Theme" title="Light or dark">
          {resolved === "dark" ? <Moon /> : <Sun />}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuRadioGroup value={theme} onValueChange={(v) => setTheme(v as typeof theme)}>
          <DropdownMenuRadioItem value="light">
            <Sun className="size-4" /> Light
          </DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="dark">
            <Moon className="size-4" /> Dark
          </DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="system">
            <Monitor className="size-4" /> System
          </DropdownMenuRadioItem>
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

// On phones the rail folds into a sheet; the top bar's menu button opens it. They render in different trees (the bar
// in the root, the rail in the workspace), so they share this one flag.
let railOpen = false;
const railListeners = new Set<() => void>();
const setRailOpen = (v: boolean) => {
  railOpen = v;
  railListeners.forEach((f) => f());
};
const useRailOpen = () =>
  useSyncExternalStore(
    (f) => {
      railListeners.add(f);
      return () => railListeners.delete(f);
    },
    () => railOpen,
  );

/** Opens the rail as a sheet on phones. */
function RailMenuButton() {
  const { pathname } = useLocation();
  if (routeIsSettings(pathname) || /^\/w\/[^/]+\/setup$/.test(pathname)) return null;
  return (
    <Button variant="ghost" size="icon-sm" className="-ml-1 md:hidden" aria-label="Menu" onClick={() => setRailOpen(true)}>
      <Menu />
    </Button>
  );
}

export function TopBar({ auth }: { auth: AuthState }) {
  const { ws } = useParams({ strict: false }) as { ws?: string };
  return ws ? <WsTopBar ws={ws} auth={auth} /> : <Bar auth={auth} />;
}

/** A workspace page before the server has said who this is: the bar and the rail, with nothing of the team's on them. */
export function LoadingFrame({ ws }: { ws: string }) {
  const { pathname } = useLocation();
  return (
    <>
      <Bar
        ws={ws}
        auth={null}
        menu={<RailMenuButton />}
        end={
          <Button variant="outline" size="sm" disabled>
            Publish<span className="max-sm:hidden"> changes</span>
          </Button>
        }
      />
      {routeIsSettings(pathname) ? <main className="px-8 py-6"><SkeletonRows /></main> : <LoadingPage ws={ws} />}
    </>
  );
}

/** A workspace page whose workspace hasn't loaded: the rail's fixed pages, and rows where the page will be. */
export function LoadingPage({ ws }: { ws: string }) {
  const collapsed = useRailCollapsed();
  return (
    <div className={cn("grid min-h-[calc(100vh-57px-var(--band-h))] grid-cols-1", railCols(collapsed))}>
      <RailFrame label={ws} collapsed={collapsed}>
        <RailPages ws={ws} w={null} collapsed={collapsed} />
      </RailFrame>
      <main className="min-w-0 px-4 pt-5 pb-10 md:px-8 md:pt-6">
        <SkeletonRows />
      </main>
    </div>
  );
}

function WsTopBar({ ws, auth }: { ws: string; auth: AuthState }) {
  const config = useQuery({ ...q.config(ws), retry: false });
  const uiMode = config.data?.cfg.ui_mode ?? "qa";
  return (
    <Bar
      ws={ws}
      auth={auth}
      menu={<RailMenuButton />}
      end={
        <>
          {uiMode !== "qa" && <PublishButton ws={ws} />}
          <SettingsLink ws={ws} />
        </>
      }
    />
  );
}

/**
 * The team's name (a team has one workspace, so there's nothing to pick). With sign-in off, an older install with
 * several workspaces keeps a picker, so none of them is out of reach. `auth` is null until the server has said who this is.
 */
function Bar({ ws, auth, menu, end }: { ws?: string; auth: AuthState | null; menu?: ReactNode; end?: ReactNode }) {
  const go = useGo();
  const workspaces = useQuery({ ...q.workspaces(), enabled: auth !== null && !auth.required });
  const [name, setName] = useState(() => prefs.get("author") ?? "");
  const names = (workspaces.data ?? []).map((w) => w.workspace);
  if (ws && names.length && !names.includes(ws)) names.push(ws);
  return (
    <header data-topbar className="bg-card sticky top-[var(--band-h)] z-20 flex flex-wrap items-center gap-x-1 gap-y-2 border-b px-4 py-3 sm:gap-2 md:px-6">
      {menu}
      <HrefLink href="/" className="text-foreground flex items-center gap-2 text-lg sm:mr-2 font-semibold hover:no-underline">
        <Logo />
        <span className={cn(ws && "max-sm:sr-only")}>sopops</span>
      </HrefLink>
      {auth?.org && <span className="text-muted-foreground max-w-48 truncate text-sm" title="Your team">{auth.org.name}</span>}
      {auth && !auth.required && names.length > 1 && (
        <Select value={ws ?? ""} onValueChange={(v) => go(wsHref(v))}>
          <SelectTrigger size="sm" className="max-w-32 sm:max-w-none sm:min-w-40" aria-label="Workspace">
            <SelectValue placeholder="Pick one" />
          </SelectTrigger>
          <SelectContent>
            {names.map((w) => (
              <SelectItem key={w} value={w}>
                {w}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
      <span className="flex-1" />
      {auth && !auth.user && (
        <Input
          className="h-8 w-36 max-md:hidden"
          placeholder="Your name"
          aria-label="Your name, recorded with changes"
          value={name}
          onChange={(e) => {
            setName(e.target.value);
            prefs.set("author", e.target.value.trim());
          }}
        />
      )}
      {end}
      <ThemeMenu />
      {auth ? <UserMenu auth={auth} /> : <span className="size-8" aria-hidden />}
    </header>
  );
}

const useActive = (href: string) => {
  const here = decodeURIComponent(useLocation().pathname);
  const target = decodeURIComponent(href);
  return here === target || here.startsWith(target + "/");
};

const changeDot = (change: string, className?: string) => (
  <span className={cn("size-[7px] shrink-0 rounded-full", change === "deleted" ? "bg-err" : "bg-warn", className)} title={`${change}, not published`} />
);

/** One of a team's items in an expanded list (an agent, a procedure): a label, no icon, lined up with its heading's label. */
function RailLink({ href, children, change }: { href: string; children: ReactNode; change?: string }) {
  const active = useActive(href);
  return (
    <HrefLink
      href={href}
      aria-current={active ? "page" : undefined}
      className={cn("text-foreground flex min-w-0 items-center gap-2 rounded-md py-1 pr-2 pl-8 hover:bg-muted hover:no-underline", active && "bg-brand-soft hover:bg-brand-soft")}
    >
      <span className="flex-1 truncate">{children}</span>
      {change && changeDot(change)}
    </HrefLink>
  );
}

function CountBadge({ n, title }: { n: number | null | undefined; title: string }) {
  if (!n) return null;
  return (
    <span className="bg-warn-soft text-warn shrink-0 rounded-full px-2 text-sm font-medium tabular-nums" title={title} aria-label={`${n} ${title.toLowerCase()}`}>
      {n}
    </span>
  );
}

/** A page in the rail: icon and label, or the icon alone (label in a tooltip) when the rail is collapsed. A count
 * becomes a small number on the icon. */
export function RailItem({
  href,
  icon: Icon,
  label,
  collapsed,
  active: activeProp,
  count,
  countTitle = "",
  change,
  extra,
  muted,
}: {
  href: string;
  icon: LucideIcon;
  label: string;
  collapsed?: boolean;
  active?: boolean;
  count?: number | null;
  countTitle?: string;
  change?: string;
  extra?: ReactNode;
  muted?: boolean;
}) {
  const matched = useActive(href);
  const active = activeProp ?? matched;
  const link = (
    <HrefLink
      href={href}
      aria-current={active ? "page" : undefined}
      aria-label={collapsed ? (count ? `${label}, ${count} ${countTitle.toLowerCase()}` : label) : undefined}
      className={cn(
        "relative flex min-w-0 items-center gap-2 rounded-md px-2 py-1 hover:bg-muted hover:no-underline",
        muted ? "text-muted-foreground text-sm" : "text-foreground",
        collapsed && "mx-auto size-9 justify-center p-0",
        active && "bg-brand-soft hover:bg-brand-soft",
      )}
    >
      <Icon className={cn("text-muted-foreground size-4 shrink-0", active && "text-foreground")} />
      {collapsed ? (
        count ? (
          <span className="bg-warn text-card absolute -top-1 -right-1 min-w-4 rounded-full px-1 text-center text-sm leading-4 font-semibold tabular-nums">{count}</span>
        ) : (
          change && changeDot(change, "absolute top-1 right-1")
        )
      ) : (
        <>
          <span className="flex-1 truncate">{label}</span>
          {extra}
          <CountBadge n={count} title={countTitle} />
          {change && changeDot(change)}
        </>
      )}
    </HrefLink>
  );
  if (!collapsed) return link;
  return (
    <Tooltip>
      <TooltipTrigger asChild>{link}</TooltipTrigger>
      <TooltipContent side="right" sideOffset={8}>
        {label}
        {count ? ` (${count})` : ""}
      </TooltipContent>
    </Tooltip>
  );
}

/** The rail on wider screens: its pages, and the button that collapses or expands it pinned at the bottom. */
export function RailFrame({ label, collapsed, children }: { label: string; collapsed: boolean; children: ReactNode }) {
  const toggle = (
    <Button
      variant="ghost"
      size={collapsed ? "icon-sm" : "sm"}
      className={cn("text-muted-foreground font-normal", collapsed ? "mx-auto" : "w-full justify-start gap-2 px-2")}
      aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
      onClick={() => setRailCollapsed(!collapsed)}
    >
      {collapsed ? <PanelLeftOpen /> : <PanelLeftClose />}
      {!collapsed && "Collapse"}
    </Button>
  );
  return (
    <nav aria-label={label} className="bg-card sticky top-[calc(57px+var(--band-h))] hidden h-[calc(100vh-57px-var(--band-h))] flex-col border-r md:flex">
      <div className={cn("min-h-0 flex-1 overflow-auto pt-4 pb-4", collapsed ? "px-2" : "px-2")}>{children}</div>
      <div className="flex px-2 py-2">
        {collapsed ? (
          <Tooltip>
            <TooltipTrigger asChild>{toggle}</TooltipTrigger>
            <TooltipContent side="right" sideOffset={8}>
              Expand sidebar
            </TooltipContent>
          </Tooltip>
        ) : (
          toggle
        )}
      </div>
    </nav>
  );
}

const KIND_ICON: Record<ListKind, LucideIcon> = { agent: Bot, instruction: ScrollText, procedure: ListOrdered, group: Boxes };

/** Keys for the loop's main pages: g h Home, g p Patterns (g m too, its old name), g f Fixes, g s Sessions. */
const JUMPS: Record<string, string> = { h: "", p: "patterns", m: "patterns", f: "suggestions", s: "sessions" };
function useJumpKeys(ws: string) {
  const go = useGo();
  const armed = useRef(0);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey || typing(e.target)) return;
      if (e.key === "g") {
        armed.current = Date.now();
        return;
      }
      const to = JUMPS[e.key];
      if (to !== undefined && Date.now() - armed.current < 1500) {
        e.preventDefault();
        go(to ? wsHref(ws, to) : wsHref(ws));
      }
      armed.current = 0;
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [ws, go]);
}

const RAIL_SHOWN = 5;

const railClosed = (ws: string, kind: ListKind) => prefs.get(`rail.${ws}.${kind}.collapsed`) !== "0"; // closed until someone opens it

/** An open list's space while the workspace loads, as tall as the list was last time. */
function RailListSpace({ ws, kind }: { ws: string; kind: ListKind }) {
  const height = railClosed(ws, kind) ? 0 : lastHeight(`rail.${ws}.${kind}`);
  if (!height) return null;
  return (
    <div aria-hidden className="flex flex-col justify-around overflow-hidden pr-2 pl-8" style={{ height }}>
      {Array.from({ length: Math.max(1, Math.round(height / 28)) }, (_, i) => (
        <Skeleton key={i} className={cn("h-3", ["w-3/4", "w-1/2", "w-2/3"][i % 3])} />
      ))}
    </div>
  );
}

/**
 * One of the team's lists under Instructions: its heading (a link to the list page) with a collapse chevron and + New,
 * then up to five items, with "Show all N" for the rest. The item for the page you're on always shows. Whether the
 * list is collapsed is remembered per workspace.
 */
function RailList({
  ws,
  kind,
  heading,
  count,
  onNew,
  items,
}: {
  ws: string;
  kind: ListKind;
  heading: ReactNode;
  count: number;
  onNew: () => void;
  items: { id: string; label: string; href: string; change?: string }[];
}) {
  const pref = `rail.${ws}.${kind}.collapsed`;
  const [closed, setClosed] = useState(() => railClosed(ws, kind));
  const [all, setAll] = useState(false);
  const here = decodeURIComponent(useLocation().pathname);
  const isHere = (h: string) => here === decodeURIComponent(h) || here.startsWith(decodeURIComponent(h) + "/");
  const shown = all ? items : items.filter((it, i) => i < RAIL_SHOWN || isHere(it.href));
  const listId = `rail-${kind}`;
  const list = useKeepHeight<HTMLDivElement>(`rail.${ws}.${kind}`, !all); // a load starts with the short list
  return (
    <div>
      <div className="hover:bg-muted has-[>div>[aria-current]]:bg-brand-soft flex items-center rounded-md">
        <div className="min-w-0 flex-1">{heading}</div>
        {closed ? (
          <span className="text-muted-foreground px-2 tabular-nums" aria-label={`${count} in the list`}>
            {count}
          </span>
        ) : (
          <Button size="icon-xs" variant="ghost" className="text-muted-foreground" aria-label={`New ${KIND[kind].one.toLowerCase()}`} title={`New ${KIND[kind].one.toLowerCase()}`} onClick={onNew}>
            <Plus />
          </Button>
        )}
        <Button
          size="icon-xs"
          variant="ghost"
          className="text-muted-foreground"
          aria-expanded={!closed}
          aria-controls={listId}
          aria-label={`${closed ? "Show" : "Hide"} ${KIND[kind].many.toLowerCase()}`}
          onClick={() => {
            setClosed(!closed);
            prefs.set(pref, closed ? "0" : "1");
          }}
        >
          <ChevronDown className={cn("transition-transform", closed && "-rotate-90")} />
        </Button>
      </div>
      {!closed && (
        <div id={listId} ref={list}>
          {shown.map((it) => (
            <RailLink key={it.id} href={it.href} change={it.change}>
              {it.label}
            </RailLink>
          ))}
          {!items.length && <div className="text-muted-foreground py-1 pr-2 pl-8 text-sm">None yet</div>}
          {items.length > RAIL_SHOWN && (
            <Button size="xs" variant="ghost" className="text-muted-foreground ml-6" onClick={() => setAll(!all)}>
              {all ? "Show fewer" : `Show all ${items.length}`}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

/** A group's name in the rail, in the label style; collapsed, a rule takes its place. */
function RailGroup({ label, collapsed, children }: { label?: string; collapsed: boolean; children: ReactNode }) {
  return (
    <div className={collapsed ? "mb-2 grid gap-1 border-t pt-2 first:border-t-0 first:pt-0" : "mb-4"}>
      {label && !collapsed && <h2 className="text-muted-foreground px-2 pb-2 text-sm">{label}</h2>}
      {children}
    </div>
  );
}

export function Rail() {
  const w = useWs();
  const { ws, legacy } = w;
  const needsReview = useNeedsReview(ws);
  const fineTune = useQuery({ ...q.features(), retry: false }).data?.features.includes("fine_tune") ?? true; // no tag until it's known
  const proposed = useQuery({ ...rq.proposedCount(ws), retry: false, enabled: !legacy }).data ?? null;
  const collapsed = useRailCollapsed();
  useJumpKeys(ws);
  const label = legacy ? "Team files" : ws;
  const pages = (c: boolean) => <RailPages ws={ws} w={w} collapsed={c} needsReview={needsReview} proposed={proposed} fineTune={fineTune} />;
  return (
    <>
      <RailFrame label={label} collapsed={collapsed}>
        {pages(collapsed)}
      </RailFrame>
      <RailSheet label={label}>{pages(false)}</RailSheet>
    </>
  );
}

/** The rail's pages. Until the workspace has loaded (`w` is null), the same list without its counts and items. */
function RailPages({ ws, w, collapsed: c, needsReview, proposed, fineTune = true }: { ws: string; w: Ws | null; collapsed: boolean; needsReview?: number | null; proposed?: number | null; fineTune?: boolean }) {
  const go = useGo();
  const { pathname } = useLocation();
  const home = decodeURIComponent(pathname).replace(/\/$/, "") === `/w/${ws}`;
  const agentsActive = new RegExp(`^/w/${ws}/(agents|import)(/|$)`).test(decodeURIComponent(pathname));

  const resultsActive = new RegExp(`^/w/${ws}/results(/procedures/.*)?/?$`).test(decodeURIComponent(pathname));

  // One list of the team's items (agents, procedures): a row with its name and + New, then each item.
  const list = (kind: ListKind, name: string, items: { id: string; label: string }[] = [], active?: boolean) => {
    const KindIcon = KIND_ICON[kind];
    const href = (id?: string) => itemHref(ws, kind, id);
    const heading = <RailItem href={href()} icon={KindIcon} label={name} active={active} />;
    if (c) return <RailItem key={kind} collapsed href={href()} icon={KindIcon} label={name} active={active} />;
    if (!w)
      return (
        <div key={kind}>
          {heading}
          <RailListSpace ws={ws} kind={kind} />
        </div>
      );
    return (
      <RailList
        key={kind}
        ws={ws}
        kind={kind}
        heading={heading}
        count={items.length}
        onNew={() => go(href("new"))}
        items={items.map((it) => ({ ...it, href: href(it.id), change: w.changeOf(kind, it.id)?.change }))}
      />
    );
  };
  const releases = (
    <RailItem collapsed={c} href={wsHref(ws, "releases")} icon={TagIcon} label="Releases" extra={w?.draft.release ? <span className="text-muted-foreground tabular-nums">#{w.draft.release}</span> : undefined} />
  );
  const switchMode = useSetUiMode(ws);
  const uiMode = w?.uiMode ?? "qa";
  if (w?.legacy) return <RailGroup collapsed={c}>{releases}</RailGroup>;

  // Simple QA mode: 3 focused QA items + one-click unlock to SOP Studio.
  if (uiMode === "qa") {
    return (
      <div className="flex h-full flex-col justify-between">
        <div>
          <RailGroup collapsed={c}>
            <RailItem collapsed={c} href={wsHref(ws, "inbox")} icon={InboxIcon} label="Inbox" count={needsReview} countTitle="Needs review" />
            <RailItem collapsed={c} href={wsHref(ws, "sessions")} icon={MessagesSquare} label="Sessions" />
            <RailItem collapsed={c} href={wsHref(ws, "patterns")} icon={CircleAlert} label="Patterns" />
          </RailGroup>
        </div>
        <div className="mt-4 border-t pt-3">
          <Button
            variant="outline"
            size={c ? "icon-sm" : "sm"}
            disabled={switchMode.isPending}
            className={cn("font-normal", c ? "mx-auto" : "w-full justify-between px-2")}
            title="Open SOP Studio: modular prompts/instructions, releases and Git"
            onClick={() =>
              switchMode.mutate("studio", {
                onSuccess: () => toast.success("SOP Studio unlocked. Your rules are ready with zero migration."),
                onError: () => toast.error("Could not switch to SOP Studio."),
              })
            }
          >
            {c ? (
              <ArrowRight className="size-4" />
            ) : (
              <>
                <span>SOP Studio</span>
                <ArrowRight className="size-3.5" />
              </>
            )}
          </Button>
        </div>
      </div>
    );
  }

  // Additive SOP Studio mode: keeps the exact QA section on top and expands SOP Studio + Results underneath.
  if (uiMode === "studio") {
    return (
      <>
        <RailGroup label="QA" collapsed={c}>
          <RailItem collapsed={c} href={wsHref(ws, "inbox")} icon={InboxIcon} label="Inbox" count={needsReview} countTitle="Needs review" />
          <RailItem collapsed={c} href={wsHref(ws, "sessions")} icon={MessagesSquare} label="Sessions" />
          <RailItem collapsed={c} href={wsHref(ws, "patterns")} icon={CircleAlert} label="Patterns" />
        </RailGroup>
        <RailGroup label="SOP Studio" collapsed={c}>
          <RailItem collapsed={c} href={wsHref(ws, "overview")} icon={Grid3x3} label="Overview" />
          {list("agent", "Agents", w?.cfg.agents.map((a) => ({ id: a.id, label: a.id })), agentsActive)}
          {list("instruction", "Shared prompts/instructions", w?.cfg.instructions.map((a) => ({ id: a.id, label: a.id })))}
          {list("procedure", "Procedures", (w && [...w.cfg.procedures].sort((a, b) => a.name.localeCompare(b.name)).map((p) => ({ id: p.id, label: p.name }))) || undefined)}
          {list("group", "Groups", w?.cfg.groups.map((a) => ({ id: a.id, label: a.id })))}
          <RailItem collapsed={c} href={wsHref(ws, "changes")} icon={FilePenLine} label="Changes" count={w?.draft.items.length} countTitle="Unpublished changes" />
          {releases}
        </RailGroup>
        <RailGroup label="Results" collapsed={c}>
          <RailItem collapsed={c} href={wsHref(ws, "results")} icon={ChartLine} label="Overview" active={resultsActive} />
          <RailItem collapsed={c} href={wsHref(ws, "results", "releases")} icon={GitCompare} label="Release compare" />
          <RailItem collapsed={c} href={wsHref(ws, "results", "versions")} icon={TestTube2} label="A/B tests" />
          <RailItem collapsed={c} href={wsHref(ws, "report")} icon={FileText} label="Review report" />
        </RailGroup>
        <div className="mt-2 border-t pt-3">
          <Button
            variant="ghost"
            size={c ? "icon-sm" : "sm"}
            disabled={switchMode.isPending}
            className={cn("text-muted-foreground font-normal", c ? "mx-auto" : "w-full justify-start gap-2 px-2")}
            title="Switch back to Simple QA mode"
            onClick={() =>
              switchMode.mutate("qa", {
                onSuccess: () => toast.success("Switched to Simple QA view."),
                onError: () => toast.error("Could not switch view."),
              })
            }
          >
            <ArrowLeft className="size-3.5" />
            {!c && <span>Simple QA</span>}
          </Button>
        </div>
      </>
    );
  }

  // Classic mode (existing workspaces such as Pieline): preserved verbatim.
  return (
    <>
      {!c && (w ? <RailSetUp /> : <RailSetUpSpace ws={ws} />)}
      <RailGroup collapsed={c}>
        <RailItem collapsed={c} href={wsHref(ws)} icon={House} label="Home" active={home} />
      </RailGroup>
      <RailGroup label="Review" collapsed={c}>
        <RailItem collapsed={c} href={wsHref(ws, "patterns")} icon={CircleAlert} label="Patterns" count={needsReview} countTitle="Needs review" />
        <RailItem collapsed={c} href={wsHref(ws, "suggestions")} icon={Wrench} label="Fixes" count={proposed} countTitle="Fixes waiting for a decision" />
        <RailItem collapsed={c} href={wsHref(ws, "sessions")} icon={MessagesSquare} label="Sessions" />
        <RailItem collapsed={c} href={wsHref(ws, "fine-tune")} icon={SlidersHorizontal} label="Fine tune" extra={fineTune ? undefined : <span className="text-muted-foreground">Hosted</span>} />
      </RailGroup>
      <RailGroup label="Results" collapsed={c}>
        <RailItem collapsed={c} href={wsHref(ws, "results")} icon={ChartLine} label="Overview" active={resultsActive} />
        <RailItem collapsed={c} href={wsHref(ws, "results", "releases")} icon={GitCompare} label="Release compare" />
        <RailItem collapsed={c} href={wsHref(ws, "results", "versions")} icon={TestTube2} label="A/B tests" />
        <RailItem collapsed={c} href={wsHref(ws, "report")} icon={FileText} label="Review report" />
      </RailGroup>
      <RailGroup label="Instructions" collapsed={c}>
        <RailItem collapsed={c} href={wsHref(ws, "overview")} icon={Grid3x3} label="Overview" />
        {list("agent", "Agents", w?.cfg.agents.map((a) => ({ id: a.id, label: a.id })), agentsActive)}
        {list("instruction", "Shared instructions", w?.cfg.instructions.map((a) => ({ id: a.id, label: a.id })))}
        {list("procedure", "Procedures", w && [...w.cfg.procedures].sort((a, b) => a.name.localeCompare(b.name)).map((p) => ({ id: p.id, label: p.name })) || undefined)}
        {list("group", "Groups", w?.cfg.groups.map((a) => ({ id: a.id, label: a.id })))}
      </RailGroup>
      <RailGroup label="Publish" collapsed={c}>
        <RailItem collapsed={c} href={wsHref(ws, "changes")} icon={FilePenLine} label="Changes" count={w?.draft.items.length} countTitle="Unpublished changes" />
        {releases}
      </RailGroup>
    </>
  );
}

function RailSheet({ label, children }: { label: string; children: ReactNode }) {
  const open = useRailOpen();
  const { pathname } = useLocation();
  useEffect(() => setRailOpen(false), [pathname]);
  return (
    <Sheet open={open} onOpenChange={setRailOpen}>
      <SheetContent
        aria-describedby={undefined}
        className="bg-card right-auto left-0 w-72 outline-none max-w-[85vw] overflow-auto border-r border-l-0 px-2 pt-4 pb-10 md:hidden data-[state=closed]:slide-out-to-left data-[state=open]:slide-in-from-left"
      >
        <SheetTitle className="px-2 pb-2 text-lg font-semibold">{label}</SheetTitle>
        <nav aria-label={label}>{children}</nav>
      </SheetContent>
    </Sheet>
  );
}
