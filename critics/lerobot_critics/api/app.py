"""REST API.

    lerobot-critics serve --port 8080
    docker run -p 8080:8080 -v /data:/data -e GEMINI_API_KEY=... lerobot-critics

Endpoints
---------
GET  /health
GET  /critics                      built-in hard critics + defaults
GET  /specs, POST /specs, GET/PUT/DELETE /specs/{name}
POST /specs/auto                   {"dataset": "..."} -> starter spec for a dataset
POST /jobs                         {"dataset": path|url|hf-id, "spec": name|object, "purpose": recording|evaluation, "options": {...}}
GET  /jobs, GET /jobs/{id}, DELETE /jobs/{id}
GET  /jobs/{id}/spec               the spec the job ran with (YAML); "auto" specs are also stored as <dataset>-auto
PUT  /jobs/{id}/overrides          downgrade findings (review / ignore), switch critics off, replay the verdicts
GET  /jobs/{id}/report             report.json
GET  /jobs/{id}/report.md          markdown (for people)
GET  /jobs/{id}/report.html        visual report with charts, printable to PDF (?top=5)
GET  /jobs/{id}/markdown           self-contained AI-readable markdown (?detail=summary|flagged|full&episodes=0,3-5)
GET  /jobs/{id}/selection          include/review/exclude lists + why each episode was filtered
GET  /jobs/{id}/episodes/{ep}      one episode's results
GET  /jobs/{id}/episodes/{ep}/markdown   one episode as AI-readable markdown
GET  /jobs/{id}/episodes/{ep}/videos     the camera videos of an episode (GET .../video?camera= plays one)
GET  /jobs/{id}/episodes/{ep}/frames     the recorded numbers of an episode, frame by frame, with the state/action pairs
GET  /jobs/{id}/files/{path}       any artifact (csv, sheets, composites)
POST /render/report.html           a report.json in the body -> the visual report, no job needed (?top=5)
POST /render/markdown              a report.json in the body -> the AI-readable markdown (?detail=...)
POST /evaluate                     synchronous run of a small episode subset (blocking; ?format=markdown)
GET  /datasets                     datasets found under CRITICS_DATA_DIR
POST /upload                       multipart zip of a LeRobot dataset -> stored under CRITICS_DATA_DIR
POST /merge                        {"name": ..., "sources": [{"dataset": url|path, "episodes": [...], "name": ...}]} ->
                                   the selected episodes of several datasets as one LeRobot v2.1 dataset (zip)
GET  /ui                           minimal web UI (upload, run, browse results)

Where the data comes from
-------------------------
The service does not own the datasets it analyses. The app that owns them keeps
them and hands over a **temporary URL** instead of the bytes: a presigned link
of an object store, or a signed link of the app itself. `/jobs` and `/merge`
take such a URL wherever they take a dataset, fetch what they need into the
working directory of that job or that request, and leave nothing behind when it
is deleted. A link carries a token, so it is never written to a status file and
never logged; that is what the `name` of a merge source is for.

`CRITICS_DATA_DIR` is the root a bare dataset name is resolved against, and what
`/upload`, `/datasets` and the web UI work with. It is there for the CLI, for
local work and for a dataset somebody put there by hand. Nothing the service
does on behalf of an app writes into it.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from .. import __version__
from ..ai_report import render_ai_markdown, render_episode_markdown
from ..critics.registry import list_hard_critics
from ..runner import DatasetReport, RunOptions, parse_episodes
from ..spec.autospec import auto_spec
from ..spec.models import CriticSpec, Purpose, TaskSpec, apply_overrides, load_spec
from .jobs import JobStore
from .sources import DatasetSource, source_label
from .sources import resolve_dataset as resolve_source

JOBS_DIR = Path(os.environ.get("CRITICS_JOBS_DIR", "jobs"))
SPECS_DIR = Path(os.environ.get("CRITICS_SPECS_DIR", "specs_store"))
DATA_DIR = Path(os.environ.get("CRITICS_DATA_DIR", "data"))

API_KEY = os.environ.get("CRITICS_API_KEY")


async def require_api_key(
    request: Request, authorization: str | None = Header(None), x_api_key: str | None = Header(None)
) -> None:
    """Bearer / X-API-Key check, active only when CRITICS_API_KEY is set. /health stays open."""
    if not API_KEY or request.url.path in ("/health", "/", "/ui"):
        return
    token = x_api_key or (
        authorization[7:] if authorization and authorization.lower().startswith("bearer ") else None
    )
    if token != API_KEY:
        raise HTTPException(401, "invalid or missing API key")


app = FastAPI(
    title="lerobot-critics", version=__version__, description=__doc__, dependencies=[Depends(require_api_key)]
)
store = JobStore(JOBS_DIR, DATA_DIR, SPECS_DIR)
SPECS_DIR.mkdir(parents=True, exist_ok=True)


class JobRequest(BaseModel):
    dataset: str | None = Field(
        None, description="Local path (relative to CRITICS_DATA_DIR or absolute), zip URL, or HF repo id"
    )
    datasets: list[str] | None = Field(None, description="Several datasets -> one job per dataset, same spec")
    dataset_parts: list[str] | None = Field(
        None,
        description="One zipped dataset stored in parts: temporary http(s) URLs, fetched in order and "
        "joined into the zip. How an app hands over an archive of several gigabytes it never puts together.",
    )
    spec: str | dict[str, Any] | None = Field(
        None, description="Stored spec name, inline spec object, or null = auto"
    )
    purpose: Purpose | None = Field(
        None,
        description="What the episodes are: 'recording' (demonstrations judged as training data) or "
        "'evaluation' (rollouts of a policy judged on the outcome). Overrides the spec's own purpose "
        "for this run; null keeps it.",
    )
    spec_overrides: dict[str, Any] | None = Field(
        None,
        description="Run facts of this dataset laid over the spec for this run only (the stored spec is "
        "untouched): {'robot': {'active_arms': [...]}, 'task': {'instruction': ..., 'objects': [...]}}. "
        "Only robot.active_arms, task.instruction and task.objects are allowed; any other key answers 422.",
    )
    options: RunOptions = Field(default_factory=RunOptions)
    store_auto_spec: bool = Field(
        True,
        description="With spec=null: keep the generated spec as '<dataset>-auto' in the spec store. "
        "False keeps it with the job only (GET /jobs/{id}/spec, the report), for an app that drafts "
        "a spec from a sample and stores the finished one itself.",
    )

    def all_datasets(self) -> list[DatasetSource]:
        out: list[DatasetSource] = list(self.datasets or [])
        if self.dataset_parts:
            out.insert(0, list(self.dataset_parts))
        if self.dataset:
            out.insert(0, self.dataset)
        if not out:
            raise HTTPException(422, "dataset or datasets required")
        return out


class AutoSpecRequest(BaseModel):
    dataset: str
    active_arms: list[str] | None = None


def _auto_spec_name(dataset: DatasetSource) -> str:
    import re

    stem = source_label(dataset)
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", stem).strip("._") + "-auto"


def _resolve_spec(
    spec: str | dict[str, Any] | None,
    dataset: DatasetSource,
    purpose: Purpose | None = None,
    overrides: dict[str, Any] | None = None,
) -> CriticSpec | None:
    """
    The spec of a run, or None for "generate one from the dataset".

    The automatic spec needs the data, and fetching the data is the job's work,
    not the request's: see JobStore.submit. Only a stored or an inline spec is
    resolved here, because both are on hand. ``purpose`` is the run's word on
    what the episodes are and overrides the spec's; the stored spec stays as it is.
    """
    if spec is None:
        return None
    if isinstance(spec, dict):
        return apply_overrides(load_spec(spec, purpose), overrides)
    path = SPECS_DIR / f"{spec}.yaml"
    if not path.is_file():
        raise HTTPException(404, f"spec '{spec}' not found")
    return apply_overrides(load_spec(path, purpose), overrides)


STATIC_DIR = Path(__file__).parent / "static"


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse("/ui")


@app.get("/ui", response_class=HTMLResponse, include_in_schema=False)
def ui() -> str:
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _dataset_summary(root: Path) -> dict[str, Any]:
    try:
        info = json.loads((root / "meta" / "info.json").read_text())
    except Exception:  # noqa: BLE001
        return {"name": root.name, "path": str(root), "error": "unreadable info.json"}
    task = None
    tp = root / "meta" / "tasks.jsonl"
    if tp.is_file():
        first = tp.read_text().splitlines()[:1]
        if first:
            task = json.loads(first[0]).get("task")
    return {
        "name": str(root.relative_to(DATA_DIR)) if root.is_relative_to(DATA_DIR) else str(root),
        "path": str(root),
        "robot_type": info.get("robot_type"),
        "episodes": info.get("total_episodes"),
        "fps": info.get("fps"),
        "cameras": [k for k, v in info.get("features", {}).items() if v.get("dtype") in ("video", "image")],
        "task": task,
        "version": info.get("codebase_version"),
    }


@app.get("/datasets")
def list_datasets() -> list[dict[str, Any]]:
    """LeRobot datasets under CRITICS_DATA_DIR (any depth <= 3)."""
    out = []
    if DATA_DIR.is_dir():
        for info in sorted(DATA_DIR.glob("*/meta/info.json")) + sorted(DATA_DIR.glob("*/*/meta/info.json")):
            out.append(_dataset_summary(info.parent.parent))
    return out


@app.post("/upload", status_code=201)
async def upload_dataset(file: UploadFile = File(...), name: str | None = None) -> dict[str, Any]:
    """Upload a zipped LeRobot dataset; it is extracted to CRITICS_DATA_DIR/<name>."""
    import shutil
    import zipfile

    stem = name or Path(file.filename or "dataset").stem
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem).strip("._") or "dataset"
    dest = DATA_DIR / stem
    if dest.exists():
        raise HTTPException(409, f"dataset '{stem}' already exists")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp_zip = DATA_DIR / f".{stem}.upload.zip"
    with tmp_zip.open("wb") as f:
        while chunk := await file.read(1 << 20):
            f.write(chunk)
    try:
        tmp_dir = DATA_DIR / f".{stem}.extract"
        shutil.rmtree(tmp_dir, ignore_errors=True)
        with zipfile.ZipFile(tmp_zip) as z:
            z.extractall(tmp_dir)
        infos = list(tmp_dir.rglob("meta/info.json"))
        if not infos:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise HTTPException(400, "zip does not contain a LeRobot dataset (meta/info.json)")
        shutil.move(str(infos[0].parent.parent), str(dest))
        shutil.rmtree(tmp_dir, ignore_errors=True)
    finally:
        tmp_zip.unlink(missing_ok=True)
    return _dataset_summary(dest)


class MergeSourceRequest(BaseModel):
    dataset: str | None = Field(
        None,
        description=(
            "A temporary http(s) URL to the zipped dataset, a dataset name under "
            "CRITICS_DATA_DIR, or an absolute path"
        ),
    )
    dataset_parts: list[str] | None = Field(
        None, description="Instead of `dataset`: the zip in parts, temporary http(s) URLs joined in order"
    )
    episodes: list[int] = Field(..., description="The episode indexes of that dataset to take over")
    name: str | None = Field(
        None,
        description=(
            "The name of this source inside the merged dataset and its manifest. "
            "Give it when the source is a URL: a link carries a token, not a name."
        ),
    )
    prompts: dict[int, str] | None = Field(
        None,
        description=(
            "Per episode index: the prompt (task) to write into the merged dataset instead of the one "
            "the episode was recorded with. The source itself is never changed."
        ),
    )

    def source(self) -> DatasetSource:
        if self.dataset_parts:
            return list(self.dataset_parts)
        if self.dataset:
            return self.dataset
        raise HTTPException(422, "dataset or dataset_parts required")


class MergeRequest(BaseModel):
    sources: list[MergeSourceRequest] = Field(
        ..., description="The datasets and the episodes selected from them"
    )
    name: str = Field("merged", description="Name of the merged dataset, used for the folder inside the zip")
    with_videos: bool = Field(True, description="Take the videos over as well (off: parquet and meta only)")


@app.post("/merge")
def merge(req: MergeRequest) -> Response:
    """
    The selected episodes of several datasets as **one** LeRobot dataset, zipped.

    This is what a finished gym session hands to training: the episodes of every
    upload that survived the selection, renumbered without gaps, with one task
    table and one ``meta/info.json``. The output is the v2.1 layout, whatever the
    sources were. Datasets that do not fit together (other fps, other features)
    are refused with 400 rather than merged into something unusable.

    The service does not keep the datasets: a source is normally a temporary URL
    the owning app hands over, it is fetched into the working directory of this
    one request, and everything goes when the response has been streamed.
    """
    import shutil
    import tempfile
    import zipfile

    from ..merge import MergeError, MergeSource, merge_datasets, merge_manifest

    if not req.sources:
        raise HTTPException(400, "no sources given")
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", req.name).strip("._") or "merged"
    from starlette.background import BackgroundTask

    work = Path(tempfile.mkdtemp(prefix="critics-merge-"))
    # the work area goes when the answer has been streamed, or at once when
    # there is no answer to stream
    streaming = False
    try:
        sources = []
        for i, src in enumerate(req.sources):
            if not src.episodes:
                continue
            source = src.source()
            label = src.name or source_label(source)
            try:
                # each source into its own directory of this request's work area,
                # so two sources cannot overwrite each other and everything goes
                # together in the finally below
                root = resolve_source(source, work / f"src{i}", DATA_DIR)
            except FileNotFoundError as e:
                raise HTTPException(404, f"dataset not found: {label}") from e
            except HTTPException:
                raise
            except Exception as e:  # noqa: BLE001
                raise HTTPException(502, f"could not fetch {label}: {type(e).__name__}") from e
            sources.append(
                MergeSource(
                    root=root,
                    episodes=sorted(set(src.episodes)),
                    name=label,
                    prompts={int(k): v for k, v in (src.prompts or {}).items() if v and v.strip()},
                )
            )
        if not sources:
            raise HTTPException(400, "no episodes selected")
        try:
            result = merge_datasets(sources, work / stem, with_videos=req.with_videos)
        except MergeError as e:
            raise HTTPException(400, str(e)) from e

        manifest = merge_manifest(result, stem)
        (work / stem / "manifest.json").write_text(json.dumps(manifest, indent=2))
        archive = work / f"{stem}.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            for f in sorted((work / stem).rglob("*")):
                if f.is_file():
                    z.write(f, f"{stem}/{f.relative_to(work / stem)}")
        # streamed from the disc, never read into memory: the selection of a
        # few datasets of several gigabytes each is a zip of the same order
        response = FileResponse(
            archive,
            media_type="application/zip",
            filename=f"{stem}.zip",
            headers={
                "X-Merged-Episodes": str(manifest["episodes"]),
                "X-Merged-Frames": str(manifest["frames"]),
            },
            background=BackgroundTask(shutil.rmtree, work, ignore_errors=True),
        )
        streaming = True
        return response
    finally:
        if not streaming:
            shutil.rmtree(work, ignore_errors=True)


class AnalysisEpisode(BaseModel):
    id: str = Field(..., description="The caller's id of the episode; answers refer to it")
    dataset: str = Field("", description="The dataset it belongs to: scenes never span two datasets")
    order: int = Field(0, description="Its position in the dataset (the episode index)")
    prompt: str | None = Field(
        None, description="The prompt it counts with now; falls back to the one the critics recorded"
    )
    metrics: dict[str, Any] = Field(
        default_factory=dict, description="The metrics of its `diversity` result, as report.json carries them"
    )

    def episode(self):
        from ..shortcuts import episode_from

        return episode_from(self.metrics, self.id, self.dataset, self.order, self.prompt)


class ShortcutRequest(BaseModel):
    episodes: list[AnalysisEpisode] = Field(..., description="The selection: recorded episodes")
    evaluation: list[AnalysisEpisode] = Field(
        default_factory=list, description="Rollouts of an evaluation: their start poses are compared"
    )
    params: dict[str, Any] = Field(default_factory=dict, description="Overrides of shortcuts.DEFAULTS")


class PromptRequest(BaseModel):
    episodes: list[AnalysisEpisode] = Field(..., description="The episodes whose prompts are checked")
    reference: list[AnalysisEpisode] = Field(
        default_factory=list,
        description="Episodes whose prompts are taken as right (other datasets of the task)",
    )
    candidates: list[str] = Field(default_factory=list, description="Every prompt the task knows")
    params: dict[str, Any] = Field(default_factory=dict)


@app.post("/analyses/shortcuts")
def analyses_shortcuts(req: ShortcutRequest) -> dict[str, Any]:
    """
    Shortcuts a policy could learn instead of the prompt, over a **selection** of episodes
    from any number of datasets: background, start pose, counterfactual scenes, layout, and
    the start poses of an evaluation against the recorded ones. The caller hands over the
    `diversity` metrics it mirrored from the reports; nothing is fetched and nothing is kept.
    See ``lerobot_critics.shortcuts``.
    """
    from ..shortcuts import analyse

    return analyse([e.episode() for e in req.episodes], [e.episode() for e in req.evaluation], req.params)


@app.post("/analyses/prompts")
def analyses_prompts(req: PromptRequest) -> dict[str, Any]:
    """
    Does each episode's prompt fit what it picked? Every episode is placed among the reference
    episodes by the appearance of the picked object and gets ``ok``, ``propose`` (with the
    prompt that fits), ``review`` or ``no_signature``. Without two prompts to learn from, the
    episodes are grouped by appearance for a person to name. Nothing is changed or kept.
    """
    from ..shortcuts import align_prompts

    return align_prompts(
        [e.episode() for e in req.episodes], [e.episode() for e in req.reference], req.candidates, req.params
    )


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "auth": bool(API_KEY),
        "version": __version__,
        "gemini_key": bool(os.environ.get("GEMINI_API_KEY")),
        "openrouter_key": bool(os.environ.get("OPENROUTER_API_KEY")),
        "jobs_dir": str(JOBS_DIR),
        "data_dir": str(DATA_DIR),
    }


@app.get("/critics")
def critics() -> list[dict[str, Any]]:
    return list_hard_critics()


@app.get("/metrics")
def metrics(critic: str | None = None) -> list[dict[str, Any]]:
    """What and how every hard-critic metric is measured (optionally for one critic)."""
    from ..metrics_doc import all_metric_docs

    return all_metric_docs(critic)


# ---------------------------------------------------------------- specs
@app.get("/specs")
def list_specs() -> list[dict[str, Any]]:
    out = []
    for p in sorted(SPECS_DIR.glob("*.yaml")):
        try:
            d = yaml.safe_load(p.read_text())
            out.append(
                {
                    "name": p.stem,
                    "task": d.get("task", {}).get("instruction"),
                    "robot": d.get("robot", {}).get("type"),
                }
            )
        except Exception:  # noqa: BLE001
            out.append({"name": p.stem, "error": "unreadable"})
    return out


@app.post("/specs", status_code=201)
def create_spec(spec: CriticSpec) -> dict[str, Any]:
    path = SPECS_DIR / f"{spec.name}.yaml"
    path.write_text(spec.to_yaml())
    return {"name": spec.name, "path": str(path)}


@app.post("/specs/auto")
def make_auto_spec(req: AutoSpecRequest) -> dict[str, Any]:
    p = Path(req.dataset)
    if not p.is_absolute():
        p = DATA_DIR / p
    if not p.is_dir():
        raise HTTPException(404, f"dataset dir not found: {p}")
    return json.loads(auto_spec(p, req.active_arms).model_dump_json())


@app.get("/specs/{name}")
def get_spec(name: str) -> dict[str, Any]:
    path = SPECS_DIR / f"{name}.yaml"
    if not path.is_file():
        raise HTTPException(404, "spec not found")
    return yaml.safe_load(path.read_text())


@app.put("/specs/{name}")
def put_spec(name: str, spec: CriticSpec) -> dict[str, Any]:
    spec.name = name
    (SPECS_DIR / f"{name}.yaml").write_text(spec.to_yaml())
    return {"name": name}


@app.delete("/specs/{name}", status_code=204)
def delete_spec(name: str) -> None:
    path = SPECS_DIR / f"{name}.yaml"
    if not path.is_file():
        raise HTTPException(404, "spec not found")
    path.unlink()


# ---------------------------------------------------------------- jobs
@app.post("/jobs", status_code=202)
def create_job(req: JobRequest) -> dict[str, Any]:
    jobs = []
    if req.spec_overrides:
        # refused here, not as a failed job: the generated spec of `spec: null` only exists in
        # the job, so the override is tried on a bare spec first
        try:
            apply_overrides(CriticSpec(task=TaskSpec(instruction="override check")), req.spec_overrides)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
    for ds in req.all_datasets():
        try:
            spec = _resolve_spec(req.spec, ds, req.purpose, req.spec_overrides)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        job_id = store.submit(
            ds,
            spec,
            req.options,
            auto_spec_name=_auto_spec_name(ds),
            purpose=req.purpose,
            store_auto_spec=req.store_auto_spec,
            overrides=req.spec_overrides,
        )
        # the parts of a dataset are links with a token each: the answer names them instead
        jobs.append(
            {"job_id": job_id, "dataset": ds if isinstance(ds, str) else source_label(ds), "status": "queued"}
        )
    if len(jobs) == 1:
        return jobs[0]
    return {"jobs": jobs}


@app.get("/jobs")
def list_jobs(limit: int = 50) -> list[dict[str, Any]]:
    return store.list(limit)


@app.get("/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    st = store.read(job_id)
    if st is None:
        raise HTTPException(404, "job not found")
    return st


@app.get("/jobs/{job_id}/spec", response_class=PlainTextResponse)
def job_spec(job_id: str) -> str:
    """The spec this job ran with, as YAML (also for 'auto' runs)."""
    p = store.root / job_id / "spec.yaml"
    if not p.is_file():
        raise HTTPException(404, "job or spec not found")
    return p.read_text()


@app.delete("/jobs/{job_id}", status_code=204)
def delete_job(job_id: str) -> None:
    if not store.delete(job_id):
        raise HTTPException(404, "job not found")


def _report_path(job_id: str, name: str) -> Path:
    st = store.read(job_id)
    if st is None:
        raise HTTPException(404, "job not found")
    if st.get("status") != "done":
        raise HTTPException(409, f"job status is {st.get('status')}")
    p = store.out_dir(job_id) / name
    if not p.is_file():
        raise HTTPException(404, f"{name} not found")
    return p


@app.get("/jobs/{job_id}/report")
def job_report(job_id: str) -> Any:
    return json.loads(_report_path(job_id, "report.json").read_text())


@app.get("/jobs/{job_id}/report.md", response_class=PlainTextResponse)
def job_report_md(job_id: str) -> str:
    return _report_path(job_id, "report.md").read_text()


@app.get("/jobs/{job_id}/report.html", response_class=HTMLResponse, include_in_schema=True)
def job_report_html(job_id: str, top: int = 5) -> str:
    """Visual report: overview with charts plus a detail analysis of the ``top`` worst episodes.

    A single self-contained HTML page (inline SVG charts, contact sheets embedded) with a print
    stylesheet - "Print -> Save as PDF" in the browser gives a handful of A4 pages.
    """
    from ..visual_report import render_html_report

    return render_html_report(
        _load_report(job_id),
        out_dir=store.out_dir(job_id),
        top_n=top,
        asset_base=f"/jobs/{job_id}/files/",
    )


def _markdown_response(text: str) -> Response:
    return Response(text, media_type="text/markdown; charset=utf-8")


def _load_report(job_id: str) -> DatasetReport:
    return DatasetReport.model_validate(json.loads(_report_path(job_id, "report.json").read_text()))


@app.get(
    "/jobs/{job_id}/markdown", response_class=Response, responses={200: {"content": {"text/markdown": {}}}}
)
def job_markdown(
    job_id: str,
    detail: Literal["summary", "flagged", "full"] = "full",
    episodes: str | None = None,
) -> Response:
    """The run as self-contained, AI-readable Markdown ("copy as Markdown").

    Explains the scoring, states the task and the checks that ran, adds a glossary of the
    flags and lists per-episode scores, flags, metrics, evidence and the VLM verdict as
    Markdown tables. ``detail``: summary | flagged (details for review/reject only) | full.
    ``episodes`` (e.g. ``0,3,7-9``) restricts the score table and the details to a subset.
    """
    try:
        subset = parse_episodes(episodes)
    except ValueError as e:
        raise HTTPException(422, f"bad episodes list {episodes!r}: {e}") from e
    return _markdown_response(render_ai_markdown(_load_report(job_id), detail=detail, episodes=subset))


# ---------------------------------------------------------------- render
# The report of a run, drawn from a report.json the caller holds. An app that
# mirrors report.json keeps its reports readable after the job directory is
# gone (a redeploy without the jobs volume, a deleted job): nothing is read
# from or written to disc, so the contact sheets of the run are left out.
@app.post("/render/report.html", response_class=HTMLResponse)
def render_report_html(report: dict[str, Any], top: int = 5) -> str:
    from ..visual_report import render_html_report

    return render_html_report(_report_of(report), out_dir=None, top_n=top, asset_base="")


@app.post("/render/markdown", response_class=Response, responses={200: {"content": {"text/markdown": {}}}})
def render_markdown(
    report: dict[str, Any],
    detail: Literal["summary", "flagged", "full"] = "full",
    episodes: str | None = None,
) -> Response:
    try:
        subset = parse_episodes(episodes)
    except ValueError as e:
        raise HTTPException(422, f"bad episodes list {episodes!r}: {e}") from e
    return _markdown_response(render_ai_markdown(_report_of(report), detail=detail, episodes=subset))


def _report_of(body: dict[str, Any]) -> DatasetReport:
    try:
        return DatasetReport.model_validate(body)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, f"not a report.json: {e}") from e


class OverridesRequest(BaseModel):
    ignore_flags: list[str] = Field(
        default_factory=list, description="Findings to mute for this run: informational, as if never raised"
    )
    review_flags: list[str] = Field(
        default_factory=list,
        description="Findings that only cap an episode at review instead of rejecting it (a warning)",
    )
    disabled_critics: list[str] = Field(
        default_factory=list,
        description="Critics that do not apply to this dataset (ids such as tracking_error, or vlm for the "
        "whole model): no weight, no gate, no flags when the verdicts are replayed",
    )


@app.put("/jobs/{job_id}/overrides")
def put_job_overrides(job_id: str, req: OverridesRequest) -> dict[str, Any]:
    """Downgrade findings of a finished run and replay its verdicts.

    The critic results are what the run found and stay untouched; only the verdicts, the
    episode lists and selection.json are recomputed, so the overrides can be changed or taken
    back (two empty lists restore the run as scored). The report carries them in ``overrides``.
    """
    from ..report import write_reports
    from ..selection import apply_overrides

    report = apply_overrides(_load_report(job_id), req.ignore_flags, req.review_flags, req.disabled_critics)
    write_reports(report, store.out_dir(job_id))
    store.update_counts(job_id, report)
    return {
        "job_id": job_id,
        "overrides": report.overrides,
        "counts": report.counts,
        "include": report.include,
        "review": report.review,
        "exclude": report.exclude,
    }


@app.get("/jobs/{job_id}/selection")
def job_selection(job_id: str) -> Any:
    return json.loads(_report_path(job_id, "selection.json").read_text())


@app.get("/jobs/{job_id}/episodes/{episode}")
def job_episode(job_id: str, episode: int) -> Any:
    rep = json.loads(_report_path(job_id, "report.json").read_text())
    for e in rep.get("episodes", []):
        if e["episode"] == episode:
            return e
    raise HTTPException(404, "episode not in report")


@app.get(
    "/jobs/{job_id}/episodes/{episode}/markdown",
    response_class=Response,
    responses={200: {"content": {"text/markdown": {}}}},
)
def job_episode_markdown(job_id: str, episode: int) -> Response:
    """One episode (scores, flags with meaning, metrics, evidence, VLM verdict) as AI-readable Markdown."""
    try:
        return _markdown_response(render_episode_markdown(_load_report(job_id), episode))
    except KeyError as e:
        raise HTTPException(404, "episode not in report") from e


def _job_dataset(job_id: str) -> Any:
    """The working copy of a job's dataset, while the job holds it (it goes with the job)."""
    from ..dataset.loader import open_dataset

    st = store.read(job_id)
    if st is None:
        raise HTTPException(404, "job not found")
    path = st.get("dataset_path")
    if not path or not Path(path).is_dir():
        raise HTTPException(409, "the job holds no dataset (not prepared yet, or already removed)")
    return open_dataset(path)


