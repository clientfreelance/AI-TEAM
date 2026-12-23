"use client";
import { useState } from "react";
import { act, api, useData } from "@/lib/api";
import { Badge, Button, Card, Empty, Load, Sandbox, Table, when } from "./ui";

export function Feed({ agent = "", limit = 100 }: { agent?: string; limit?: number }) {
  const q = useData<any[]>(`activity?agent=${agent}&limit_=${limit}`, 3000);
  return (
    <Load q={q}>{(items) => items.length ? (
      <ul className="space-y-1.5 text-sm">
        {items.map((a) => (
          <li key={a.id} className="flex gap-3 border-b border-line/50 pb-1.5">
            <span className="w-20 shrink-0 text-xs text-stone-500">{new Date(a.created_at).toLocaleTimeString("en-IN")}</span>
            <span className="w-24 shrink-0 truncate font-medium text-accent">{a.actor}</span>
            <span className={a.level === "error" ? "text-rose-300" : a.level === "warn" ? "text-amber-300" : ""}>{a.message}</span>
          </li>
        ))}
      </ul>
    ) : <Empty>No activity recorded yet.</Empty>}</Load>
  );
}

export function Overview() {
  const q = useData("overview");
  return (
    <Load q={q}>{(o: any) => {
      const m = o.metrics;
      const stats: [string, string | number][] = [
        ["Qualified leads (7d)", m.qualified_new], ["Customer messages", m.customer_messages],
        ["Messages sent", m.messages_sent], ["Demos booked", m.demos_booked], ["Onboarded", m.onboarded],
        ["Response rate", m.response_rate == null ? "—" : `${Math.round(m.response_rate * 100)}%`],
        ["Awaiting approval", m.awaiting_approval], ["Spent today", `$${o.spent_today.toFixed(2)} / $${o.daily_budget}`],
      ];
      return (
        <div className="space-y-5">
          {!o.model_providers.length && <Card><p className="text-amber-300">No AI model provider is configured, so agents cannot reason or act. Add an API key to the server environment.</p></Card>}
          {!o.scheduler_alive && <Card><p className="text-rose-300">The scheduler has not reported in the last two minutes. Autonomous routines are not running.</p></Card>}
          <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
            {stats.map(([label, value]) => (
              <Card key={label}><p className="text-xs uppercase tracking-wide text-stone-500">{label}</p>
                <p className="mt-2 text-3xl font-semibold text-stone-50">{value}</p></Card>
            ))}
          </div>
          <p className="text-xs text-stone-500">Real outcomes only. Sandbox actions in this period, excluded above: {m.sandbox_actions}. Model providers: {o.model_providers.join(", ") || "none"}.</p>
          <div className="grid gap-5 lg:grid-cols-3">
            <Card title="Priorities"><p className="text-sm">{o.priorities}</p>
              <p className="mt-3 text-sm text-stone-400">{o.open_escalations} decisions waiting · {o.open_incidents} open incidents · {o.queued_jobs} queued · {o.dead_jobs} dead-lettered</p></Card>
            <Card title="Latest activity" className="lg:col-span-2"><Feed limit={12} /></Card>
          </div>
        </div>
      );
    }}</Load>
  );
}

export const Activity = () => <Card title="Live agent operations"><Feed limit={300} /></Card>;

export function Tasks() {
  const [status, setStatus] = useState("");
  const [open, setOpen] = useState<number | null>(null);
  const q = useData<any[]>(`tasks?status=${status}`);
  return (
    <div className="space-y-5">
      <select value={status} onChange={(e) => setStatus(e.target.value)}>
        <option value="">All statuses</option>
        {["queued", "waiting", "running", "done", "failed", "blocked", "cancelled"].map((s) => <option key={s}>{s}</option>)}
      </select>
      {open && <TaskDetail id={open} close={() => setOpen(null)} />}
      <Card><Load q={q}>{(tasks) => (
        <Table head={["#", "Agent", "Task", "Status", "Created by", "Created", ""]} rows={tasks.map((t) => [
          t.id, t.agent,
          <button key="t" className="text-left underline decoration-line" onClick={() => setOpen(t.id)}>{t.title}</button>,
          <Badge key="s" value={t.status} />, t.created_by, when(t.created_at),
          ["queued", "waiting", "running"].includes(t.status) && <Button key="c" onClick={() => act(() => api(`tasks/${t.id}/cancel`, "POST"), q.reload)}>Cancel</Button>,
        ])} />
      )}</Load></Card>
    </div>
  );
}

function TaskDetail({ id, close }: { id: number; close: () => void }) {
  const q = useData(`tasks/${id}`);
  return (
    <Card title={`Task #${id}`}><Load q={q}>{(t: any) => (
      <div className="space-y-3 text-sm">
        <p className="whitespace-pre-wrap">{t.objective}</p>
        {t.result && <p className="rounded-md bg-ink p-3">{t.result}</p>}
        <p className="text-stone-500">Cost ${t.cost_usd.toFixed(4)}{t.tainted && " · handled untrusted external content"}</p>
        <Table head={["Step", "Name", "Result"]} rows={t.steps.map((s: any) => [
          s.kind, s.name, <pre key="o" className={`max-w-3xl whitespace-pre-wrap text-xs ${s.ok ? "" : "text-rose-300"}`}>{s.output.slice(0, 600)}</pre>,
        ])} />
        <Button onClick={close}>Close</Button>
      </div>
    )}</Load></Card>
  );
}

