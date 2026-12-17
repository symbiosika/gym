/**
 * HTTP client for the data critics, the Python service in `critics/` of this
 * repository. It runs next to the app in the same compose stack and is
 * reached over the internal network, so it is a part of GYM, not an
 * integration that may be missing.
 *
 * The critics are the single source of truth for dataset analysis: they take
 * a zipped LeRobot dataset, run the hard critics (kinematics, video) and the
 * soft critics (a vision-language model) over every episode and return
 * scores, verdicts (accept / review / reject), flags and the
 * recording-session profile. GYM never analyses data itself; it uploads,
 * starts a job, mirrors the result and shows it to the operator.
 *
 * Configuration:
 *   CRITICS_URL      base URL, defaults to the compose service name in the
 *                    container and to the port of docker-compose.critics.yml
 *                    when the API runs on the host with `bun run dev`
 *   CRITICS_API_KEY  optional; sent as X-API-Key when the service is protected
 */
import log from "@framework/lib/log";

/** Where the critics run when nothing is configured: the dev compose service on the host. */
const DEFAULT_CRITICS_URL = "http://localhost:8080";

export class CriticsError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message);
    this.name = "CriticsError";
  }
}

/** GET /jobs/{id}/episodes/{ep}/frames: the values as stored, nothing judged */
export interface CriticsEpisodeFrames {
  episode: number;
  fps: number;
  frames: number;
  /** seconds since the start of the episode, one per frame; null when the dataset keeps none */
  timestamp: number[] | null;
  /** which state feature a commanded action feature belongs to, as the critics read the robot */
  pairs: { state: string; action: string; kind: string; arm: string | null; active: boolean }[];
  /** every numeric feature: its dimension names and one row per frame (null where a value is missing) */
  features: { key: string; names: string[]; values: (number | null)[][] }[];
}

/** GET /health */
export interface CriticsHealth {
  status: string;
  auth: boolean;
  version: string;
  gemini_key: boolean;
  openrouter_key: boolean;
}

/** POST /upload and GET /datasets rows */
export interface CriticsDatasetSummary {
  name: string;
  path: string;
  robot_type?: string | null;
  episodes?: number | null;
  fps?: number | null;
  cameras?: string[];
  task?: string | null;
  version?: string | null;
  error?: string;
}

export type CriticsJobStatus = "queued" | "preparing" | "running" | "done" | "failed";

/** GET /jobs/{id} */
export interface CriticsJob {
  job_id: string;
  status: CriticsJobStatus;
  dataset: string;
  spec_name?: string;
  created_at?: string;
  updated_at?: string;
  progress?: Record<string, { done: number; total: number }>;
  counts?: Record<string, number>;
  include?: number[];
  review?: number[];
  exclude?: number[];
  n_episodes?: number;
  timing_s?: Record<string, number>;
  error?: string;
}

/** GET /critics rows: one hard critic with the parameters it runs with unless a spec says otherwise. */
export interface CriticsHardCriticInfo {
  id: string;
  description: string;
  default_params: Record<string, unknown>;
}

/** GET /specs rows */
export interface CriticsSpecInfo {
  name: string;
  task?: string | null;
  robot?: string | null;
  error?: string;
}

/**
 * What the episodes of a run are: demonstrations judged as training data, or
 * rollouts of a trained policy judged on the outcome of the task. The critics
 * take it per job (`purpose` of POST /jobs) and apply it over the skill's spec,
 * so one spec serves both kinds of block.
 */
export type CriticsPurpose = "recording" | "evaluation";

/**
 * Run facts of one dataset, laid over the skill's spec by the critics for that
 * run (`spec_overrides` of POST /jobs); the stored spec is untouched. Only the
 * robot and the task, never the judgement.
 */
export type SpecOverrides = {
  robot?: { active_arms?: ("left" | "right")[] };
  task?: { instruction?: string; objects?: { name: string; description?: string; role?: ObjectRole }[] };
};

/** The roles of an object in the task, as the critics name them (`TaskObject.role`). */
export const OBJECT_ROLES = ["target_object", "target_zone", "distractor", "tool", "other"] as const;
export type ObjectRole = (typeof OBJECT_ROLES)[number];

