import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
const { default: App } = location.pathname.startsWith('/dios/access/')
  ? await import('./PlatformAccess.tsx') : await import('./App.tsx')

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
