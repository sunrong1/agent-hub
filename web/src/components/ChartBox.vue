<template>
  <div ref="el" :style="{ width: '100%', height: height || '260px' }"></div>
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts'

const props = defineProps<{ option: any; height?: string }>()
const el = ref<HTMLElement | null>(null)
let chart: any = null

function render() {
  if (!el.value) return
  if (!chart) chart = echarts.init(el.value, 'dark')
  chart.setOption(props.option, true)
}

onMounted(() => {
  render()
  window.addEventListener('resize', onResize)
})
function onResize() { chart && chart.resize() }
watch(() => props.option, render, { deep: true })
onBeforeUnmount(() => {
  window.removeEventListener('resize', onResize)
  chart && chart.dispose()
})
</script>
