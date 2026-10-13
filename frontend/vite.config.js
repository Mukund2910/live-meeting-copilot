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
})
