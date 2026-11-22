import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Proxy /token to FastAPI so the browser never needs CORS.
export default defineConfig({
  plugins: [react()],
  server: {
    // Teammates reach the tunnel, which points at THIS server; /token is then
    // proxied in-process to FastAPI on localhost, so the token server itself
    // never needs to be exposed and the browser never needs CORS.
    proxy: { '/token': 'http://localhost:8000' },
    host: true,          // bind 0.0.0.0 so the tunnel can reach it
    allowedHosts: true,  // ponytail: accept any tunnel hostname; name the host if this is ever more than a demo
  },
  // Dev mode serves every module as its own request. That is free on localhost
  // (4ms) and ruinous through the tunnel (~640ms each), so a remote join spends
  // minutes fetching hundreds of modules. `vite build` collapses them into three
  // files; preview serves those with the same proxy and port, so the tunnel and
  // the share URL need no change. Use `npm run demo` for anything remote.
  preview: {
    proxy: { '/token': 'http://localhost:8000' },
    host: true,
    allowedHosts: true,
    port: 5173,
  },
})