@app.get("/jobs/{job_id}/episodes/{episode}/videos")
def job_episode_videos(job_id: str, episode: int) -> list[dict[str, Any]]:
    """
    The camera videos of one episode of a job's dataset: one entry per camera with the
    window of the episode inside the file (`from_s`, `to_s`; null when the file holds the
    episode alone, the v2 layout). Play them with GET .../video?camera=.
    """
    ds = _job_dataset(job_id)
    if episode not in ds.episodes:
        raise HTTPException(404, "episode not in dataset")
    out = []
    for cam in ds.camera_keys:
        window = ds.video_window(episode, cam)
        out.append(
            {
                "camera": cam,
                "available": ds.video_path(episode, cam).is_file(),
                "from_s": window[0] if window else None,
                "to_s": window[1] if window else None,
            }
        )
    return out


@app.get("/jobs/{job_id}/episodes/{episode}/video")
def job_episode_video(job_id: str, episode: int, camera: str) -> FileResponse:
    """One camera video of an episode, streamed with range requests so a player can seek."""
    ds = _job_dataset(job_id)
    if episode not in ds.episodes or camera not in ds.camera_keys:
        raise HTTPException(404, "episode or camera not in dataset")
    path = ds.video_path(episode, camera)
    if not path.is_file():
        raise HTTPException(404, "video file missing")
    return FileResponse(path, media_type="video/mp4")


