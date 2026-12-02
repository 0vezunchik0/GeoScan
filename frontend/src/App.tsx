import { useCallback, useEffect, useMemo, useState } from "react";
import { fetchDatasets, fetchJob, processDataset, sleep, uploadDataset } from "./api";
import { CesiumMap } from "./CesiumMap";
import { kindIcons, kindNames } from "./types";
import type { Dataset, Job } from "./types";

const number = new Intl.NumberFormat("ru-RU");

function formatBytes(bytes: number): string {
  if (!bytes) return "—";
  const units = ["Б", "КБ", "МБ", "ГБ"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1; }
  return `${value.toFixed(value >= 10 || unit === 0 ? 0 : 1)} ${units[unit]}`;
}

function datasetStatus(dataset: Dataset): string {
  if (dataset.currentJob?.status === "running" || dataset.status === "processing") return "processing";
  if (["invalid", "needs_review", "error"].includes(dataset.status)) return "error";
  return dataset.generated ? "ready" : "new";
}

export function App() {
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [style, setStyle] = useState<"natural" | "thermal">("natural");
  const [engineReady, setEngineReady] = useState(false);
  const [status, setStatus] = useState("Загрузка каталога…");
  const [error, setError] = useState<string | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [uploading, setUploading] = useState(false);

  const selected = useMemo(() => datasets.find((dataset) => dataset.id === selectedId) || null, [datasets, selectedId]);
  const loadCatalog = useCallback(async () => {
    try {
      const next = await fetchDatasets();
      setDatasets(next);
      setSelectedId((current) => current && next.some((dataset) => dataset.id === current) ? current : next[0]?.id || null);
      setStatus(`${next.length} наборов готовы к просмотру`);
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
      setStatus("Каталог недоступен");
    }
  }, []);
  useEffect(() => { void loadCatalog(); }, [loadCatalog]);
  useEffect(() => { setStyle("natural"); setJob(null); setError(null); }, [selectedId]);

  const runProcessing = useCallback(async () => {
    if (!selected) return;
    setJob(null); setError(null);
    try {
      let next = await processDataset(selected.id);
      setJob(next);
      while (next.status === "queued" || next.status === "running") {
        await sleep(600);
        next = await fetchJob(next.id);
        setJob(next);
      }
      if (next.status === "error") throw new Error(next.error || "Ошибка обработки");
      await loadCatalog();
      setStatus("Слой готов к просмотру");
    } catch (cause) { setError(cause instanceof Error ? cause.message : String(cause)); }
  }, [loadCatalog, selected]);

  const handleUpload = useCallback(async (file: File) => {
    setUploading(true); setError(null); setStatus(`Загружаем ${file.name} · ${formatBytes(file.size)}`);
    try {
      const result = await uploadDataset(file);
      await loadCatalog(); setSelectedId(result.dataset.id); setJob(result.job); setStatus("Файл принят, подготовка идёт в фоне");
      let next = result.job;
      while (next.status === "queued" || next.status === "running") { await sleep(600); next = await fetchJob(next.id); setJob(next); }
      await loadCatalog();
      if (next.status === "error") setError(next.error || "Ошибка обработки файла");
    } catch (cause) { setError(cause instanceof Error ? cause.message : String(cause)); setStatus("Ошибка загрузки"); }
    finally { setUploading(false); }
  }, [loadCatalog]);

  const detailRows = selected ? [
    ["Размер", `${number.format(selected.width)} × ${number.format(selected.height)}`],
    ["Каналы", String(selected.bands)],
    ["Разрядность", `${selected.bits_per_sample.join(", ")} бит`],
    ["CRS", selected.crs || "не определена"],
    ["NoData", selected.nodata === null ? "нет" : String(selected.nodata)],
    ["Границы", selected.bounds ? selected.bounds.map((value) => value.toFixed(5)).join(", ") : "нет"],
    ["Overviews", selected.has_overviews ? `${selected.overview_count ?? ""} уровней`.trim() : "нет"],
  ] : [];

  return <div className="app-shell">
    <div className="map-layer"><CesiumMap dataset={selected} style={style} onEngineReady={setEngineReady} onError={setError} /></div>
    <header className="topbar"><div className="brand"><span className="brand-mark">G</span><strong>GeoScan</strong><span>GeoTIFF Explorer</span></div><div className={`engine-badge ${engineReady ? "online" : "starting"}`}><span className="engine-dot" />{engineReady ? "CesiumJS · локальный bundle" : "Запуск CesiumJS…"}</div></header>
    <aside className="sidebar">
      <div className="sidebar-head"><div><p className="eyebrow">Каталог данных</p><h1>Слои исследования</h1></div><button className="icon-button" onClick={() => void loadCatalog()} title="Обновить каталог">↻</button></div>
      <label className={`upload-button ${uploading ? "disabled" : ""}`}><span>＋</span>{uploading ? "Загрузка…" : "Добавить GeoTIFF"}<input type="file" accept=".tif,.tiff,image/tiff" disabled={uploading} onChange={(event) => { const file = event.target.files?.[0]; if (file) void handleUpload(file); event.currentTarget.value = ""; }} /></label>
      <div className="dataset-list">{datasets.map((dataset) => <button key={dataset.id} className={`dataset-card ${selectedId === dataset.id ? "selected" : ""}`} onClick={() => setSelectedId(dataset.id)}><span className="kind-icon">{kindIcons[dataset.kind]}</span><span className="card-copy"><strong title={dataset.name}>{dataset.name}</strong><small>{kindNames[dataset.kind]} · {number.format(dataset.width)}×{number.format(dataset.height)}</small></span><span className={`status-pill ${datasetStatus(dataset)}`} title={dataset.message || datasetStatus(dataset)} /></button>)}</div>
      {selected && <section className="details"><div className="details-title"><span className="kind-icon">{kindIcons[selected.kind]}</span><div><p className="eyebrow">{kindNames[selected.kind]}</p><h2>{selected.name}</h2></div></div>{(selected.message || error) && <div className="message">{error || selected.message}</div>}<dl className="metadata">{detailRows.map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value}</dd></div>)}</dl>{selected.kind === "thermal" && <label className="style-control">Цветовая схема<select value={style} onChange={(event) => setStyle(event.target.value as "natural" | "thermal")}><option value="natural">Исходные значения</option><option value="thermal">Тепловая шкала</option></select></label>}<button className="primary-button" onClick={() => void runProcessing()} disabled={job?.status === "running" || job?.status === "queued"}>{selected.generated ? "Пересобрать слой" : "Подготовить слой"}</button>{job && <div className="job-status"><div className="job-line"><span>{job.message || "Обработка"}</span><b>{job.percent}%</b></div><div className="progress"><span style={{ width: `${job.percent}%` }} /></div></div>}</section>}
      <footer><span className="dot" />{status}</footer>
    </aside>
    <div className="map-hint">{engineReady ? "Колесо мыши — масштаб · зажмите кнопку — вращение" : "Загрузка локального 3D-движка…"}</div>
  </div>;
}
