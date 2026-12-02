export type DatasetKind =
  | "elevation"
  | "imagery"
  | "thermal"
  | "multispectral"
  | "scalar"
  | "unknown";

export interface Dataset {
  id: string;
  name: string;
  width: number;
  height: number;
  bands: number;
  bits_per_sample: number[];
  sample_format: number[];
  compression: number;
  tiled: boolean;
  tile_size: number[] | null;
  crs: string | null;
  crs_name: string | null;
  bounds: [number, number, number, number] | null;
  bounds_native: number[] | null;
  pixel_size: number[] | null;
  nodata: number | null;
  extra_samples: number[];
  kind: DatasetKind;
  status: string;
  message: string | null;
  valid_percent: number | null;
  statistics: Record<string, number> | null;
  has_overviews: boolean;
  overview_count?: number;
  previewUrl: string | null;
  imageUrl: string | null;
  imageryUrl: string | null;
  thermalImageryUrl: string | null;
  imageryMaxLevel: number | null;
  tilesetUrl: string | null;
  generated: boolean;
  currentJob: Job | null;
}

export interface Job {
  id: string;
  datasetId: string;
  status: "queued" | "running" | "done" | "error";
  percent: number;
  message: string | null;
  error: string | null;
  startedAt?: string;
  finishedAt?: string | null;
  result?: Dataset;
}

export const kindNames: Record<DatasetKind, string> = {
  elevation: "Рельеф",
  imagery: "Изображение",
  thermal: "Тепловой слой",
  multispectral: "Мультиспектральный",
  scalar: "Числовой растр",
  unknown: "Неизвестный тип",
};

export const kindIcons: Record<DatasetKind, string> = {
  elevation: "⌁",
  imagery: "▧",
  thermal: "◉",
  multispectral: "◈",
  scalar: "∿",
  unknown: "?",
};
