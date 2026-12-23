"use client";
import { useState } from "react";
import { act, api, useData } from "@/lib/api";
import { Badge, Button, Card, Load, Table, when } from "./ui";

const LAYERS = ["company", "brand", "commercial", "feedback", "shared", "agent", "campaign", "conversation", "failed_strategy"];

export function Knowledge() {
  const [query, setQuery] = useState("");
  const [layer, setLayer] = useState("");
  const q = useData<any[]>(`memory?q=${encodeURIComponent(query)}&layer=${layer}`, 15000);
  return (
    <div className="space-y-5">
      <Card title="Teach the workforce">
        <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); const f = e.currentTarget;
          act(() => api("memory", "POST", Object.fromEntries(new FormData(f))), () => { f.reset(); q.reload(); }); }}>
          <div className="flex gap-2">
            <select name="layer">{LAYERS.slice(0, 4).map((l) => <option key={l}>{l}</option>)}</select>
            <input name="title" placeholder="Title (same title updates the entry)" required className="flex-1" />
          </div>
          <textarea name="content" rows={4} required className="w-full" placeholder="Approved pricing belongs in the commercial layer. Agents cannot quote a price that is not there." />
          <Button type="submit" tone="primary">Save</Button>
        </form>
      </Card>
      <div className="flex gap-2">
        <input placeholder="Search memory" value={query} onChange={(e) => setQuery(e.target.value)} className="flex-1" />
        <select value={layer} onChange={(e) => setLayer(e.target.value)}><option value="">All layers</option>{LAYERS.map((l) => <option key={l}>{l}</option>)}</select>
      </div>
      <Load q={q}>{(items) => <Card><Table head={["Layer", "Title", "Content", "Source"]} rows={items.map((m) => [
        <Badge key="l" value={m.layer} />, m.title, <span key="c" className="whitespace-pre-wrap">{m.content}</span>,
        <span key="s">{m.source}{!m.trusted && <span className="text-amber-300"> (unverified)</span>}</span>,
      ])} /></Card>}</Load>
    </div>
  );
}

export function Integrations() {
  const q = useData<any[]>("integrations", 15000);
  return (
    <Load q={q}>{(items) => (
      <div className="grid gap-4 lg:grid-cols-2">
        {items.map((i) => (
          <Card key={i.provider}>
            <p className="mb-2 font-semibold">{i.label} <Badge value={i.status} /></p>
            <p className="text-xs text-stone-500">Last tested: {when(i.last_tested_at)}</p>
            {i.last_error && <p className="text-sm text-rose-300">{i.last_error}</p>}
            <form className="mt-3 flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); const f = e.currentTarget;
              act(() => api(`integrations/${i.provider}`, "PUT", Object.fromEntries(new FormData(f))), () => { f.reset(); q.reload(); }); }}>
              {i.fields.map((name: string) => <input key={name} name={name} placeholder={name.replaceAll("_", " ")} type={name.includes("token") ? "password" : "text"} autoComplete="off" />)}
              <Button type="submit">Save</Button>
              {i.oauth && <Button onClick={() => act(async () => { window.location.href = (await api(`oauth/${i.provider}/start`)).url; })}>Connect with OAuth</Button>}
              <Button tone="primary" onClick={() => act(async () => { const r = await api(`integrations/${i.provider}/test`, "POST"); alert(r.detail); }, q.reload)}>Test connection</Button>
            </form>
          </Card>
        ))}
      </div>
    )}</Load>
  );
}

export function Costs() {
  const q = useData("costs", 15000);
  return (
    <Load q={q}>{(c: any) => (
      <div className="grid gap-5 lg:grid-cols-3">
        {([["By agent", c.by_agent], ["By model and service", c.by_model], ["By day", c.by_day]] as const).map(([title, data]) => (
          <Card key={title} title={`${title} · 30 days`}>
            <Table head={["", "Tokens", "USD"]} rows={data.map((r: any) => [r.key, r.tokens.toLocaleString("en-IN"), r.cost_usd.toFixed(4)])} />
          </Card>
        ))}
      </div>
    )}</Load>
  );
}

