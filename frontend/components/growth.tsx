"use client";
import { useState } from "react";
import { act, api, useData } from "@/lib/api";
import { Badge, Button, Card, Empty, Load, Sandbox, Table, when } from "./ui";

const STAGES = ["discovered", "researched", "qualified", "outreach_prepared", "contacted", "responded", "interested",
  "demo_scheduled", "pilot", "onboarded", "closed", "not_interested", "do_not_contact"];

export function Discovery() {
  const q = useData<any[]>("leads");
  return (
    <div className="space-y-5">
      <Card title="Add a business you already know">
        <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); const f = e.currentTarget;
          act(() => api("leads", "POST", Object.fromEntries(new FormData(f))), () => { f.reset(); q.reload(); }); }}>
          <input name="name" placeholder="Business name" required /><input name="city" placeholder="City" />
          <input name="category" placeholder="Category" /><input name="website" placeholder="Website" />
          <input name="email" placeholder="Public business email" type="email" />
          <Button type="submit" tone="primary">Add</Button>
          <Button onClick={() => act(() => api("agents/SCOUT/run", "POST"))}>Ask SCOUT to discover more</Button>
        </form>
      </Card>
      <Load q={q}>{(leads) => (
        <div className="grid gap-4 lg:grid-cols-2">
          {!leads.length && <Card><Empty>No businesses yet.</Empty></Card>}
          {leads.map((l) => (
            <Card key={l.id}>
              <div className="flex justify-between"><p className="font-semibold">{l.name}<Sandbox show={l.sandbox} /></p><span className="text-accent">{l.score}</span></div>
              <p className="text-sm text-stone-400">{[l.category, l.city].filter(Boolean).join(" · ")}</p>
              <p className="mt-2 text-sm">{l.opportunity}</p>
              <ul className="mt-2 text-xs text-stone-500">{l.evidence.map((e: any, i: number) => (
                <li key={i}>{e.claim} {/^https?:\/\//.test(e.source_url) && <a className="underline" href={e.source_url} target="_blank" rel="noreferrer noopener">source</a>}</li>
              ))}</ul>
              <p className="mt-2 text-xs">{[l.email, l.phone, l.website].filter(Boolean).join(" · ")}</p>
            </Card>
          ))}
        </div>
      )}</Load>
    </div>
  );
}

export function Crm() {
  const [search, setSearch] = useState("");
  const q = useData<any[]>(`leads?q=${encodeURIComponent(search)}`);
  return (
    <div className="space-y-5">
      <input placeholder="Search by name or city" value={search} onChange={(e) => setSearch(e.target.value)} />
      <Load q={q}>{(leads) => (<>
        <div className="flex gap-2 overflow-x-auto pb-2">
          {STAGES.map((s) => (
            <div key={s} className="min-w-28 rounded-lg border border-line bg-panel p-3 text-center">
              <p className="text-2xl font-semibold">{leads.filter((l) => l.stage === s && !l.sandbox).length}</p>
              <p className="text-[11px] uppercase text-stone-500">{s.replaceAll("_", " ")}</p>
            </div>
          ))}
        </div>
        <Card><Table head={["Business", "City", "Score", "Stage", "Next action"]} rows={leads.map((l) => [
          <span key="n">{l.name}<Sandbox show={l.sandbox} /></span>, l.city, l.score,
          <select key="s" value={l.stage} onChange={(e) => act(() => api(`leads/${l.id}/stage`, "POST", { stage: e.target.value }), q.reload)}>
            {STAGES.map((s) => <option key={s} value={s}>{s.replaceAll("_", " ")}</option>)}
          </select>,
          l.next_action,
        ])} /></Card>
      </>)}</Load>
    </div>
  );
}

export function Inbox() {
  const q = useData<any[]>("conversations");
  return (
    <div className="space-y-5">
      <Card title="Rehearse an enquiry (sandbox mode)">
        <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); const f = e.currentTarget;
          act(() => api("sandbox/inbound", "POST", Object.fromEntries(new FormData(f))), () => { f.reset(); q.reload(); }); }}>
          <select name="channel">{["whatsapp", "gmail", "instagram", "facebook"].map((c) => <option key={c}>{c}</option>)}</select>
          <input name="contact" placeholder="Contact (test value)" required />
          <input name="body" placeholder="Their message" required className="min-w-72 flex-1" />
          <Button type="submit">Send test message</Button>
        </form>
      </Card>
      <Load q={q}>{(items) => (<>
        {!items.length && <Card><Empty>No conversations. Connect Gmail or the Meta webhooks under Integrations.</Empty></Card>}
        {items.map((c) => (
          <Card key={c.id}>
            <p className="mb-3 text-sm"><b>{c.lead ?? c.contact}</b> <span className="text-stone-500">· {c.channel}</span> {c.intent && <Badge value={c.intent} />}<Sandbox show={c.sandbox} /></p>
            <div className="space-y-2">{c.messages.map((m: any, i: number) => (
              <div key={i} className={`max-w-2xl rounded-lg p-3 text-sm ${m.direction === "out" ? "ml-auto bg-accent/15" : "bg-ink"}`}>
                <p className="whitespace-pre-wrap">{m.body}</p><p className="mt-1 text-[11px] text-stone-500">{when(m.created_at)}<Sandbox show={m.sandbox} /></p>
              </div>
            ))}</div>
          </Card>
        ))}
      </>)}</Load>
    </div>
  );
}

export function Onboarding() {
  const q = useData<any[]>("onboarding");
  return (
    <Load q={q}>{(items) => items.length ? (
      <div className="grid gap-4 lg:grid-cols-2">{items.map((o) => (
        <Card key={o.lead_id}>
          <p className="font-semibold">{o.name} <Badge value={o.stage} /></p>
          <p className="mt-2 text-sm">Next: {o.next_action || "not recorded"}</p>
          {o.blockers && <p className="text-sm text-amber-300">Blocked: {o.blockers}</p>}
          <ul className="mt-2 text-sm">{o.checklist.map((i: any) => <li key={i.item}>{i.done ? "☑" : "☐"} {i.item}</li>)}</ul>
          {o.appointments.map((a: any, i: number) => <p key={i} className="mt-1 text-sm">Demo {when(a.starts_at)} <Badge value={a.status} /><Sandbox show={a.sandbox} /></p>)}
          {o.proposal && <details className="mt-2 text-sm"><summary>Proposal draft</summary><p className="whitespace-pre-wrap">{o.proposal}</p></details>}
        </Card>
      ))}</div>
    ) : <Card><Empty>No interested businesses yet.</Empty></Card>}</Load>
  );
}
