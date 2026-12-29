// Signing in: the gate every page goes through, the sign-in buttons, the password form, the "ask your team"
// page, and the user menu in the top bar (avatar, name, your teams and making one, change password, sign out). The
// first account on a fresh install is made on /welcome, and anyone else's on /sign-up (components/new-account.tsx).
import { useQueryClient } from "@tanstack/react-query";
import { Navigate, useLocation } from "@tanstack/react-router";
import { Check, Compass, KeyRound, LogOut, Plus } from "lucide-react";
import { type ReactNode, useState } from "react";
import { toast } from "sonner";
import { type AuthState, type UserOut, call, sdk } from "@/lib/api";
import { signInHref, useAuth, useSignOut } from "@/lib/auth";
import { cn } from "@/lib/utils";
import { Banner, ErrorBanner } from "./bits";
import { GitHubIcon, GoogleIcon } from "./brand-icon";
import { SupportMenuLink } from "./support";
import { takeTour, useTourWay } from "./tour";
import { Logo } from "./logo";
import { Button } from "./ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "./ui/dialog";
import { Input } from "./ui/input";
import { Label } from "./ui/label";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "./ui/dropdown-menu";
import { appPath, assignApp } from "@/lib/paths";
import { SkeletonRows } from "./ui/skeleton";

/** Pages anyone can open: signing in, signing up, the first run, a link that sets a password, and invite and join links. */
const OPEN_PAGES = ["/sign-in", "/sign-up", "/welcome", "/set-password", "/invite", "/join"];

/** Pages that need a login but no team. Support staff belong to no customer team by design, so the page where they
 *  start a support session has to open before the "ask your team" gate. The server still checks they are staff. */
const NO_TEAM_PAGES = ["/support"];

/**
 * With sign-in on: send people who aren't signed in to the sign-in page, and people in no org to "ask an owner".
 * With it off, every page shows as it always did. `pending` shows until the server says who this is, so it can't hold
 * anything of a team's.
 */
export function AuthGate({ pending, children }: { pending?: ReactNode; children: (auth: AuthState) => ReactNode }) {
  const auth = useAuth();
  const { pathname, searchStr } = useLocation();
  if (auth.isPending) return pending ?? <main className="px-8 py-6"><SkeletonRows /></main>;
  if (auth.isError)
    return (
      <main className="px-8 py-6">
        <ErrorBanner error={auth.error} lead="sopops didn't answer:" />
      </main>
    );
  const a = auth.data;
  const open = OPEN_PAGES.includes(pathname);
  if (a.required && !a.user && !open) return <Navigate to="/sign-in" search={{ next: pathname + searchStr }} replace />;
  if (a.required && a.user && !a.org && !open && !NO_TEAM_PAGES.includes(pathname)) return <NoOrg auth={a} />;
  return children(a);
}

/** A centred card for the pages outside the app: signing in, invites, no org. */
export function Card({ title, children }: { title: ReactNode; children: ReactNode }) {
  return (
    <main className="flex min-h-screen items-start justify-center px-4 pt-[12vh] pb-10">
      <div className="bg-card w-full max-w-[420px] rounded-xl border px-6 py-7 shadow-sm">
        <div className="mb-5 flex items-center gap-2 text-lg font-semibold">
          <Logo /> sopops
        </div>
        <h1 className="mb-2 text-lg font-semibold">{title}</h1>
        {children}
      </div>
    </main>
  );
}

const PROVIDER_ICON: Record<string, ReactNode> = { github: <GitHubIcon size={18} />, google: <GoogleIcon size={18} /> };

/** A provider with no brand mark of its own (a plugin's SSO, say) gets a key, so every button looks alike. */
const providerIcon = (id: string): ReactNode => PROVIDER_ICON[id] ?? <KeyRound className="size-[18px]" />;

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** After signing in: start over at `next`, with nothing cached from before. */
export function useSignedIn() {
  const qc = useQueryClient();
  return (next: string) => {
    qc.clear();
    assignApp(appPath(next).startsWith("/sign-in") ? "/" : next);
  };
}

