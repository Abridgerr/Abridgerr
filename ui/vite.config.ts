import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:5656',
      '/assets-brand': 'http://127.0.0.1:5656',
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
  },
})
