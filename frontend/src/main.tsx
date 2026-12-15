import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import './index.css'
import './motion/motion.css'   // the g-* keyframes + utility classes (spec §2), once for the whole app
import 'highlight.js/styles/github-dark.css'
import { applyTheme } from './themes'
import { cachedThemeId } from './themes/useTheme'
import { applyInitialMotion } from './motion/useMotion'

// Apply the last known theme before the tree mounts, so a reload does not flash Tokyo Night (the
// :root default) before a light theme loads back from Settings (spec §1). This is only a
// same-device guess from localStorage; `useAppliedTheme()` (mounted in App) applies the real value
// once Settings loads and keeps the cache in sync with it from then on.
applyTheme(cachedThemeId())
// The same for motion: the cached choice (else the OS's preference) is on <html data-motion> before
// the first render, so a reduced/off choice never plays the boot entrances while Settings loads.
applyInitialMotion()

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
