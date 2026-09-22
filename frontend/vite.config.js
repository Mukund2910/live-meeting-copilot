import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Proxy /token to FastAPI so the browser never needs CORS.
export default defineConfig({
  plugins: [react()],
  server: { proxy: { '/token': 'http://localhost:8000' } },
})