export interface CriticsRunOptions {
  episodes?: number[] | null;
  /** look at no more than this many episodes, spread evenly over the dataset (a sample) */
  max_episodes?: number | null;
  /** episodes looked at in addition to the sample, picked by number */
  include_episodes?: number[] | null;
  /** a contact sheet of every episode, not only of the ones not accepted */
  sheets_for_all?: boolean;
  run_hard?: boolean;
  run_soft?: boolean;
  contact_sheets?: boolean;
  workers?: number;
  /** corrected prompts { episode index: prompt }: every critic judges the episode against this one */
  prompts?: Record<string, string> | null;
}

/** One critic's result inside an episode of report.json (lerobot_critics.critics.base.CriticResult). */
export interface CriticResult {
  id: string;
  kind: "hard" | "soft";
  weight: number;
  score: number | null;
  gate: boolean;
  gate_below: number;
  gate_failed: boolean;
  flags: string[];
  metrics: Record<string, unknown>;
  evidence: string[];
  error: string | null;
  /** for a success criterion (`vlm.<id>`): the words the model was asked, set by GYM from the spec of its run */
  question?: string;
}

/** lerobot_critics.scoring.EpisodeScore */
export interface EpisodeScore {
  episode: number;
  hard_score: number | null;
  soft_score: number | null;
  total: number | null;
  verdict: "accept" | "review" | "reject";
  gates_failed: string[];
  flags: string[];
  reasons: string[];
}

/** lerobot_critics.runner.EpisodeReport */
export interface EpisodeReport {
  episode: number;
  /** the task the episode was judged with: a corrected prompt if the run was handed one */
  task: string;
  /** the task recorded in the dataset, when the run judged against a corrected prompt */
  recorded_task?: string | null;
  length: number;
  duration_s: number;
  hard: CriticResult[];
  soft: CriticResult[];
  score: EpisodeScore;
  keyframes: Record<string, unknown>;
  error: string | null;
}

/** One indicator of the recording-session profile (lerobot_critics.session_profile). */
export interface ProfileIndicator {
  id: string;
  group: string;
  label: string;
  unit: string;
  value: number | null;
  low?: number | null;
  high?: number | null;
  status: "good" | "warn" | "bad" | "info";
  what?: string;
  so_what?: string;
  action?: string;
  display?: string;
  display_extra?: string;
  [key: string]: unknown;
}

export interface SessionProfile {
  groups: { id: string; title: string; intro: string }[];
  indicators: ProfileIndicator[];
  cameras?: unknown[];
  grasp_points?: unknown;
  status_counts?: Record<string, number>;
  headline?: string;
  error?: string;
}

/** lerobot_critics.runner.DatasetReport (report.json) */
export interface DatasetReport {
  dataset: string;
  dataset_name: string;
  spec_name: string;
  spec: Record<string, unknown>;
  created_at: string;
  robot_type: string;
  fps: number;
  cameras: string[];
  /** the episodes this run looked at */
  n_episodes: number;
  /** the episodes the dataset holds; more than n_episodes for a sample (absent from older services) */
  dataset_episodes?: number;
  /** the meaning of every flag the run raised (absent from older services) */
  flag_docs?: Record<string, string>;
  counts: Record<string, number>;
  include: number[];
  review: number[];
  exclude: number[];
  flag_counts: Record<string, number>;
  dataset_stats: Record<string, unknown>;
  dataset_summaries: Record<string, Record<string, unknown>>;
  dataset_flags: Record<string, string>;
  metric_docs: Record<string, unknown>;
  session_profile: SessionProfile;
  timing_s: Record<string, number>;
  /** findings a person downgraded after the run (PUT /jobs/{id}/overrides); absent on an untouched run */
  overrides?: { ignore_flags?: string[]; review_flags?: string[]; disabled_critics?: string[] };
  episodes: EpisodeReport[];
}

/** PUT /jobs/{id}/overrides: the findings to downgrade for one run. Replaces the previous overrides. */
export interface CriticsOverrides {
  /** informational: as if never raised */
  ignore_flags: string[];
  /** a warning: caps the episode at review instead of rejecting it */
  review_flags: string[];
  /** critics that do not apply to this dataset (ids such as tracking_error, or vlm): no weight, no gate, no flags */
  disabled_critics: string[];
}