export function Approvals() {
  const q = useData<any[]>("actions");
  const esc = useData<any[]>("escalations");
  const decide = (a: any, approve: boolean) => {
    const reason = approve ? "" : prompt("Why is this rejected? The agents learn from your answer.") ?? null;
    if (reason !== null) act(() => api(`actions/${a.id}/decide`, "POST", { approve, payload_hash: a.payload_hash, reason }), q.reload);
  };
  return (
    <div className="space-y-5">
      <Card title="Founder decisions"><Load q={esc}>{(items) => (
        <Table head={["Agent", "Subject", "Detail", ""]} rows={items.filter((e) => e.status === "open").map((e) => [
          e.agent, e.subject, e.detail,
          <Button key="r" onClick={() => { const r = prompt("Your decision"); if (r) act(() => api(`escalations/${e.id}/resolve`, "POST", { resolution: r }), esc.reload); }}>Decide</Button>,
        ])} />
      )}</Load></Card>
      <Load q={q}>{(all) => {
        const waiting = all.filter((a) => ["awaiting_approval", "unknown", "human_queue"].includes(a.status));
        return (
          <div className="space-y-4">
            {!waiting.length && <Card><Empty>Nothing is waiting for you.</Empty></Card>}
            {waiting.map((a) => (
              <Card key={a.id}>
                <div className="mb-3 flex flex-wrap items-center gap-3 text-sm">
                  <Badge value={a.status} /><b>{a.type.replaceAll("_", " ")}</b> via {a.channel}
                  <span className="text-stone-500">by {a.agent} · {when(a.created_at)}</span><Sandbox show={a.sandbox} />
                </div>
                {a.recipient && <p className="text-sm">To: <b>{a.recipient}</b></p>}
                {a.payload.subject && <p className="text-sm">Subject: {a.payload.subject}</p>}
                <p className="mt-2 max-w-3xl whitespace-pre-wrap rounded-md bg-ink p-3 text-sm">{a.payload.body || a.payload.caption || a.payload.summary}</p>
                {a.files.map((f: string) => f.includes(".mp4")
                  ? <video key={f} src={f} controls className="mt-3 h-80 rounded-md" />
                  : <img key={f} src={f} alt="content preview" className="mt-3 h-64 rounded-md" />)}
                {a.notes && <p className="mt-2 text-sm text-amber-300">{a.notes}</p>}
                <div className="mt-3 flex gap-2">
                  {a.status === "awaiting_approval" ? (<>
                    <Button tone="primary" onClick={() => decide(a, true)}>Approve</Button>
                    <Button onClick={() => decide(a, false)}>Reject</Button>
                  </>) : (<>
                    <Button onClick={() => act(() => api(`actions/${a.id}/resolve?outcome=succeeded`, "POST"), q.reload)}>I confirmed it happened</Button>
                    <Button onClick={() => act(() => api(`actions/${a.id}/resolve?outcome=cancelled`, "POST"), q.reload)}>Dismiss</Button>
                  </>)}
                </div>
              </Card>
            ))}
            <Card title="History"><Table head={["#", "Action", "Channel", "Status", "Notes", "When"]} rows={all.filter((a) => !waiting.includes(a)).map((a) => [
              a.id, <span key="t">{a.type}<Sandbox show={a.sandbox} /></span>, a.channel, <Badge key="s" value={a.status} />, a.notes, when(a.executed_at ?? a.created_at),
            ])} /></Card>
          </div>
        );
      }}</Load>
    </div>
  );
}

export function Agents() {
  const q = useData<any[]>("agents");
  return (
    <Load q={q}>{(agents) => (
      <div className="grid gap-4 lg:grid-cols-2">
        {agents.map((a) => (
          <Card key={a.name}>
            <div className="flex items-start justify-between">
              <div><p className="text-lg font-semibold text-stone-50">{a.name}</p><p className="text-sm text-accent">{a.title}</p></div>
              <Badge value={!a.enabled ? "paused" : a.current_task ? "running" : "idle"} />
            </div>
            <p className="my-3 text-sm text-stone-400">{a.current_task ?? "No task in progress."}</p>
            <dl className="grid grid-cols-4 gap-2 text-xs text-stone-500">
              <div><dt>Done</dt><dd className="text-base text-stone-200">{a.tasks.done ?? 0}</dd></div>
              <div><dt>Failed</dt><dd className="text-base text-stone-200">{a.tasks.failed ?? 0}</dd></div>
              <div><dt>Success</dt><dd className="text-base text-stone-200">{a.success_rate == null ? "—" : `${a.success_rate * 100}%`}</dd></div>
              <div><dt>Cost</dt><dd className="text-base text-stone-200">${a.total_cost_usd}</dd></div>
            </dl>
            <p className="mt-2 text-xs text-stone-500">Schedule: {a.schedule || "event driven"} · Last run: {when(a.last_run_at)} · Budget ${a.daily_budget_usd}/day</p>
            <details className="mt-2 text-xs text-stone-400"><summary className="cursor-pointer">Instructions and tools</summary>
              <p className="mt-2 whitespace-pre-wrap">{a.prompt}</p><p className="mt-2">{a.tools.join(", ")}</p></details>
            <div className="mt-3 flex gap-2">
              <Button tone="primary" onClick={() => act(() => api(`agents/${a.name}/run`, "POST"), q.reload)}>Run now</Button>
              <Button onClick={() => act(() => api(`agents/${a.name}`, "PATCH", { enabled: !a.enabled }), q.reload)}>{a.enabled ? "Pause" : "Start"}</Button>
              <Button onClick={() => { const v = prompt("Daily budget (USD)", a.daily_budget_usd); if (v) act(() => api(`agents/${a.name}`, "PATCH", { daily_budget_usd: Number(v) }), q.reload); }}>Budget</Button>
              <Button onClick={() => { const v = prompt("Cron schedule (business timezone)", a.schedule); if (v) act(() => api(`agents/${a.name}`, "PATCH", { schedule: v }), q.reload); }}>Schedule</Button>
            </div>
          </Card>
        ))}
      </div>
    )}</Load>
  );
}
