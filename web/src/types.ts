export interface QuarterMeta {
  q: string;
  partial_coverage: boolean;
  covid: boolean;
  transition: boolean;
  citywide_deviation_flag: boolean;
}

export type Filter = Record<string, unknown>;

export interface ViewMeta {
  id: string;
  label: string;
  description: string;
  metric: string;
  value_field: string;
  filter: Filter;
}

export interface Manifest {
  title: string;
  built: string;
  data_through: string;
  as_of_quarter: string;
  /** latest month the data fully covers; the map lands here */
  as_of_month: string;
  /** every month in range, with the index of its quarter in `quarters` */
  months: { m: string; qi: number }[];
  cutover_date: string;
  covid_period: [string, string];
  quarters: QuarterMeta[];
  citywide: { count: number[]; weighted: number[]; value_sum: number[] };
  categories: string[];
  change_labels: Record<string, string>;
  low_value_coverage: number;
  views: ViewMeta[];
  dimensions: Record<string, string[]>;
  value_fields: Record<string, string>;
  builder: { min_baseline_per_year: number; trailing_quarters: number; baseline: string; skip_quarters: string[] };
  credits: { label: string; detail?: string }[];
  /** quantile breaks pooled over every fully covered quarter, keyed by "r9" | "r8" | "r7" */
  bins: {
    main: Record<string, Record<"count" | "value_sum" | "weighted", number[]>>;
    /** per view: "r8" quarterly breaks and "m_r8" monthly breaks */
    views: Record<string, Record<string, number[]>>;
    monthly: Record<string, Record<"count" | "value_sum" | "weighted", number[]>>;
  };
}

export interface HexFile {
  quarter: string;
  res: number;
  h3: string[];
  count: number[];
  weighted: number[];
  change: (number | null)[];
  change_label: number[];
  value_change: (number | null)[];
  value_change_label: number[];
  teardown: number[];
  value_sum: number[];
  value_median: (number | null)[];
  value_coverage: (number | null)[];
  by_category: Record<string, { count: number[]; value_sum: number[] }>;
}

export interface ViewFile {
  quarter: string;
  res: number;
  view: string;
  metric: string;
  h3: string[];
  value: (number | null)[];
  change: (number | null)[];
  change_label: number[];
  value_coverage: (number | null)[];
}

export interface SeriesFile {
  metric: string;
  series: Record<string, (number | null)[]>;
  baseline: Record<string, (number | null)[]>;
}

/** [date, category, value, description, location] */
export type Project = [string, string, number | null, string | null, string | null];

export interface HexDetail {
  series: Record<string, (number | null)[]>;
  baseline: Record<string, (number | null)[]>;
  projects: Record<string, Project[]>;
}

/** One drawable cell for the current layer, quarter and resolution. */
export interface Cell {
  h3: string;
  value: number | null; // the number being colored (metric value or change ratio)
  label: number; // 0 ratio, 1 new activity, 2 no activity, 3 insufficient history (change only)
  coverage: number | null;
  count: number | null;
  idx: number; // row index in the source file
}

/** Change-label codes, shared with pipeline/export.py LABELS. */
export const LABEL = { ratio: 0, new_activity: 1, no_activity: 2, insufficient: 3 } as const;