/** selection.json (lerobot_critics.report.build_selection) */
export interface SelectionReason {
  verdict: "accept" | "review" | "reject";
  total: number | null;
  cause: "" | "gate" | "flag" | "soft" | "score" | "error";
  why: string;
  blocking: string[];
  gates: string[];
  flags: string[];
  reasons: string[];
}

export interface CriticsSelection {
  dataset: string;
  spec: string;
  include: number[];
  review: number[];
  exclude: number[];
  ranges: Record<string, string>;
  include_with_review: number[];
  reasons: Record<string, SelectionReason>;
  switchable: { flag: string; effect: string; episodes: number[]; decides: number[]; would_accept: number[]; critics: string[] }[];
}

/** What to merge: per source dataset the episodes of it that were selected. */
export interface MergeRequest {
  /** per source a link to the zip (`dataset`) or one link per part of it (`dataset_parts`) */
  sources: (({ dataset: string } | { dataset_parts: string[] }) & {
    episodes: number[];
    name?: string;
    /** episode index → the prompt to write instead of the recorded one; the source is never changed */
    prompts?: Record<string, string>;
  })[];
  name: string;
  with_videos?: boolean;
}

/**
 * One episode as the critics' analyses over a selection read it: the metrics
 * of its `diversity` result as mirrored, and the prompt it counts with now.
 */
export interface AnalysisEpisode {
  id: string;
  /** scenes never span two datasets */
  dataset: string;
  /** its index in the dataset */
  order: number;
  prompt: string | null;
  metrics: Record<string, unknown>;
}

/** A held-out-scene test: can `y` be told from a signal for scenes the model never saw. */
export interface CueTest {
  accuracy: number;
  /** the share of the most frequent class */
  chance: number;
  /** (accuracy - chance) / (1 - chance), 0..1 */
  lift: number;
  n: number;
  classes: number;
  scenes: number;
  method: "knn" | "logistic";
  /** this test raised the finding it belongs to (an older critics service leaves it out) */
  cue?: boolean;
}

/** What a finding over a selection rests on: the tests behind it, and whether it is about the recordings or the evaluation's rollouts. */
export interface ShortcutFinding {
  scope: "recordings" | "evaluation";
  /** paths into the analysis: "start_cue.arm", "background.prompt", "layout.position_cue", "evaluation", "counterfactual" */
  tests: string[];
}

/** The critics' shortcut figures over a selection (lerobot_critics.shortcuts.analyse). */
export interface ShortcutAnalysis {
  n: number;
  prompts: Record<string, number>;
  arms: Record<string, number>;
  scenes: { n: number; threshold: number; method: string; episodes_per_scene: Record<string, number> };
  background: { prompt: CueTest | null; arm: CueTest | null };
  start_cue: { arm: CueTest | null; prompt: CueTest | null };
  end_cue: { prompt: CueTest | null };
  counterfactual: {
    scenes: number;
    scenes_multi_prompt: number;
    episodes_with_partner: number;
    prompts_per_scene: Record<string, number>;
    answered_by_arm: number | null;
  } | null;
  layout: {
    cell_cm: number;
    cells: number;
    cells_multi_prompt: number;
    episodes_in_shared_cells: number;
    per_prompt: Record<string, { n: number; cells: number; std_cm: number[] }>;
    position_cue: CueTest | null;
  } | null;
  evaluation: {
    n: number;
    in_range: number;
    distance_ratio_median: number;
    predicted_arm: Record<string, number> | null;
    arm_confidence: number | null;
  } | null;
  flags: Record<string, string>;
  /** per flag: the tests it rests on and its scope (an older critics service leaves it out) */
  findings?: Record<string, ShortcutFinding>;
}

export type PromptCheckStatus = "ok" | "propose" | "review" | "no_signature";

/** The critics' word on one episode's prompt (lerobot_critics.shortcuts.align_prompts). */
export interface PromptCheckRow {
  id: string;
  prompt: string | null;
  status: PromptCheckStatus;
  proposed?: string | null;
  confidence?: number;
  votes?: Record<string, number>;
  /** mode "groups": the appearance group the episode fell into */
  group?: number | null;
  reason?: "few_examples" | "look_alike" | "uncertain";
}

export interface PromptCheck {
  /** "reference": checked against other episodes' prompts; "groups": grouped by appearance for a person to name */
  mode: "reference" | "groups";
  prompts: Record<string, number>;
  candidates: string[];
  confusable?: { prompts: string[]; rate: number }[];
  episodes: PromptCheckRow[];
  counts?: Record<string, number>;
}

