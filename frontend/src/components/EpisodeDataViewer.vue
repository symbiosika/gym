<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { gymApi } from '@/api/gym'
import type { DatasetView, Episode, EpisodeFrames, EpisodeVerdict, SampleVideo } from '@/types/gym'
import { FetcherError } from '@/utils/fetcher'
import { niceTicks } from '@/utils/positionChart'
import {
  defaultSignal,
  fmtValue,
  frameAt,
  frameGroups,
  framesCsv,
  secondsAt,
  series,
  valueRange,
  type Signal,
} from '@/utils/episodeFrames'
import EpisodeCameras from '@/components/EpisodeCameras.vue'
import SecondaryButton from '@/volt/SecondaryButton.vue'
import IconPlay from '~icons/carbon/play-filled-alt'
import IconPause from '~icons/carbon/pause-filled'
import IconPrev from '~icons/carbon/skip-back'
import IconNext from '~icons/carbon/skip-forward'
import IconCopy from '~icons/carbon/copy'

/**
 * One dataset's episodes as they were recorded: the camera videos with the
 * stored numbers of every frame beside them, scrubbed together. A trace draws
 * one value over the episode, the measured state against the commanded
 * action; the frame's values are grouped as the critics paired them; the whole
 * episode is a table and can be copied as CSV.
 *
 * Nothing here judges: the verdict shown is the one that counts (the person's
 * word over the critics'), the numbers are the ones stored. They come from the
 * copy the critics job holds; once that job is gone (a new analysis, a
 * redeploy), the viewer says so instead.
 */
const props = defineProps<{ tenantId: string; datasetId: string }>()
const { t, te } = useI18n()

// ------------------------------------------------------------ the episodes
const dataset = ref<DatasetView | null>(null)
const listError = ref('')
const filter = ref<'' | EpisodeVerdict>('')
const effective = (e: Episode): EpisodeVerdict => e.humanVerdict ?? e.verdict
const verdictTone = (v: EpisodeVerdict) => (v === 'accept' ? 'ok' : v === 'reject' ? 'bad' : v === 'review' ? 'warn' : 'neutral')
const shown = computed(() => (dataset.value?.episodes ?? []).filter((e) => !filter.value || effective(e) === filter.value))
const filters = computed(() =>
  (['', 'accept', 'review', 'reject'] as const).map((value) => ({
    value,
    label: value ? t(`verdict.${value}`) : t('review.raw.all'),
    n: (dataset.value?.episodes ?? []).filter((e) => !value || effective(e) === value).length,
  })),
)
const episode = ref<Episode | null>(null)

onMounted(async () => {
  try {
    dataset.value = await gymApi.dataset(props.tenantId, props.datasetId)
    const first = dataset.value.episodes[0]
    if (first) open(first)
  } catch (e) {
    listError.value = e instanceof Error ? e.message : String(e)
  }
})

// ------------------------------------------------- its videos and numbers
const videos = ref<SampleVideo[]>([])
const camera = ref('')
const frames = ref<EpisodeFrames | null>(null)
/** 'gone': the critics no longer hold the dataset; anything else is the error as it came */
const loadError = ref('')
const loading = ref(false)
const frame = ref(0)
const signal = ref<Signal | null>(null)
const groups = computed(() => (frames.value ? frameGroups(frames.value) : []))

async function open(e: Episode) {
  pause()
  episode.value = e
  loading.value = true
  loadError.value = ''
  const n = e.index
  try {
    const [cams, numbers] = await Promise.all([
      gymApi.datasetEpisodeVideos(props.tenantId, props.datasetId, n),
      gymApi.datasetEpisodeFrames(props.tenantId, props.datasetId, n),
    ])
    if (episode.value?.index !== n) return // another episode was picked meanwhile
    videos.value = cams.filter((v) => v.available)
    if (!videos.value.some((v) => v.camera === camera.value)) {
      camera.value = (videos.value.find((v) => !/wrist|hand|gripper/i.test(v.camera)) ?? videos.value[0])?.camera ?? ''
    }
    frames.value = numbers
    // the same value stays on the trace from episode to episode, where the new one has it
    const kept = signal.value && groups.value[signal.value.group]?.names[signal.value.dim] != null
    if (!kept) signal.value = defaultSignal(groups.value)
    seek(0)
  } catch (err) {
    if (episode.value?.index !== n) return
    frames.value = null
    videos.value = []
    loadError.value =
      err instanceof FetcherError && (err.status === 404 || err.status === 409)
        ? 'gone'
        : err instanceof Error
          ? err.message
          : String(err)
  } finally {
    if (episode.value?.index === n) loading.value = false
  }
}

