import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 3000,
    proxy: {
      '/ws': {
        target: 'ws://localhost:8000',
        ws: true,
      },
      '/control': 'http://localhost:8000',
      '/status': 'http://localhost:8000',
      '/journal': 'http://localhost:8000',
    }
  }
})
