<script setup lang="ts">
import { useData, withBase } from "vitepress";
const { page } = useData();
</script>

<template>
  <p v-if="page.relativePath !== '404.md'" class="agent-links">
    <a :href="withBase('/' + page.relativePath)">Read as Markdown</a>
    <a :href="withBase('/llms.txt')">Agent index</a>
  </p>
</template>

<style scoped>
.agent-links { display: flex; flex-wrap: wrap; gap: 0 calc(2 * var(--bl)); margin: 0 0 calc(2 * var(--bl)); font: var(--t-small); letter-spacing: -0.01em; color: var(--vp-c-text-2); }
.agent-links a { text-decoration: underline; text-underline-offset: 3px; }
</style>