function Or() {
  return (
    <div className="text-muted-foreground my-1 flex items-center gap-3 text-sm">
      <span className="h-px flex-1 bg-current opacity-25" /> or <span className="h-px flex-1 bg-current opacity-25" />
    </div>
  );
}

/** "Continue with GitHub", "Continue with Google": full-page links, since the provider's page comes next. */
export function RedirectButtons({ auth, next }: { auth: AuthState; next: string }) {
  return (
    <>
      {auth.providers
        .filter((p) => p.redirects)
        .map((p) => (
          <Button key={p.id} asChild variant="outline" className="h-10 justify-center gap-2 text-sm">
            <a href={signInHref(p.id, next)}>
              {providerIcon(p.id)}
              Continue with {p.label}
            </a>
          </Button>
        ))}
    </>
  );
}

/**
 * The ways to sign in here: GitHub and Google buttons, then an email and password. sopops sends no email, so a forgotten
 * password is reset by an owner or admin. `password={false}` leaves the password form out (an invite for someone with no
 * account yet, who makes one instead).
 */
export function SignInButtons({ auth, next, password = true }: { auth: AuthState; next: string; password?: boolean }) {
  const byPassword = password && auth.providers.some((p) => p.id === "password");
  const redirects = auth.providers.some((p) => p.redirects);
  if (!redirects && !byPassword) return <p className="text-muted-foreground text-sm">No way to sign in is set up on this sopops yet. Ask whoever runs it.</p>;
  return (
    <div className="grid gap-2">
      <RedirectButtons auth={auth} next={next} />
      {redirects && byPassword && <Or />}
      {byPassword && (
        <>
          <PasswordSignIn next={next} />
          <p className="text-muted-foreground mt-1 text-center text-sm">Forgot your password? Ask an owner or admin for a reset link.</p>
        </>
      )}
    </div>
  );
}

function PasswordSignIn({ next }: { next: string }) {
  const signedIn = useSignedIn();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const got = await call(sdk.passwordLogin({ body: { email: email.trim(), password, next } }));
      signedIn(got.next);
    } catch (e) {
      setError(message(e));
      setBusy(false);
    }
  };
  return (
    <form
      className="grid gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
    >
      <Label htmlFor="sign-in-email" className="text-sm">
        Email
      </Label>
      <Input
        id="sign-in-email"
        type="email"
        required
        autoComplete="username"
        className="h-10"
        placeholder="name@example.com"
        value={email}
        onChange={(e) => setEmail(e.target.value)}
      />
      <Label htmlFor="sign-in-password" className="mt-1 text-sm">
        Password
      </Label>
      <Input
        id="sign-in-password"
        type="password"
        required
        autoComplete="current-password"
        className="h-10"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
      />
      {error && <Banner tone="err">{error}</Banner>}
      <Button type="submit" className="mt-1 h-10 text-sm" disabled={busy || !email.trim() || !password}>
        Sign in
      </Button>
    </form>
  );
}

/** A new password: at least 10 characters, and not the email address (the server says so if it is). */
export function NewPassword({ id, label = "Password", value, onChange }: { id: string; label?: string; value: string; onChange: (v: string) => void }) {
  return (
    <div className="grid gap-1">
      <Label htmlFor={id} className="text-sm">
        {label}
      </Label>
      <Input
        id={id}
        type="password"
        required
        minLength={10}
        maxLength={256}
        autoComplete="new-password"
        className="h-10"
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
      <span className="text-muted-foreground text-sm">At least 10 characters.</span>
    </div>
  );
}

/** The first team, named here. It's made wherever teams are kept, mirrored into sopops, and you land in it. */
function NameYourTeam({ email }: { email: string }) {
  const signOut = useSignOut();
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const made = await call(sdk.createTeam({ body: { name: name.trim() } }));
      assignApp(`/w/${encodeURIComponent(made.workspace)}`);
    } catch (e) {
      setError(message(e));
      setBusy(false);
    }
  };
  return (
    <Card title="Name your team">
      <form
        className="grid gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <p className="text-muted-foreground text-sm leading-relaxed">
          Your SOPs, calls and workspace live in a team, and you can invite the rest of yours once it's made.
        </p>
        <Input id="new-team-name" autoFocus aria-label="Team name" className="h-10" value={name} onChange={(e) => setName(e.target.value)} />
        {error && <Banner tone="err">{error}</Banner>}
        <Button type="submit" className="h-10" disabled={busy || !name.trim()}>
          Create team
        </Button>
      </form>
      <div className="mt-5 text-sm">
        <span className="text-muted-foreground">Signed in as {email}. </span>
        <button type="button" className="hover:text-foreground underline underline-offset-2" onClick={() => void signOut()}>
          Sign out
        </button>
      </div>
    </Card>
  );
}

