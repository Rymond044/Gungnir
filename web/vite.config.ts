/// <reference types="vitest/config" />
import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

// In development the server runs on :8080 (docker compose); in production
// nginx serves the build and proxies /api the same way (deploy/web).
export default defineConfig(({ mode }) => ({
  plugins: [react()],
  server: {
    proxy: { '/api': loadEnv(mode, '.', 'GUNGNIR_').GUNGNIR_API_TARGET ?? 'http://127.0.0.1:8080' },
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test-setup.ts'],
    css: { modules: { classNameStrategy: 'non-scoped' } },
  },
}))