export const criticsBaseUrl = (): string => process.env.CRITICS_URL?.trim().replace(/\/+$/, "") || DEFAULT_CRITICS_URL;

const headers = (extra: Record<string, string> = {}): Record<string, string> => {
  const key = process.env.CRITICS_API_KEY?.trim();
  return key ? { "X-API-Key": key, ...extra } : extra;
};

async function request(path: string, init: RequestInit = {}): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(`${criticsBaseUrl()}${path}`, { ...init, headers: headers(init.headers as Record<string, string>) });
  } catch (error) {
    throw new CriticsError(`Data critics service unreachable: ${error instanceof Error ? error.message : String(error)}`, 503);
  }
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    let detail = text;
    try {
      const parsed = JSON.parse(text) as { detail?: unknown };
      if (parsed.detail) detail = typeof parsed.detail === "string" ? parsed.detail : JSON.stringify(parsed.detail);
    } catch {
      /* plain text */
    }
    throw new CriticsError(`Data critics ${res.status}: ${detail || res.statusText}`, res.status);
  }
  return res;
}

const json = async <T>(path: string, init: RequestInit = {}): Promise<T> => (await request(path, init)).json() as Promise<T>;

export const criticsClient = {
  health: () => json<CriticsHealth>("/health"),
  specs: () => json<CriticsSpecInfo[]>("/specs"),
  /** The hard critics the service knows, with their default parameters. */
  hardCritics: () => json<CriticsHardCriticInfo[]>("/critics"),

  /** One stored spec, as the service holds it (its YAML read back as an object). */
  spec: (name: string) => json<Record<string, unknown>>(`/specs/${encodeURIComponent(name)}`),

  /** Is a spec of this name stored in the service? `GET /specs/{name}` answers 404 for one that is not. */
  async specExists(name: string): Promise<boolean> {
    try {
      await request(`/specs/${encodeURIComponent(name)}`);
      return true;
    } catch (error) {
      if (error instanceof CriticsError && error.status === 404) return false;
      throw error;
    }
  },

  /** Store a spec under `name`; an existing spec of that name is replaced. The service validates the spec. */
  putSpec: (name: string, spec: Record<string, unknown>) =>
    json<{ name: string }>(`/specs/${encodeURIComponent(name)}`, {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(spec),
    }),

  /** Remove a stored spec. Skills that name it fall back to the automatic spec on their next upload. */
  async deleteSpec(name: string): Promise<void> {
    await request(`/specs/${encodeURIComponent(name)}`, { method: "DELETE" });
  },
  datasets: () => json<CriticsDatasetSummary[]>("/datasets"),

  /** Upload a zipped LeRobot dataset; the service extracts it under its data directory as `name`. */
  async upload(zip: Blob, fileName: string, name: string): Promise<CriticsDatasetSummary> {
    const form = new FormData();
    form.append("file", zip, fileName);
    return json<CriticsDatasetSummary>(`/upload?name=${encodeURIComponent(name)}`, { method: "POST", body: form });
  },

  /** Start an analysis; `spec` is a stored spec name, an inline spec or null for an auto-generated one. */
  async createJob(
    /** a link to the zip, or one link per part of it in order (lib/gym/datasets.ts, `datasetLinks`) */
    source: { dataset: string } | { dataset_parts: string[] },
    spec: string | Record<string, unknown> | null,
    options: CriticsRunOptions = {},
    purpose: CriticsPurpose = "recording",
    /** with spec null: false keeps the generated spec with the job instead of storing it as "<dataset>-auto" */
    storeAutoSpec = true,
    /** the run facts of this one dataset, laid over the spec by the critics */
    specOverrides: SpecOverrides | null = null,
  ): Promise<{ job_id: string; status: string }> {
    return json(`/jobs`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        ...source,
        spec,
        purpose,
        options,
        ...(storeAutoSpec ? {} : { store_auto_spec: false }),
        ...(specOverrides ? { spec_overrides: specOverrides } : {}),
      }),
    });
  },

  job: (jobId: string) => json<CriticsJob>(`/jobs/${encodeURIComponent(jobId)}`),

  /**
   * Downgrade findings of a finished run and let the critics replay its
   * verdicts. The critic results stay what the run found; the report carries
   * the overrides, and two empty lists restore the run as it was scored.
   */
  setOverrides: (jobId: string, overrides: CriticsOverrides) =>
    json<{ job_id: string; overrides: CriticsOverrides; counts: Record<string, number> }>(`/jobs/${encodeURIComponent(jobId)}/overrides`, {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(overrides),
    }),
  report: (jobId: string) => json<DatasetReport>(`/jobs/${encodeURIComponent(jobId)}/report`),
  selection: (jobId: string) => json<CriticsSelection>(`/jobs/${encodeURIComponent(jobId)}/selection`),

  /** The run as AI-readable Markdown (summary | flagged | full). */
  async markdown(jobId: string, detail: "summary" | "flagged" | "full" = "summary"): Promise<string> {
    return (await request(`/jobs/${encodeURIComponent(jobId)}/markdown?detail=${detail}`)).text();
  },

  /** The visual report as one self-contained HTML page. */
  async reportHtml(jobId: string, top = 5): Promise<string> {
    return (await request(`/jobs/${encodeURIComponent(jobId)}/report.html?top=${top}`)).text();
  },

  /**
   * The visual report drawn from a report.json GYM holds, for a run whose job
   * directory the critics no longer have. Stateless on their side, so the
   * contact sheets of the run are not in it.
   */
  async renderReportHtml(report: DatasetReport, top = 5): Promise<string> {
    return (
      await request(`/render/report.html?top=${top}`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(report) })
    ).text();
  },

  /** The AI-readable Markdown drawn from a report.json GYM holds, like `renderReportHtml`. */
  async renderMarkdown(report: DatasetReport, detail: "summary" | "flagged" | "full" = "summary"): Promise<string> {
    return (
      await request(`/render/markdown?detail=${detail}`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(report) })
    ).text();
  },

  /**
   * The selected episodes of several datasets as **one** LeRobot dataset.
   * The critics service holds the uploaded data, so it does the merging: the
   * episodes are renumbered without gaps, the task tables are joined and the
   * result is a v2.1 dataset that goes straight into training.
   */
  /** The shortcut figures over a selection: nothing is fetched, nothing kept (`POST /analyses/shortcuts`). */
  analyseShortcuts: (body: { episodes: AnalysisEpisode[]; evaluation?: AnalysisEpisode[] }) =>
    json<ShortcutAnalysis>(`/analyses/shortcuts`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) }),

  /** Does each episode's prompt fit what it picked, against reference episodes (`POST /analyses/prompts`). */
  analysePrompts: (body: { episodes: AnalysisEpisode[]; reference: AnalysisEpisode[]; candidates: string[] }) =>
    json<PromptCheck>(`/analyses/prompts`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) }),

  merge: (body: MergeRequest) =>
    request(`/merge`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) }),

  /** The camera videos of one episode of a job's dataset, with the episode's window in a packed file. */
  episodeVideos: (jobId: string, episode: number) =>
    json<{ camera: string; available: boolean; from_s: number | null; to_s: number | null }[]>(
      `/jobs/${encodeURIComponent(jobId)}/episodes/${episode}/videos`,
    ),

  /** One camera video of an episode, streamed; a `range` header is passed on so a player can seek. */
  episodeVideo: (jobId: string, episode: number, camera: string, range?: string | null) =>
    request(`/jobs/${encodeURIComponent(jobId)}/episodes/${episode}/video?camera=${encodeURIComponent(camera)}`, {
      headers: range ? { range } : {},
    }),

  /** The recorded numbers of one episode of a job's dataset, frame by frame, with the state/action pairs. */
  episodeFrames: (jobId: string, episode: number) =>
    json<CriticsEpisodeFrames>(`/jobs/${encodeURIComponent(jobId)}/episodes/${episode}/frames`),

  /** Any artifact of a job (contact sheets, composites, csv), streamed through. */
  file: (jobId: string, path: string) => request(`/jobs/${encodeURIComponent(jobId)}/files/${path.split("/").map(encodeURIComponent).join("/")}`),

  async deleteJob(jobId: string): Promise<void> {
    await request(`/jobs/${encodeURIComponent(jobId)}`, { method: "DELETE" }).catch((error) => {
      log.error(`gym: could not delete critics job ${jobId}: ${error instanceof Error ? error.message : String(error)}`);
    });
  },
};