export function Avatar({ user, size = 28, className }: { user: Pick<UserOut, "name" | "email" | "avatar_url">; size?: number; className?: string }) {
  const initials = (user.name || user.email)
    .split(/[\s@._-]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0]?.toUpperCase())
    .join("");
  const box = { width: size, height: size };
  if (user.avatar_url)
    return <img src={user.avatar_url} alt="" style={box} referrerPolicy="no-referrer" className={cn("shrink-0 rounded-full border object-cover", className)} />;
  return (
    <span
      style={box}
      aria-hidden
      className={cn("bg-brand-soft text-foreground inline-flex shrink-0 items-center justify-center rounded-full text-sm font-semibold", className)}
    >
      {initials}
    </span>
  );
}

/**
 * Signed in but on no team. Where sopops can make the team itself, that's a sopops form and nothing else: a name, a
 * button, and you're in it. Where it can't (a provider owns the teams but sopops has no way to make one), the
 * provider's own page is the fallback, and the link says what it does rather than whose page it is.
 */
function NoOrg({ auth }: { auth: AuthState }) {
  const signOut = useSignOut();
  const only = auth.providers.length === 1 ? auth.providers[0] : undefined;
  if (only?.owns_teams && !only.new_team_url) return <NameYourTeam email={auth.user?.email ?? ""} />;
  if (only?.owns_teams)
    return (
      <Card title="You're not on a team yet">
        <p className="mb-3 text-sm leading-relaxed">
          You're signed in as <b>{auth.user?.email}</b>. Make a team, or ask someone to invite you to theirs, and it's yours here as soon as you're back.
        </p>
        <Button asChild className="mb-5 h-10">
          <a href={only.new_team_url ?? "#"}>
            <Plus /> Make a team
          </a>
        </Button>
        <Button variant="outline" onClick={() => void signOut()}>
          <LogOut /> Sign out
        </Button>
      </Card>
    );
  return (
    <Card title="Ask your team for its join link">
      <p className="mb-3 text-sm leading-relaxed">
        You're signed in as <b>{auth.user?.email}</b>, but you're not on a team on this sopops yet.
      </p>
      <p className="text-muted-foreground mb-5 text-sm leading-relaxed">
        Ask an owner or admin for the team's join link, or to add this email in Settings, under Members. Then open the link, or sign in again, and you're in.
      </p>
      <Button variant="outline" onClick={() => void signOut()}>
        <LogOut /> Sign out
      </Button>
    </Card>
  );
}

