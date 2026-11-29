// Device sign-in (RFC 8628): an agent asked for a token and sent its person here with a code. They check the code
// matches the agent's, pick a workspace, and approve or deny. This page is what stops a stranger's code from being
// approved by mistake, so it says plainly what's being granted and to whom.
import { useQuery } from "@tanstack/react-query";
import { createFileRoute } from "@tanstack/react-router";
import { useState } from "react";
import { Banner, ErrorBanner, PageTitle, Panel, Sub } from "@/components/bits";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ApiError, type DeviceInfo, call, sdk } from "@/lib/api";
import { pendingDevice, useAuth } from "@/lib/auth";
import { appHref } from "@/lib/paths";

export const Route = createFileRoute("/device")({ component: Device });

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));
const time = (at: string) => new Date(at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });

/** The code from the link (`?code=`), kept in this tab while the person signs in or sets up, then out of the address bar. */
function useDeviceCode(): [string, (code: string) => void] {
  const [code, setCode] = useState(() => {
    const fromLink = new URLSearchParams(window.location.search).get("code") ?? "";
    if (fromLink) {
      pendingDevice.set(fromLink);
      window.history.replaceState(null, "", appHref("/device"));
    }
    return fromLink || pendingDevice.get() || "";
  });
  return [
    code,
    (next: string) => {
      pendingDevice.set(next || null);
      setCode(next);
    },
  ];
}

function Device() {
  const [code, setCode] = useDeviceCode();
  const [decided, setDecided] = useState<{ status: "approved" | "denied"; client: string; workspace: string | null } | null>(null);
  const info = useQuery({
    queryKey: ["device", code],
    queryFn: () => call(sdk.deviceLookup({ body: { user_code: code } })),
    enabled: Boolean(code) && !decided,
    retry: false,
    refetchOnWindowFocus: false,
  });

  return (
    <main className="px-4 pt-6 pb-10 md:px-8">
      <PageTitle>Connect an agent</PageTitle>
      <Sub>An agent asked for a sopops API token. Approve it only if you started this, and the code matches the one your agent shows.</Sub>
      {decided ? (
        <Decided {...decided} />
      ) : !code || (info.isError && info.error instanceof ApiError && info.error.status === 404) ? (
        <EnterCode notFound={Boolean(code)} onCode={setCode} />
      ) : info.isError ? (
        <ErrorBanner error={info.error} />
      ) : !info.data ? (
        <p className="text-muted-foreground">Looking up the code…</p>
      ) : (
        <Approve
          info={info.data}
          onDone={(status, workspace) => {
            pendingDevice.set(null);
            setDecided({ status, client: info.data.client_name, workspace });
          }}
        />
      )}
    </main>
  );
}

/** No code yet, or one that isn't waiting: type the one the agent shows. */
function EnterCode({ notFound, onCode }: { notFound: boolean; onCode: (code: string) => void }) {
  const [value, setValue] = useState("");
  return (
    <Panel title="Enter the code">
      {notFound && (
        <Banner tone="err">
          No agent is waiting with that code. It may have expired (codes last 10 minutes), been used already, or been typed wrong. Check it, or ask the agent to
          start again.
        </Banner>
      )}
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (value.trim()) onCode(value.trim().toUpperCase());
        }}
      >
        <div className="grid gap-1">
          <Label htmlFor="device-code" className="text-sm">
            Code from your agent
          </Label>
          <Input
            id="device-code"
            autoFocus
            autoComplete="off"
            spellCheck={false}
            placeholder="XXXX-XXXX"
            className="h-10 w-[12ch] font-mono uppercase"
            value={value}
            onChange={(e) => setValue(e.target.value)}
          />
        </div>
        <Button type="submit" className="h-10" disabled={!value.trim()}>
          Continue
        </Button>
      </form>
    </Panel>
  );
}

function Approve({ info, onDone }: { info: DeviceInfo; onDone: (status: "approved" | "denied", workspace: string | null) => void }) {
  const auth = useAuth().data;
  const choices = info.workspaces;
  const [workspace, setWorkspace] = useState(choices.length === 1 ? choices[0].workspace : "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const client = info.client_name || "An unnamed agent";
  const decide = async (approve: boolean) => {
    setBusy(true);
    setError(null);
    try {
      const out = approve
        ? await call(sdk.deviceApprove({ body: { user_code: info.user_code, workspace } }))
        : await call(sdk.deviceDeny({ body: { user_code: info.user_code } }));
      onDone(out.status, out.workspace);
    } catch (e) {
      setError(message(e));
      setBusy(false);
    }
  };
  return (
    <Panel title="Check the code">
      <div className="grid gap-5">
        <div>
          <p className="text-muted-foreground mb-1 text-sm">Your agent should show this code:</p>
          <p className="font-mono text-3xl font-semibold tracking-widest">{info.user_code}</p>
          <p className="text-muted-foreground mt-1 text-sm">If it doesn't match, or you didn't just start this, deny it. The code expires at {time(info.expires_at)}.</p>
        </div>
        <dl className="grid grid-cols-[max-content_1fr] gap-x-6 gap-y-2 text-sm">
          <dt className="text-muted-foreground">Agent</dt>
          <dd>
            <b>{client}</b> <span className="text-muted-foreground">(the name it gave itself)</span>
          </dd>
          <dt className="text-muted-foreground">Access</dt>
          <dd>
            A token with the <code>{info.scopes.join(", ")}</code> scope: it sends sessions to the workspace, and nothing else. Revoke it any time in Settings › Access.
          </dd>
          {auth?.user && (
            <>
              <dt className="text-muted-foreground">You</dt>
              <dd>{auth.user.email}</dd>
            </>
          )}
        </dl>
        {choices.length === 0 ? (
          <Banner tone="warn" className="mb-0">
            You don't have a workspace to connect it to yet. <a href={appHref("/")}>Finish setting up your team</a>, then come back to{" "}
            <a href={appHref("/device")}>this page</a>: the code is kept in this tab until it expires at {time(info.expires_at)}.
          </Banner>
        ) : (
          <div className="grid gap-1">
            <Label htmlFor="device-workspace" className="text-sm">
              Workspace
            </Label>
            <Select value={workspace} onValueChange={setWorkspace}>
              <SelectTrigger id="device-workspace" className="w-full">
                <SelectValue placeholder="Pick a workspace" />
              </SelectTrigger>
              <SelectContent>
                {choices.map((w) => (
                  <SelectItem key={w.workspace} value={w.workspace}>
                    {w.workspace}
                    {w.org_name && <span className="text-muted-foreground">{w.org_name}</span>}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        )}
        {error && (
          <Banner tone="err" className="mb-0">
            {error}
          </Banner>
        )}
        <div className="flex flex-wrap gap-2">
          <Button disabled={busy || !workspace} onClick={() => void decide(true)}>
            Approve
          </Button>
          <Button variant="outline" disabled={busy} onClick={() => void decide(false)}>
            Deny
          </Button>
        </div>
      </div>
    </Panel>
  );
}

function Decided({ status, client, workspace }: { status: "approved" | "denied"; client: string; workspace: string | null }) {
  const name = client || "The agent";
  if (status === "denied")
    return (
      <Banner tone="info">
        Denied. {name} was told no, and its code no longer works. You can close this page.
      </Banner>
    );
  return (
    <Banner tone="ok">
      Approved. {name} gets its token for <b>{workspace}</b> the next time it checks, in a few seconds. You can close this page. The token is listed in{" "}
      <a href={appHref(`/w/${encodeURIComponent(workspace ?? "")}/settings/access`)}>Settings › Access</a>, where you can revoke it.
    </Banner>
  );
}