// -------------------------------------------------------------- the player
const cams = ref<InstanceType<typeof EpisodeCameras> | null>(null)
const player = computed(() => cams.value?.player ?? null)
const playing = ref(false)
/** where the episode starts in its file: packed files hold several episodes */
const offset = computed(() => videos.value.find((v) => v.camera === camera.value)?.from_s ?? 0)
const last = computed(() => (frames.value ? frames.value.frames - 1 : 0))
const videoUrl = (v: SampleVideo) =>
  episode.value ? gymApi.datasetEpisodeVideoUrl(props.tenantId, props.datasetId, episode.value.index, v) : ''

function seek(f: number) {
  if (!frames.value) return
  frame.value = Math.max(0, Math.min(last.value, f))
  // half a millisecond in, so the player shows this frame and not the end of the one before
  if (player.value) player.value.currentTime = offset.value + frame.value / frames.value.fps + 0.0005
}
function step(by: number) {
  pause()
  seek(frame.value + by)
}
function pause() {
  player.value?.pause()
}
function toggle() {
  const p = player.value
  if (!p) return
  if (!p.paused) return p.pause()
  if (frame.value >= last.value) seek(0)
  p.play().catch(() => undefined)
}
/** while it plays, the frame follows the picture */
function follow() {
  const p = player.value
  if (!p || p.paused || !frames.value) return
  frame.value = frameAt(frames.value, p.currentTime - offset.value)
  if ('requestVideoFrameCallback' in p) p.requestVideoFrameCallback(follow)
  else requestAnimationFrame(follow)
}
// a new player (another camera or episode) starts where the reader is
watch(player, (p, before) => {
  before?.pause()
  if (!p) return (playing.value = false)
  p.addEventListener('loadedmetadata', () => seek(frame.value))
  p.addEventListener('play', () => {
    playing.value = true
    follow()
  })
  p.addEventListener('pause', () => (playing.value = false))
  p.addEventListener('ended', () => (playing.value = false))
})
onBeforeUnmount(pause)

function onKey(e: KeyboardEvent) {
  const el = e.target as HTMLElement
  if (/INPUT|SELECT|TEXTAREA/.test(el.tagName) && (el as HTMLInputElement).type !== 'range') return
  if (e.key === ' ' && el.tagName !== 'BUTTON') {
    e.preventDefault()
    toggle()
  } else if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
    e.preventDefault()
    step((e.key === 'ArrowRight' ? 1 : -1) * (e.shiftKey ? 10 : 1))
  }
}

// ---------------------------------------------------------------- the trace
const COLOURS: Record<string, string> = { left: 'var(--gym-series-1)', right: 'var(--gym-series-2)' }
const armName = (arm: string | null) => (arm ? (te(`upload.arm.${arm}`) ? t(`upload.arm.${arm}`) : arm) : '')
const traced = computed(() => {
  const s = signal.value
  const g = s ? groups.value[s.group] : undefined
  if (!frames.value || !s || !g) return null
  const state = series(frames.value, g.state, s.dim)
  const action = g.action != null ? series(frames.value, g.action, s.dim) : null
  return { g, name: g.names[s.dim] ?? String(s.dim), state, action, colour: COLOURS[g.arm ?? ''] ?? 'var(--p-surface-500)' }
})

const box = ref<HTMLElement | null>(null)
const width = ref(640)
const H = 200
const M = { l: 56, r: 12, t: 12, b: 24 }
let observer: ResizeObserver | undefined
watch(box, (el) => {
  observer?.disconnect()
  if (!el) return
  observer = new ResizeObserver(([entry]) => (width.value = Math.max(240, entry!.contentRect.width)))
  observer.observe(el)
})
onBeforeUnmount(() => observer?.disconnect())