def _rows(arr: Any) -> list[list[float | None]]:
    """A (N, D) array as rows of JSON numbers: six decimals, a missing value (NaN, inf) as null."""
    import numpy as np

    finite = np.isfinite(arr)
    rounded = np.round(np.where(finite, arr, 0.0), 6).tolist()
    if finite.all():
        return rounded
    return [
        [v if ok else None for v, ok in zip(row, oks, strict=True)]
        for row, oks in zip(rounded, finite, strict=True)
    ]


@app.get("/jobs/{job_id}/episodes/{episode}/frames")
def job_episode_frames(job_id: str, episode: int) -> dict[str, Any]:
    """
    The recorded numbers of one episode of a job's dataset, frame by frame, to look at
    beside its videos. Nothing is judged here: these are the values as stored.

    `features` holds every numeric feature with its names and one row per frame.
    `pairs` says which state feature a commanded action feature belongs to, with the
    kind and arm the critics read from it, in the job's spec (`robot.action_state_pairs`,
    `robot.active_arms`) or auto-detected as in a run. A feature in no pair is shown alone.
    """
    from ..dataset.features import detect_features

    ds = _job_dataset(job_id)
    if episode not in ds.episodes:
        raise HTTPException(404, "episode not in dataset")
    ep = ds.episode(episode)
    spec_path = store.root / job_id / "spec.yaml"
    spec = load_spec(spec_path) if spec_path.is_file() else CriticSpec(task=TaskSpec(instruction=""))
    rf = detect_features(ds, spec, ep)

    features = []
    for key in ds.numeric_keys:
        if not ep.has(key):  # bookkeeping columns (timestamp, index, ...) are not numeric_keys
            continue
        features.append({"key": key, "names": ep.names(key), "values": _rows(ep.array(key))})
    shown = {f["key"] for f in features}
    ts = ep.timestamps()
    return {
        "episode": episode,
        "fps": ds.fps,
        "frames": ep.length,
        "timestamp": [round(float(t), 6) for t in ts] if ts is not None else None,
        "pairs": [
            {"state": p.state, "action": p.action, "kind": p.kind, "arm": p.arm, "active": p.active}
            for p in rf.pairs
            if p.state in shown and p.action in shown
        ],
        "features": features,
    }


