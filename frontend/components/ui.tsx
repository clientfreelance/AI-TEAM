"use client";
import type { ReactNode } from "react";

export const Card = ({ title, children, className = "" }: { title?: string; children: ReactNode; className?: string }) => (
  <section className={`rounded-xl border border-line bg-panel p-5 ${className}`}>
    {title && <h2>{title}</h2>}
    {children}
  </section>
);

const TONES: Record<string, string> = {
  green: "bg-emerald-500/15 text-emerald-300", red: "bg-rose-500/15 text-rose-300",
  amber: "bg-amber-500/15 text-amber-300", gray: "bg-stone-500/15 text-stone-300",
};
const TONE_OF: Record<string, string> = {
  done: "green", succeeded: "green", verified: "green", published: "green", booked: "green", approved: "green",
  failed: "red", unknown: "red", qa_blocked: "red", error: "red", dead: "red", do_not_contact: "red",
  awaiting_approval: "amber", in_review: "amber", human_queue: "amber", blocked: "amber", configured: "amber", running: "amber", warn: "amber",
};

export const Badge = ({ value }: { value: string }) => (
  <span className={`rounded-full px-2 py-0.5 text-xs whitespace-nowrap ${TONES[TONE_OF[value] ?? "gray"]}`}>
    {value.replaceAll("_", " ")}
  </span>
);

export const Sandbox = ({ show }: { show: boolean }) =>
  show ? <span className="ml-2 rounded border border-amber-400/50 px-1.5 text-[10px] uppercase text-amber-300">sandbox</span> : null;

export const Button = ({ children, onClick, tone = "plain", type = "button" }: {
  children: ReactNode; onClick?: () => void; tone?: "plain" | "primary" | "danger"; type?: "button" | "submit";
}) => (
  <button type={type} onClick={onClick} className={`rounded-md px-3 py-1.5 text-sm font-medium transition hover:brightness-125 ${
    tone === "primary" ? "bg-accent text-ink" : tone === "danger" ? "bg-rose-600 text-white" : "border border-line bg-ink"
  }`}>{children}</button>
);

export const Empty = ({ children = "Nothing here yet." }: { children?: ReactNode }) => (
  <p className="py-6 text-center text-sm text-stone-500">{children}</p>
);

export const when = (v?: string | null) => (v ? new Date(v).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "—");

export function Table({ head, rows }: { head: string[]; rows: ReactNode[][] }) {
  if (!rows.length) return <Empty />;
  return (
    <div className="overflow-x-auto">
      <table>
        <thead><tr>{head.map((h) => <th key={h}>{h}</th>)}</tr></thead>
        <tbody>{rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}</tbody>
      </table>
    </div>
  );
}

/** Render children only once data has arrived. */
export function Load<T>({ q, children }: { q: { data: T | null; error: string }; children: (d: T) => ReactNode }) {
  return (
    <>
      {q.error && <p className="mb-3 rounded-md bg-rose-500/15 p-3 text-sm text-rose-300">{q.error}</p>}
      {q.data ? children(q.data) : !q.error && <Empty>Loading…</Empty>}
    </>
  );
}