const chart = computed(() => {
  const tr = traced.value
  const f = frames.value
  if (!tr || !f) return null
  const [lo0, hi0] = valueRange(tr.state, tr.action ?? [])
  const pad = (hi0 - lo0) * 0.08
  const [lo, hi] = [lo0 - pad, hi0 + pad]
  const n = Math.max(1, f.frames - 1)
  const x = (i: number) => M.l + ((width.value - M.l - M.r) * i) / n
  const y = (v: number) => M.t + (H - M.t - M.b) * (1 - (v - lo) / (hi - lo))
  // a missing value breaks the line instead of drawing it to zero
  const path = (vals: (number | null)[]) => {
    let d = ''
    let pen = false
    vals.forEach((v, i) => {
      if (v == null) return (pen = false)
      d += `${pen ? 'L' : 'M'}${x(i).toFixed(1)} ${y(v).toFixed(1)}`
      pen = true
    })
    return d
  }
  const seconds = n / f.fps
  return {
    x,
    state: path(tr.state),
    action: tr.action ? path(tr.action) : '',
    yTicks: niceTicks(lo, hi, 4).map((v) => ({ v, y: y(v) })),
    xTicks: niceTicks(0, seconds, Math.max(2, Math.floor(width.value / 90))).map((s) => ({ s, x: x(s * f.fps) })),
  }
})
function chartClick(e: MouseEvent) {
  if (!frames.value) return
  const r = (e.currentTarget as SVGElement).getBoundingClientRect()
  pause()
  seek(Math.round(((e.clientX - r.left - M.l) / (width.value - M.l - M.r)) * (frames.value.frames - 1)))
}

// ------------------------------------------------------ the frame's values
const valueOf = (feature: number | null, dim: number) =>
  feature == null ? null : (frames.value?.features[feature]?.values[frame.value]?.[dim] ?? null)
const delta = (g: { state: number; action: number | null }, dim: number) => {
  const s = valueOf(g.state, dim)
  const a = valueOf(g.action, dim)
  return s == null || a == null ? null : a - s
}
const isTraced = (group: number, dim: number) => signal.value?.group === group && signal.value.dim === dim

// ---------------------------------------------------------- the full table
const tableOpen = ref(false)
const tableGroup = ref(0)
// the table opens on the part whose value is on the trace
watch(tableOpen, (open) => {
  if (open && signal.value) tableGroup.value = signal.value.group
})
const tableAction = computed(() => groups.value[tableGroup.value]?.action != null)
/** the line between the state's columns and the action's */
const SPLIT = 'border-s border-surface-200 dark:border-surface-800'
const tableGroups = computed(() => groups.value.map((g, i) => ({ value: i, label: g.label })))
const tableCols = computed(() => {
  const g = groups.value[tableGroup.value]
  if (!g) return []
  return [
    ...g.names.map((name, dim) => ({ key: `s${dim}`, kind: 'state' as const, name, feature: g.state, dim })),
    ...(g.action != null
      ? g.names.map((name, dim) => ({ key: `a${dim}`, kind: 'action' as const, name, feature: g.action!, dim }))
      : []),
  ]
})
const tableWrap = ref<HTMLElement | null>(null)
/**
 * The table holds every frame, so it is not drawn again as the frame moves
 * (`v-memo`): the current row is marked here, and kept in view (while it
 * plays, every tenth frame).
 */
async function markRow() {
  await nextTick()
  const wrap = tableWrap.value
  if (!wrap) return
  wrap.querySelector('tr[data-current]')?.removeAttribute('data-current')
  const row = wrap.querySelector<HTMLElement>(`tr[data-f="${frame.value}"]`)
  if (!row) return
  row.setAttribute('data-current', '')
  if (playing.value && frame.value % 10) return
  const top = row.offsetTop - wrap.clientHeight / 2
  if (Math.abs(wrap.scrollTop - top) > wrap.clientHeight / 3) wrap.scrollTop = top
}
watch([frame, tableOpen, tableGroup, frames], markRow)

const copied = ref('')
async function copyCsv() {
  if (!frames.value) return
  try {
    await navigator.clipboard.writeText(framesCsv(frames.value))
    copied.value = t('review.raw.copied', { n: frames.value.frames })
  } catch {
    copied.value = t('review.raw.copyBlocked')
  }
}
</script>