@app.get("/jobs/{job_id}/files/{path:path}")
def job_file(job_id: str, path: str) -> FileResponse:
    base = store.out_dir(job_id).resolve()
    p = (base / path).resolve()
    if not str(p).startswith(str(base)) or not p.is_file():
        raise HTTPException(404, "file not found")
    return FileResponse(p)


@app.post("/evaluate")
def evaluate(req: JobRequest, format: Literal["json", "markdown"] = "json") -> Any:
    """Blocking evaluation for small subsets (use /jobs for whole datasets). ``?format=markdown`` returns
    the AI-readable Markdown instead of report.json."""
    import shutil
    import tempfile

    from ..runner import run as _run

    dataset = req.all_datasets()[0]
    spec = _resolve_spec(req.spec, dataset, req.purpose)
    if req.options.episodes is None or len(req.options.episodes) > 10:
        raise HTTPException(400, "synchronous /evaluate is limited to <= 10 explicit episodes; use /jobs")
    # a working copy of this one request: a source that is a temporary URL is
    # fetched here and goes with the answer
    tmp = Path(tempfile.mkdtemp(prefix="critics-evaluate-", dir=JOBS_DIR))
    try:
        ds_path = resolve_source(dataset, tmp, DATA_DIR)
        if spec is None:
            spec = auto_spec(ds_path, purpose=req.purpose or "recording")
            spec.name = _auto_spec_name(dataset)
            (SPECS_DIR / f"{spec.name}.yaml").write_text(spec.to_yaml())
        opts = req.options.model_copy(update={"out_dir": str(tmp / "out"), "contact_sheets": False})
        report = _run(ds_path, spec, opts)
        if format == "markdown":
            return _markdown_response(render_ai_markdown(report, detail="full"))
        return json.loads(report.model_dump_json())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
