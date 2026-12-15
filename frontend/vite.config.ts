/// <reference types="vitest/config" />
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { buildStamp } from './scripts/build-stamp.mjs'

export default defineConfig({
  // Relative asset paths so Electron can load the build over file://
  base: './',
  // buildStamp: dist/build.json names the commit this build came from — /api/version compares it
  // with the frontend on disk to tell the person the interface is older than the code.
  plugins: [react(), tailwindcss(), buildStamp()],
  // Dedicated Glyph port (NOT Vite's default 5173): Glyph is itself used to build Vite games,
  // whose dev servers grab 5173 — a shared port meant Electron's dev window loaded the game
  // instead of Glyph. strictPort makes a clash fail loudly instead of silently drifting to 5174
  // (which Electron wouldn't follow, so it'd keep loading whatever squats 5173).
  server: {
    port: 5273,
    strictPort: true,
    // Dev: the frontend is served from 5273 but the backend runs on 8765, and the app calls its
    // OWN origin (same-origin design — production serves both from 8765). Forward the app's two
    // backend prefixes to the sidecar so dev connects. GLYPH_PORT could move the backend, but the
    // Electron dev flow always uses the 8765 default.
    proxy: {
      '/api': { target: 'http://localhost:8765', changeOrigin: true },
      '/ws': { target: 'http://localhost:8765', ws: true },
    },
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: './src/test-setup.ts',
  },
})