<template>
  <div class="gym-panel mt-3 p-4" @keydown="onKey">
    <p v-if="listError" class="text-bad text-sm">{{ listError }}</p>
    <p v-else-if="!dataset" class="text-sm text-surface-500">{{ t('app.loading') }}</p>
    <div v-else class="grid gap-4 lg:grid-cols-[13rem_minmax(0,1fr)]">
      <!-- the episodes, by the verdict that counts -->
      <aside class="flex min-w-0 flex-col gap-2">
        <div class="flex flex-wrap gap-1" role="group" :aria-label="t('review.raw.filter')">
          <button
            v-for="f in filters"
            :key="f.value"
            type="button"
            class="cursor-pointer rounded-md border px-2 py-0.5 text-xs"
            :class="
              filter === f.value ? 'border-primary bg-primary/10 text-primary' : 'border-surface-300 dark:border-surface-700'
            "
            :aria-pressed="filter === f.value"
            @click="filter = f.value"
          >
            {{ f.label }} <span class="tabular-nums opacity-70">{{ f.n }}</span>
          </button>
        </div>
        <ul class="m-0 max-h-[26rem] list-none overflow-y-auto rounded-lg border border-surface-200 p-0 dark:border-surface-800">
          <li v-for="e in shown" :key="e.id">
            <button
              type="button"
              class="flex w-full cursor-pointer items-center gap-2 border-b border-surface-200 px-2.5 py-1.5 text-left text-sm last:border-b-0 hover:bg-surface-50 dark:border-surface-800 dark:hover:bg-surface-800/40"
              :class="{ 'bg-primary/10 shadow-[inset_3px_0_var(--p-primary-500)]': episode?.id === e.id }"
              :aria-current="episode?.id === e.id"
              @click="open(e)"
            >
              <b class="font-display w-9 tabular-nums">E{{ e.index }}</b>
              <span class="grow text-xs text-surface-500 tabular-nums dark:text-surface-400">{{
                e.durationSeconds != null ? `${e.durationSeconds.toFixed(1)} s` : ''
              }}</span>
              <Pill :tone="verdictTone(effective(e))">{{ t(`verdict.${effective(e)}`) }}</Pill>
            </button>
          </li>
          <li v-if="!shown.length" class="p-3 text-sm text-surface-500">{{ t('review.raw.noEpisodes') }}</li>
        </ul>
      </aside>

      <!-- the open episode -->
      <div v-if="episode" class="flex min-w-0 flex-col gap-4">
        <div>
          <div class="flex flex-wrap items-center gap-2">
            <span class="font-display text-lg font-semibold">E{{ episode.index }}</span>
            <Pill :tone="verdictTone(effective(episode))">{{ t(`verdict.${effective(episode)}`) }}</Pill>
            <span class="min-w-0 truncate text-sm text-surface-600 dark:text-surface-300" :title="episode.task">{{
              episode.task
            }}</span>
          </div>
          <p v-if="episode.reason?.why" class="mt-0.5 text-sm text-surface-600 dark:text-surface-300">{{ episode.reason.why }}</p>
        </div>

        <div v-if="loadError === 'gone'" class="gym-note">{{ t('review.raw.gone') }}</div>
        <div v-else-if="loadError" class="gym-note border-s-bad font-mono text-xs">{{ loadError }}</div>
        <p v-else-if="loading && !frames" class="text-sm text-surface-500">{{ t('app.loading') }}</p>

        <template v-if="frames && !loadError">
          <!-- picture and frame, scrubbed together -->
          <div>
            <EpisodeCameras ref="cams" v-model:camera="camera" :videos="videos" :src="videoUrl">
              <template #fallback>
                <div class="gym-empty">{{ t('review.raw.noVideo') }}</div>
              </template>
            </EpisodeCameras>
            <div class="mt-2 flex flex-wrap items-center gap-2">
              <SecondaryButton size="small" :aria-label="playing ? t('review.raw.pause') : t('review.raw.play')" @click="toggle">
                <template #icon><component :is="playing ? IconPause : IconPlay" class="size-4" /></template>
              </SecondaryButton>
              <SecondaryButton size="small" :aria-label="t('review.raw.prev')" @click="step(-1)">
                <template #icon><IconPrev class="size-4" /></template>
              </SecondaryButton>
              <SecondaryButton size="small" :aria-label="t('review.raw.next')" @click="step(1)">
                <template #icon><IconNext class="size-4" /></template>
              </SecondaryButton>
              <input
                type="range"
                class="accent-primary h-8 min-w-40 flex-1"
                min="0"
                :max="last"
                :value="frame"
                :aria-label="t('review.raw.frame')"
                @input="
                  (e) => {
                    pause()
                    seek(Number((e.target as HTMLInputElement).value))
                  }
                "
              />
              <span class="text-sm whitespace-nowrap tabular-nums">
                {{ t('review.raw.frame') }} <b class="font-display">{{ frame }}</b> / {{ last }} ·
                {{ secondsAt(frames, frame).toFixed(3) }} s
              </span>
            </div>
            <p class="mt-1 text-xs text-surface-500 dark:text-surface-400">{{ t('review.raw.keys') }}</p>
          </div>

          <!-- one value over the episode -->
          <section v-if="chart && traced">
            <h4 class="font-display text-base font-semibold">
              {{ traced.g.label }} · {{ traced.name }}
              <span v-if="traced.g.arm" class="text-sm font-normal text-surface-500">({{ armName(traced.g.arm) }})</span>
            </h4>
            <p class="mb-2 text-xs text-surface-500 dark:text-surface-400">{{ t('review.raw.traceHint') }}</p>
            <div
              ref="box"
              class="relative rounded-lg border border-surface-200 dark:border-surface-800"
              :style="{ height: `${H}px` }"
            >
              <svg
                class="absolute inset-0 size-full cursor-crosshair"
                :viewBox="`0 0 ${width} ${H}`"
                role="img"
                :aria-label="`${traced.g.label} ${traced.name}`"
                @click="chartClick"
              >
                <g class="text-[11px]" fill="var(--p-surface-500)">
                  <template v-for="tk in chart.yTicks" :key="`y${tk.v}`">
                    <line :x1="M.l" :x2="width - M.r" :y1="tk.y" :y2="tk.y" class="stroke-surface-200 dark:stroke-surface-800" />
                    <text :x="M.l - 6" :y="tk.y + 4" text-anchor="end">{{ tk.v }}</text>
                  </template>
                  <text v-for="tk in chart.xTicks" :key="`x${tk.s}`" :x="tk.x" :y="H - 6" text-anchor="middle">{{ tk.s }} s</text>
                </g>
                <path
                  v-if="chart.action"
                  :d="chart.action"
                  fill="none"
                  :stroke="traced.colour"
                  stroke-width="1.5"
                  stroke-dasharray="5 3"
                  opacity="0.8"
                />
                <path :d="chart.state" fill="none" :stroke="traced.colour" stroke-width="2" />
                <line :x1="chart.x(frame)" :x2="chart.x(frame)" :y1="M.t" :y2="H - M.b" stroke="var(--p-text-color)" />
              </svg>
            </div>
            <div class="mt-1 flex gap-4 text-xs text-surface-600 dark:text-surface-300">
              <span class="flex items-center gap-1.5"
                ><i class="inline-block w-5 border-t-2" :style="{ borderColor: traced.colour }"></i
                >{{ t('review.raw.state') }}</span
              >
              <span v-if="traced.action" class="flex items-center gap-1.5"
                ><i class="inline-block w-5 border-t-2 border-dashed" :style="{ borderColor: traced.colour }"></i
                >{{ t('review.raw.action') }}</span
              >
            </div>
          </section>

          <!-- the numbers of this frame, by part of the robot -->
          <section>
            <h4 class="font-display text-base font-semibold">{{ t('review.raw.valuesTitle') }}</h4>
            <p class="mb-2 text-xs text-surface-500 dark:text-surface-400">{{ t('review.raw.valuesHint') }}</p>
            <div class="grid gap-3 sm:grid-cols-[repeat(auto-fill,minmax(16rem,1fr))]">
              <div
                v-for="(g, gi) in groups"
                :key="g.key"
                class="overflow-hidden rounded-lg border border-surface-200 dark:border-surface-800"
              >
                <div class="flex items-center gap-2 bg-surface-50 px-2.5 py-1.5 dark:bg-surface-800/40">
                  <b class="font-display min-w-0 truncate text-sm" :title="g.key">{{ g.label }}</b>
                  <span class="grow"></span>
                  <Pill v-if="g.arm" tone="neutral">{{ armName(g.arm) }}</Pill>
                  <Pill v-if="!g.active" tone="neutral">{{ t('review.raw.notWorking') }}</Pill>
                </div>
                <table class="w-full text-xs tabular-nums">
                  <thead>
                    <tr class="text-surface-500">
                      <th class="px-2 py-1 text-left font-medium">{{ t('review.raw.name') }}</th>
                      <th class="px-2 py-1 text-right font-medium">
                        {{ g.action != null ? t('review.raw.state') : t('review.raw.value') }}
                      </th>
                      <template v-if="g.action != null">
                        <th class="px-2 py-1 text-right font-medium">{{ t('review.raw.action') }}</th>
                        <th class="px-2 py-1 text-right font-medium">Δ</th>
                      </template>
                    </tr>
                  </thead>
                  <tbody>
                    <tr
                      v-for="(name, dim) in g.names"
                      :key="name"
                      class="cursor-pointer hover:bg-surface-50 dark:hover:bg-surface-800/40"
                      :class="{ 'bg-primary/10': isTraced(gi, dim) }"
                      :aria-selected="isTraced(gi, dim)"
                      @click="signal = { group: gi, dim }"
                    >
                      <td class="max-w-32 truncate px-2 py-0.5" :title="name">{{ name }}</td>
                      <td class="px-2 py-0.5 text-right">{{ fmtValue(valueOf(g.state, dim)) }}</td>
                      <template v-if="g.action != null">
                        <td class="px-2 py-0.5 text-right">{{ fmtValue(valueOf(g.action, dim)) }}</td>
                        <td class="px-2 py-0.5 text-right text-surface-500">{{ fmtValue(delta(g, dim)) }}</td>
                      </template>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>
          </section>

          <!-- every frame, as numbers -->
          <section>
            <div class="flex flex-wrap items-center gap-2">
              <button
                type="button"
                class="text-primary cursor-pointer text-sm hover:underline"
                :aria-expanded="tableOpen"
                @click="tableOpen = !tableOpen"
              >
                {{ tableOpen ? t('review.raw.hideTable') : t('review.raw.showTable', { n: frames.frames }) }}
              </button>
              <span class="grow"></span>
              <SecondaryButton size="small" :label="t('review.raw.copy')" @click="copyCsv">
                <template #icon><IconCopy class="size-4" /></template>
              </SecondaryButton>
              <span class="text-xs text-surface-500" role="status">{{ copied }}</span>
            </div>
            <template v-if="tableOpen">
              <div class="my-2 flex flex-wrap gap-1" role="group">
                <button
                  v-for="g in tableGroups"
                  :key="g.value"
                  type="button"
                  class="cursor-pointer rounded-md border px-2 py-0.5 text-xs"
                  :class="
                    tableGroup === g.value
                      ? 'border-primary bg-primary/10 text-primary'
                      : 'border-surface-300 dark:border-surface-700'
                  "
                  :aria-pressed="tableGroup === g.value"
                  @click="tableGroup = g.value"
                >
                  {{ g.label }}
                </button>
              </div>
              <div
                ref="tableWrap"
                class="relative max-h-[28rem] overflow-auto rounded-lg border border-surface-200 dark:border-surface-800"
              >
                <table v-memo="[frames, tableCols]" class="w-full text-xs whitespace-nowrap tabular-nums">
                  <thead class="sticky top-0 z-10 bg-surface-0 dark:bg-surface-900">
                    <tr v-if="tableAction" class="text-surface-500">
                      <th class="sticky left-0 bg-surface-0 dark:bg-surface-900" colspan="2"></th>
                      <th :colspan="tableCols.length / 2" class="px-2 pt-1 text-left font-medium" :class="SPLIT">
                        {{ t('review.raw.state') }}
                      </th>
                      <th :colspan="tableCols.length / 2" class="px-2 pt-1 text-left font-medium" :class="SPLIT">
                        {{ t('review.raw.action') }}
                      </th>
                    </tr>
                    <tr class="text-surface-500">
                      <th class="sticky left-0 bg-surface-0 px-2 py-1 text-left font-medium dark:bg-surface-900">
                        {{ t('review.raw.frame') }}
                      </th>
                      <th class="px-2 py-1 text-right font-medium">s</th>
                      <th
                        v-for="c in tableCols"
                        :key="c.key"
                        class="px-2 py-1 text-right font-medium"
                        :class="{ [SPLIT]: c.dim === 0 }"
                      >
                        {{ c.name }}
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr
                      v-for="(_, f) in frames.frames"
                      :key="f"
                      :data-f="f"
                      class="cursor-pointer hover:bg-surface-50 data-current:bg-warn-soft dark:hover:bg-surface-800/40"
                      @click="(pause(), seek(f))"
                    >
                      <td class="sticky left-0 bg-inherit px-2 py-0.5">{{ f }}</td>
                      <td class="px-2 py-0.5 text-right text-surface-500">{{ secondsAt(frames, f).toFixed(2) }}</td>
                      <td v-for="c in tableCols" :key="c.key" class="px-2 py-0.5 text-right" :class="{ [SPLIT]: c.dim === 0 }">
                        {{ fmtValue(frames.features[c.feature]?.values[f]?.[c.dim]) }}
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </template>
          </section>
        </template>
      </div>
    </div>
  </div>
</template>
