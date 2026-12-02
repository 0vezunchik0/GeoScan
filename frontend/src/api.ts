import type { Dataset, Job } from "./types";

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  const payload = (await response.json().catch(() => null)) as { error?: string; detail?: string } | null;
  if (!response.ok) throw new Error(payload?.detail || payload?.error || `HTTP ${response.status}`);
  return payload as T;
}

export async function fetchDatasets(): Promise<Dataset[]> {
  const payload = await request<{ datasets: Dataset[] }>("/api/datasets", { cache: "no-store" });
  return payload.datasets;
}

export async function processDataset(id: string): Promise<Job> {
  return request<Job>(`/api/datasets/${encodeURIComponent(id)}/process`, { method: "POST" });
}

export async function fetchJob(id: string): Promise<Job> {
  return request<Job>(`/api/jobs/${encodeURIComponent(id)}`, { cache: "no-store" });
}

export async function uploadDataset(file: File): Promise<{ dataset: Dataset; job: Job }> {
  return request<{ dataset: Dataset; job: Job }>("/api/upload", {
    method: "POST",
    headers: { "Content-Type": "application/octet-stream", "X-Filename": encodeURIComponent(file.name) },
    body: file,
  });
}

export function sleep(milliseconds: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, milliseconds));
}