/** The top bar's avatar: who you are, the org you're working in (and the others you're in), and Sign out. */
export function UserMenu({ auth }: { auth: AuthState }) {
  const qc = useQueryClient();
  const signOut = useSignOut();
  const [changing, setChanging] = useState(false);
  const [creating, setCreating] = useState(false);
  const tour = useTourWay(true);
  const user = auth.user;
  if (!user) return null;
  const switchTo = async (orgId: string) => {
    try {
      const state = await call(sdk.switchOrg({ body: { org_id: orgId } }));
      qc.clear();
      assignApp(state.org?.workspace ? `/w/${encodeURIComponent(state.org.workspace)}` : "/");
    } catch (e) {
      toast.error(message(e));
    }
  };
  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="ghost" size="icon-sm" className="rounded-full" aria-label={`Signed in as ${user.name || user.email}`} title={user.email}>
            <Avatar user={user} size={26} />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="min-w-60">
          <DropdownMenuLabel className="flex items-center gap-2 font-normal">
            <Avatar user={user} size={32} />
            <span className="min-w-0">
              <span className="block truncate font-semibold">{user.name || user.email}</span>
              <span className="text-muted-foreground block truncate text-xs">{user.email}</span>
            </span>
          </DropdownMenuLabel>
          <DropdownMenuSeparator />
          <DropdownMenuLabel className="text-muted-foreground text-xs font-normal">{auth.orgs.length > 1 ? "Your teams" : "Your team"}</DropdownMenuLabel>
          {auth.orgs.map((o) => (
            <DropdownMenuItem key={o.id} onSelect={() => o.id !== auth.org?.id && void switchTo(o.id)} className="gap-2">
              <span className="flex-1 truncate">{o.name}</span>
              <span className="text-muted-foreground text-xs">{o.role}</span>
              {o.id === auth.org?.id ? <Check className="size-4" /> : <span className="size-4" />}
            </DropdownMenuItem>
          ))}
          {auth.org && (
            <DropdownMenuItem onSelect={() => setCreating(true)}>
              <Plus className="size-4" /> Create a team
            </DropdownMenuItem>
          )}
          <DropdownMenuSeparator />
          {tour && (
            <DropdownMenuItem onSelect={() => takeTour(tour)}>
              <Compass className="size-4" /> Tour the workspace
            </DropdownMenuItem>
          )}
          <SupportMenuLink />
          {user.has_password && (
            <DropdownMenuItem onSelect={() => setChanging(true)}>
              <KeyRound className="size-4" /> Change password
            </DropdownMenuItem>
          )}
          <DropdownMenuItem onSelect={() => void signOut()}>
            <LogOut className="size-4" /> Sign out
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <Dialog open={changing} onOpenChange={setChanging}>
        <DialogContent className="sm:max-w-[420px]">{changing && <ChangePassword onDone={() => setChanging(false)} />}</DialogContent>
      </Dialog>
      <Dialog open={creating} onOpenChange={setCreating}>
        <DialogContent className="sm:max-w-[420px]">{creating && <CreateTeam onDone={() => setCreating(false)} />}</DialogContent>
      </Dialog>
    </>
  );
}

/** A new team you own, with nothing in it yet. You switch to it; your other teams stay as they are. */
function CreateTeam({ onDone }: { onDone: () => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const made = await call(sdk.createTeam({ body: { name: name.trim() } }));
      qc.clear();
      assignApp(`/w/${encodeURIComponent(made.workspace)}`);
    } catch (e) {
      setError(message(e));
      setBusy(false);
    }
  };
  return (
    <form
      className="grid gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
    >
      <DialogHeader>
        <DialogTitle>Create a team</DialogTitle>
        <DialogDescription>A new team starts empty, and you own it. You stay on your other teams, and switch between them from this menu.</DialogDescription>
      </DialogHeader>
      <div className="grid gap-1">
        <Label htmlFor="team-name" className="text-sm">
          What's your team called?
        </Label>
        <Input id="team-name" autoFocus className="h-10" value={name} onChange={(e) => setName(e.target.value)} />
      </div>
      {error && <Banner tone="err">{error}</Banner>}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={busy || !name.trim()}>
          Create team
        </Button>
      </DialogFooter>
    </form>
  );
}

/** Change your own password. Your other sessions end; this one stays. */
function ChangePassword({ onDone }: { onDone: () => void }) {
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      await call(sdk.changePassword({ body: { current_password: current, password } }));
      toast.success("Password changed. You're signed out everywhere else.");
      onDone();
    } catch (e) {
      setError(message(e));
      setBusy(false);
    }
  };
  return (
    <form
      className="grid gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
    >
      <DialogHeader>
        <DialogTitle>Change your password</DialogTitle>
        <DialogDescription>This signs you out everywhere else.</DialogDescription>
      </DialogHeader>
      <div className="grid gap-1">
        <Label htmlFor="current-password" className="text-sm">
          Current password
        </Label>
        <Input
          id="current-password"
          type="password"
          required
          autoComplete="current-password"
          className="h-10"
          value={current}
          onChange={(e) => setCurrent(e.target.value)}
        />
      </div>
      <NewPassword id="new-password" label="New password" value={password} onChange={setPassword} />
      {error && <Banner tone="err">{error}</Banner>}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={busy || !current || password.length < 10}>
          Change password
        </Button>
      </DialogFooter>
    </form>
  );
}