export function Logs() {
  const q = useData("logs");
  return (
    <Load q={q}>{(l: any) => (
      <div className="space-y-5">
        <Card title="Incidents"><Table head={["Component", "Message", "Count", "Status", ""]} rows={l.incidents.map((i: any) => [
          i.component, i.message, i.count, <Badge key="s" value={i.status} />,
          i.status === "open" && <Button key="c" onClick={() => act(() => api(`incidents/${i.id}/close`, "POST"), q.reload)}>Close</Button>,
        ])} /></Card>
        <Card title="Dead-letter queue"><Table head={["Job", "Kind", "Error", ""]} rows={l.dead_jobs.map((j: any) => [
          j.id, j.kind, j.last_error, <Button key="r" onClick={() => act(() => api(`jobs/${j.id}/retry`, "POST"), q.reload)}>Retry</Button>,
        ])} /></Card>
        <Card title="Audit log"><Table head={["When", "Actor", "Kind", "Event"]} rows={l.audit.map((a: any) => [when(a.created_at), a.actor, a.kind, a.message])} /></Card>
      </div>
    )}</Load>
  );
}

export function Settings() {
  const q = useData("settings", 60000);
  const patch = (body: object) => act(() => api("settings", "PATCH", body), q.reload);
  return (
    <Load q={q}>{(s: any) => (
      <div className="space-y-5">
        <Card title="Execution mode">
          <p className="mb-3 text-sm">Currently <b>{s.control.execution_mode}</b>. In sandbox nothing leaves the system.</p>
          <Button tone={s.control.execution_mode === "sandbox" ? "danger" : "plain"} onClick={() => {
            const next = s.control.execution_mode === "sandbox" ? "production" : "sandbox";
            if (next === "sandbox" || confirm("Production sends real messages and posts from verified accounts. Continue?")) patch({ execution_mode: next });
          }}>Switch to {s.control.execution_mode === "sandbox" ? "production" : "sandbox"}</Button>
        </Card>
        <Card title="Business priorities">
          <textarea key={s.priorities.text} defaultValue={s.priorities.text} rows={3} className="w-full" onBlur={(e) => e.target.value !== s.priorities.text && patch({ priorities: e.target.value })} />
        </Card>
        <Card title="Posting and outreach permissions">
          <Table head={["Action", "Mode", "Daily limit"]} rows={Object.entries<any>(s.policy).map(([name, rule]) => [
            name.replaceAll("_", " "),
            <select key="m" value={rule.mode} onChange={(e) => patch({ policy: { [name]: { ...rule, mode: e.target.value } } })}>
              <option value="approval">I approve each one</option><option value="auto">Run automatically within limit</option><option value="blocked">Blocked</option>
            </select>,
            <input key={rule.daily_limit} type="number" min={0} defaultValue={rule.daily_limit} className="w-24" onBlur={(e) => Number(e.target.value) !== rule.daily_limit && patch({ policy: { [name]: { ...rule, daily_limit: Number(e.target.value) } } })} />,
          ])} />
        </Card>
        <Card title="Budgets and reports">
          <div className="flex flex-wrap gap-4 text-sm">
            {([["Workforce daily USD", "daily_usd", s.budget.daily_usd], ["Per task USD", "task_usd", s.budget.task_usd], ["Email reports to", "report_recipient", s.reports.recipient]] as const).map(([label, key, value]) => (
              <label key={key} className="flex flex-col gap-1">{label}
                <input key={String(value)} defaultValue={value} onBlur={(e) => e.target.value !== String(value) && patch({ [key]: key === "report_recipient" ? e.target.value : Number(e.target.value) })} />
              </label>
            ))}
          </div>
        </Card>
      </div>
    )}</Load>
  );
}
