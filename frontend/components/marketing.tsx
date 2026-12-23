"use client";
import { act, api, useData } from "@/lib/api";
import { Badge, Button, Card, Empty, Load, Sandbox, Table, when } from "./ui";

export function Calendar() {
  const q = useData<any[]>("content");
  const days = Array.from({ length: 28 }, (_, i) => { const d = new Date(); d.setDate(d.getDate() - d.getDay() + i); return d; });
  return (
    <Load q={q}>{(items) => (
      <div className="grid grid-cols-7 gap-2">
        {days.map((d) => {
          const due = items.filter((c) => new Date(c.scheduled_at ?? c.created_at).toDateString() === d.toDateString() && c.status !== "draft");
          return (
            <div key={d.toISOString()} className={`min-h-28 rounded-lg border p-2 ${d.toDateString() === new Date().toDateString() ? "border-accent" : "border-line"} bg-panel`}>
              <p className="text-xs text-stone-500">{d.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" })}</p>
              {due.map((c) => <p key={c.id} className="mt-1 text-xs">{c.platform} · {c.hook} <Badge value={c.status} /><Sandbox show={c.sandbox} /></p>)}
            </div>
          );
        })}
      </div>
    )}</Load>
  );
}

export function Studio() {
  const content = useData<any[]>("content");
  const assets = useData<any[]>("assets");
  return (
    <div className="space-y-5">
      <Card title="Brand assets and knowledge files">
        <form className="mb-4 flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); const f = e.currentTarget;
          act(() => api("assets", "POST", new FormData(f)), () => { f.reset(); assets.reload(); }); }}>
          <input type="file" name="file" required />
          <input name="rights" placeholder="Who authorised its use?" required className="min-w-64" />
          <Button type="submit" tone="primary">Upload</Button>
          <Button onClick={() => act(() => api("agents/PIXEL/run", "POST"))}>Ask PIXEL to produce content</Button>
        </form>
        <Load q={assets}>{(a) => <Table head={["#", "File", "Kind", "Rights", "Usage"]} rows={a.map((x) => [
          x.id, x.filename, x.kind, x.rights,
          x.approved ? <Badge key="a" value="approved" /> : <Button key="b" onClick={() => act(() => api(`assets/${x.id}/approve`, "POST"), assets.reload)}>Approve use</Button>,
        ])} />}</Load>
      </Card>
      <Load q={content}>{(items) => (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {!items.length && <Card><Empty>No content produced yet.</Empty></Card>}
          {items.map((c) => (
            <Card key={c.id}>
              <p className="text-xs uppercase text-stone-500">{c.platform} · {c.format} <Badge value={c.status} /><Sandbox show={c.sandbox} /></p>
              <p className="my-2 font-semibold">{c.hook}</p>
              {c.urls.map((u: string) => u.includes(".mp4")
                ? <video key={u.split("?")[0]} src={u} controls preload="metadata" className="h-80 rounded-md" />
                : <img key={u.split("?")[0]} src={u} alt={c.hook} className="max-h-80 rounded-md" />)}
              <p className="mt-2 whitespace-pre-wrap text-sm">{c.caption}</p>
              <p className="text-xs text-accent">{c.hashtags.join(" ")}</p>
            </Card>
          ))}
        </div>
      )}</Load>
    </div>
  );
}

export function Analytics() {
  const overview = useData("overview");
  const content = useData<any[]>("content");
  const campaigns = useData<any[]>("campaigns");
  const reports = useData<any[]>("reports", 30000);
  return (
    <div className="space-y-5">
      <Card title="Campaigns"><Load q={campaigns}>{(c) => <Table head={["Campaign", "Audience", "Brief", "Created"]} rows={c.map((x) => [x.name, x.audience, x.brief, when(x.created_at)])} />}</Load></Card>
      <Card title="Published performance (real posts only)"><Load q={content}>{(c) => (
        <Table head={["Content", "Platform", "Measured"]} rows={c.filter((x) => x.status === "published" && !x.sandbox).map((x) => [
          x.hook, x.platform, Object.entries(x.metrics).map(([k, v]) => `${k} ${v}`).join(" · ") || "not yet reported",
        ])} />
      )}</Load></Card>
      <Card title="Pipeline, last 7 days"><Load q={overview}>{(o: any) => (
        <Table head={["Stage", "Businesses"]} rows={Object.entries(o.metrics.pipeline).map(([k, v]) => [k.replaceAll("_", " "), v as number])} />
      )}</Load></Card>
      <Card title="Executive reports">
        <div className="mb-3 flex gap-2">
          <Button onClick={() => act(() => api("reports?period=daily", "POST"), reports.reload)}>Generate daily</Button>
          <Button onClick={() => act(() => api("reports?period=weekly", "POST"), reports.reload)}>Generate weekly</Button>
        </div>
        <Load q={reports}>{(r) => r.length ? <>{r.map((x, i) => (
          <details key={x.id} open={i === 0} className="border-b border-line py-2 text-sm"><summary>{x.key}</summary>
            <pre className="mt-2 whitespace-pre-wrap font-sans">{x.body}</pre></details>
        ))}</> : <Empty>No reports yet.</Empty>}</Load>
      </Card>
    </div>
  );
}
