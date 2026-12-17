<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { SampleVideo } from '@/types/gym'

/**
 * The camera videos of one episode: a switch between the cameras and the
 * player. Used wherever an episode is looked at (the spec wizard's workbench,
 * the episode data in the analysis). The caller knows where the videos come
 * from (`src`); where they cannot be played, the `fallback` slot stands in.
 * The player is exposed, so a caller can drive it (play, seek frame by frame).
 */
const props = withDefaults(
  defineProps<{
    videos: SampleVideo[]
    src: (video: SampleVideo) => string
    /** the browser's own controls, autoplay and loop: for a quick look */
    native?: boolean
  }>(),
  { native: false },
)
const camera = defineModel<string>('camera', { required: true })
const emit = defineEmits<{ error: [] }>()

const failed = ref(false)
const current = computed(() => props.videos.find((v) => v.camera === camera.value) ?? null)
const url = computed(() => (current.value ? props.src(current.value) : ''))
const player = ref<HTMLVideoElement | null>(null)
// another episode or camera gets its own try
watch(url, () => (failed.value = false))
defineExpose({ player, current })

/** "observation.images.left_wrist" is "left wrist" */
const cameraName = (key: string) =>
  (
    key
      .split('.')
      .filter((p) => !['observation', 'images', 'video', 'color', 'addons'].includes(p))
      .pop() ?? key
  ).replace(/_/g, ' ')

const pick = (key: string) => (camera.value = key)
function onError() {
  failed.value = true
  emit('error')
}
</script>

<template>
  <div>
    <div v-if="videos.length > 1" class="mb-2 flex flex-wrap gap-1" role="group">
      <button
        v-for="v in videos"
        :key="v.camera"
        type="button"
        class="cursor-pointer rounded-md border px-2 py-0.5 text-xs capitalize"
        :class="v.camera === camera ? 'border-primary bg-primary/10 text-primary' : 'border-surface-300 dark:border-surface-700'"
        :title="v.camera"
        :aria-pressed="v.camera === camera"
        @click="pick(v.camera)"
      >
        {{ cameraName(v.camera) }}
      </button>
    </div>
    <video
      v-if="url && !failed"
      ref="player"
      :key="url"
      :src="url"
      :controls="native"
      :autoplay="native"
      :loop="native"
      muted
      playsinline
      preload="auto"
      class="max-h-[50vh] w-full rounded-lg bg-black object-contain"
      @error="onError"
    />
    <slot v-else name="fallback" />
  </div>
</template>
