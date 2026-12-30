
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],

  server: {
    proxy: {
      '/api/v1': {
        target: 'https://sci3datlas.bioprozium.org',
        changeOrigin: true,
        secure: true,
      },
    },
  },
})
