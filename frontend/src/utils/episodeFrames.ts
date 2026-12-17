import type { EpisodeFrames } from '@/types/gym'

/**
 * The recorded numbers of one episode, arranged to be looked at beside its
 * videos (`EpisodeDataViewer`). Nothing here judges a value: the groups are the
 * critics' state/action pairs as they read the robot, everything else is
 * shown on its own, and every number is the one stored.
 */

/** One part of the robot: a state with its commanded action, or a feature that has no partner. */
export interface FrameGroup {
  /** the state feature, or the feature itself when it has no partner */
  key: string
  label: string
  arm: string | null
  /** the critics' reading of the pair (cartesian, hand, joints); null for a feature on its own */
  kind: string | null
  /** false for an arm the spec says does not work in this recording */
  active: boolean
  names: string[]
  /** index into `features` of the state (or the lone feature) and of the action */
  state: number
  action: number | null
}

/** One dimension of a group, as the trace draws it. */
export interface Signal {
  group: number
  dim: number
}

const PREFIXES = ['observation.state.', 'action.']

/**
 * A feature key without the part every key of its kind shares:
 * "observation.state.bot.left_hand" is "bot left hand". Any other key is shown as it is.
 */
export function featureLabel(key: string): string {
  const p = PREFIXES.find((x) => key.startsWith(x))
  return p ? key.slice(p.length).replace(/[._]+/g, ' ').trim() || key : key
}

/** The pairs the critics named first, then every feature in no pair on its own; working arms before idle ones. */
export function frameGroups(frames: EpisodeFrames): FrameGroup[] {
  const at = new Map(frames.features.map((f, i) => [f.key, i]))
  const used = new Set<string>()
  const groups: FrameGroup[] = []
  for (const p of frames.pairs) {
    const s = at.get(p.state)
    const a = at.get(p.action)
    if (s == null || a == null) continue
    used.add(p.state).add(p.action)
    groups.push({
      key: p.state,
      label: featureLabel(p.state),
      arm: p.arm,
      kind: p.kind,
      active: p.active,
      names: frames.features[s]!.names,
      state: s,
      action: a,
    })
  }
  frames.features.forEach((f, i) => {
    if (used.has(f.key)) return
    groups.push({
      key: f.key,
      label: featureLabel(f.key),
      arm: null,
      kind: null,
      active: true,
      names: f.names,
      state: i,
      action: null,
    })
  })
  // the arms that work in this recording first; an idle one is still there to look at
  return groups.sort((a, b) => Number(b.active) - Number(a.active))
}

/** The first signal worth a look: a dimension of the hand or gripper of a working arm, else the first of all. */
export function defaultSignal(groups: FrameGroup[]): Signal | null {
  const g = groups.findIndex((x) => x.kind === 'hand' && x.active)
  if (g >= 0) return { group: g, dim: 0 }
  return groups.length ? { group: 0, dim: 0 } : null
}

/** The values of one dimension of a feature over the episode. */
export const series = (frames: EpisodeFrames, feature: number, dim: number): (number | null)[] =>
  frames.features[feature]!.values.map((row) => row[dim] ?? null)

/** The smallest and largest value of some series, a little apart when they are one value. */
export function valueRange(...all: (number | null)[][]): [number, number] {
  let lo = Infinity
  let hi = -Infinity
  for (const s of all)
    for (const v of s) {
      if (v == null) continue
      if (v < lo) lo = v
      if (v > hi) hi = v
    }
  if (!Number.isFinite(lo)) return [0, 1]
  if (hi - lo < 1e-9) return [lo - 0.5, hi + 0.5]
  return [lo, hi]
}

/** Seconds since the start of the episode at a frame: the recorded timestamp where there is one. */
export const secondsAt = (frames: EpisodeFrames, frame: number): number => frames.timestamp?.[frame] ?? frame / frames.fps

/** The frame a player shows at a time of the episode. */
export const frameAt = (frames: EpisodeFrames, seconds: number): number =>
  Math.max(0, Math.min(frames.frames - 1, Math.floor(seconds * frames.fps + 1e-3)))

/** A value as a column of numbers reads it; a missing one as a dash. */
export const fmtValue = (v: number | null | undefined): string => (v == null ? '–' : v.toFixed(4))

/** The whole episode as CSV: frame, seconds, then every feature's dimensions as `<key>.<name>`. */
export function framesCsv(frames: EpisodeFrames): string {
  const head = ['frame', 'timestamp', ...frames.features.flatMap((f) => f.names.map((n) => `${f.key}.${n}`))]
  const lines = [head.join(',')]
  for (let i = 0; i < frames.frames; i++) {
    const cells = frames.features.flatMap((f) => (f.values[i] ?? []).map((v) => (v == null ? '' : String(v))))
    lines.push([i, secondsAt(frames, i), ...cells].join(','))
  }
  return lines.join('\n')
}
