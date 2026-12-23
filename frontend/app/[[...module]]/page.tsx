"use client";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Crm, Discovery, Inbox, Onboarding } from "@/components/growth";
import { Analytics, Calendar, Studio } from "@/components/marketing";
import { Activity, Agents, Approvals, Overview, Tasks } from "@/components/operations";
import { Costs, Integrations, Knowledge, Logs, Settings } from "@/components/system";
import { Button, Card } from "@/components/ui";
import { act, api, useData } from "@/lib/api";

const MODULES = [
  ["overview", "Executive overview", Overview], ["activity", "Live activity", Activity], ["tasks", "Task execution", Tasks],
  ["approvals", "Approval center", Approvals], ["calendar", "Marketing calendar", Calendar], ["studio", "Content studio", Studio],
  ["inbox", "Social inbox", Inbox], ["discovery", "Lead discovery", Discovery], ["crm", "Sales CRM", Crm],
  ["onboarding", "Boutique onboarding", Onboarding], ["analytics", "Campaign analytics", Analytics],
  ["memory", "Memory and knowledge", Knowledge], ["agents", "Agent performance", Agents],
  ["integrations", "API integrations", Integrations], ["costs", "Cost and usage", Costs], ["logs", "Execution logs", Logs],
  ["settings", "System settings", Settings],
] as const;

export default function Page() {
  const [user, setUser] = useState<{ email: string; role: string } | null | undefined>(undefined);
  const check = useCallback(() => api("me").then(setUser).catch(() => setUser(null)), []);
  useEffect(() => {
    check();
    const out = () => setUser(null);
    window.addEventListener("signed-out", out);
    return () => window.removeEventListener("signed-out", out);
  }, [check]);
  if (user === undefined) return null;
  return user ? <Shell email={user.email} signedOut={() => setUser(null)} /> : <Login done={check} />;
}

function Login({ done }: { done: () => void }) {
  return (
    <main className="flex min-h-screen items-center justify-center p-4">
      <Card className="w-full max-w-sm">
        <h1>Diona AI Workforce</h1>
        <p className="mb-5 text-sm text-stone-500">Founder command center</p>
        <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); act(() => api("login", "POST", Object.fromEntries(new FormData(e.currentTarget))), done); }}>
          <input name="email" type="email" placeholder="Email" required />
          <input name="password" type="password" placeholder="Password" required />
          <Button type="submit" tone="primary">Sign in</Button>
        </form>
      </Card>
    </main>
  );
}

function Shell({ email, signedOut }: { email: string; signedOut: () => void }) {
  const slug = (useParams().module as string[] | undefined)?.[0] ?? "overview";
  const [, title, View] = MODULES.find(([s]) => s === slug) ?? MODULES[0];
  const overview = useData("overview");
  const stopped = overview.data?.kill_switch;
  return (
    <div className="flex min-h-screen flex-col md:flex-row">
      <aside className="shrink-0 border-b border-line bg-panel p-4 md:w-60 md:border-r md:border-b-0">
        <p className="mb-4 font-semibold tracking-wide text-accent">DIONA · Workforce OS</p>
        <nav className="flex gap-1 overflow-x-auto md:flex-col">
          {MODULES.map(([s, label]) => (
            <Link key={s} href={`/${s}`} className={`rounded-md px-3 py-1.5 text-sm whitespace-nowrap ${s === slug ? "bg-accent/15 text-accent" : "text-stone-400 hover:text-stone-100"}`}>{label}</Link>
          ))}
        </nav>
      </aside>
      <main className="min-w-0 flex-1 p-5 md:p-8">
        <header className="mb-6 flex flex-wrap items-center justify-between gap-3">
          <h1>{title}</h1>
          <div className="flex items-center gap-3 text-sm">
            {overview.data && <span className={overview.data.execution_mode === "production" ? "text-emerald-300" : "text-amber-300"}>{overview.data.execution_mode} mode</span>}
            <Button tone={stopped ? "primary" : "danger"} onClick={() => {
              if (stopped ? confirm("Resume outbound activity?") : true) act(() => api("kill-switch", "POST", { on: !stopped }), overview.reload);
            }}>{stopped ? "Resume outbound" : "Stop all outbound"}</Button>
            <Button onClick={() => act(() => api("logout", "POST"), signedOut)}>{email.split("@")[0]} · sign out</Button>
          </div>
        </header>
        {stopped && <p className="mb-5 rounded-md bg-rose-600/20 p-3 text-rose-200">Emergency stop is on. Nothing will be sent or published.</p>}
        <View />
      </main>
    </div>
  );
}
