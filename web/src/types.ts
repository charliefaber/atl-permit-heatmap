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

export type Geo = "r7" | "r8" | "r9" | "neighborhood" | "npu";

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
  /** content-hashed cube files per geography: core metrics, and the per-category split */
  cubes: Record<Geo, { core: string; cat: string }>;
  /** per preset view: one cube per geography */
  view_cubes: Record<string, Record<Geo, string>>;
}

/** [date, category, value, description, location] */
export type Project = [string, string, number | null, string | null, string | null];

export interface AreaProps {
  name: string;
  slug: string;
  npu: string | null;
  acres: number;
}
