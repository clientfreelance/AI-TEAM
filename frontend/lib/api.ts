"use client";
import { useCallback, useEffect, useState } from "react";

export async function api<T = any>(path: string, method = "GET", body?: unknown): Promise<T> {
  const form = body instanceof FormData;
  const res = await fetch(`/api/${path}`, {
    method,
    headers: { "x-requested-with": "diona", ...(body && !form ? { "content-type": "application/json" } : {}) },
    body: form ? body : body ? JSON.stringify(body) : undefined,
    cache: "no-store",
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401 && path !== "login") window.dispatchEvent(new Event("signed-out"));
    throw new Error(typeof data.detail === "string" ? data.detail : `Request failed (${res.status})`);
  }
  return data as T;
}

/** Poll an endpoint. `error` is surfaced instead of showing stale or invented data as current. */
export function useData<T = any>(path: string, every = 5000) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const reload = useCallback(
    () => api<T>(path).then((d) => { setData(d); setError(""); }).catch((e) => setError(e.message)),
    [path],
  );
  useEffect(() => {
    setData(null);
    reload();
    const timer = setInterval(reload, every);
    return () => clearInterval(timer);
  }, [reload, every]);
  return { data, error, reload };
}

export async function act(fn: () => Promise<unknown>, after?: () => void) {
  try {
    await fn();
    after?.();
  } catch (e) {
    alert((e as Error).message);
  }
}
