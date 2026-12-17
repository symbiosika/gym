import { describe, expect, it } from 'vitest'
import type { EpisodeFrames } from '@/types/gym'
import {
  defaultSignal,
  featureLabel,
  fmtValue,
  frameAt,
  frameGroups,
  framesCsv,
  secondsAt,
  series,
  valueRange,
} from './episodeFrames'

const frames: EpisodeFrames = {
  episode: 4,
  fps: 10,
  frames: 3,
  timestamp: [0, 0.1, 0.2],
  pairs: [
    { state: 'observation.state.bot.left_wrist', action: 'action.bot.left_wrist', kind: 'cartesian', arm: 'left', active: false },
    { state: 'observation.state.bot.right_hand', action: 'action.bot.right_hand', kind: 'hand', arm: 'right', active: true },
  ],
  features: [
    { key: 'action.bot.left_wrist', names: ['x'], values: [[1], [2], [3]] },
    { key: 'observation.state.bot.left_wrist', names: ['x'], values: [[1.5], [2.5], [3.5]] },
    {
      key: 'observation.state.bot.right_hand',
      names: ['index', 'thumb'],
      values: [
        [0, 1],
        [0.5, null],
        [1, 1],
      ],
    },
    {
      key: 'action.bot.right_hand',
      names: ['index', 'thumb'],
      values: [
        [0.1, 1],
        [0.6, 1],
        [1.1, 1],
      ],
    },
    { key: 'observation.velocity', names: ['v'], values: [[7], [7], [7]] },
  ],
}

describe('the recorded numbers of an episode', () => {
  it('groups a state with its commanded action as the critics paired them, and shows the rest alone', () => {
    const g = frameGroups(frames)
    expect(g.map((x) => [x.label, x.state, x.action, x.arm, x.active])).toEqual([
      ['bot right hand', 2, 3, 'right', true],
      ['observation.velocity', 4, null, null, true],
      // the arm that does not work in this recording comes last
      ['bot left wrist', 1, 0, 'left', false],
    ])
    expect(g[0]!.names).toEqual(['index', 'thumb'])
  })

  it('starts on the hand of a working arm', () => {
    expect(defaultSignal(frameGroups(frames))).toEqual({ group: 0, dim: 0 })
    expect(defaultSignal([])).toBeNull()
  })

  it('reads a dimension over the episode, a missing value as null, and its range', () => {
    expect(series(frames, 2, 1)).toEqual([1, null, 1])
    expect(valueRange(series(frames, 2, 0), series(frames, 3, 0))).toEqual([0, 1.1])
    expect(valueRange([5, 5])).toEqual([4.5, 5.5])
    expect(valueRange([null])).toEqual([0, 1])
  })

  it('turns time into frames and back, on the recorded timestamps', () => {
    expect(secondsAt(frames, 2)).toBe(0.2)
    expect(secondsAt({ ...frames, timestamp: null }, 2)).toBe(0.2)
    expect(frameAt(frames, 0.1)).toBe(1)
    expect(frameAt(frames, 9)).toBe(2)
    expect(frameAt(frames, -1)).toBe(0)
  })

  it('names keys without their common prefix and writes numbers as stored', () => {
    expect(featureLabel('observation.state')).toBe('observation.state')
    expect(featureLabel('action.arm')).toBe('arm')
    expect(fmtValue(null)).toBe('–')
    expect(fmtValue(0.123456)).toBe('0.1235')
  })

  it('copies the episode as CSV with every dimension under its key', () => {
    const csv = framesCsv(frames).split('\n')
    expect(csv).toHaveLength(4)
    expect(csv[0]).toBe(
      'frame,timestamp,action.bot.left_wrist.x,observation.state.bot.left_wrist.x,observation.state.bot.right_hand.index,observation.state.bot.right_hand.thumb,action.bot.right_hand.index,action.bot.right_hand.thumb,observation.velocity.v',
    )
    expect(csv[2]).toBe('1,0.1,2,2.5,0.5,,0.6,1,7')
  })
})
