import { fileURLToPath } from 'node:url'
import { defineConfig, searchForWorkspaceRoot } from 'vite'
import react from '@vitejs/plugin-react'

const frontend = fileURLToPath(new URL('.', import.meta.url))
const lumiaq = fileURLToPath(new URL('../LuMIAQ/', import.meta.url))

export default defineConfig({
  plugins: [react()],
  resolve: { dedupe: ['react', 'react-dom', 'react-router-dom'] },
  server: {
    fs: { allow: [searchForWorkspaceRoot(frontend), lumiaq] },
    proxy: { '/api': 'http://127.0.0.1:8000' },
  },
  build: {
    outDir: '../backend/app/static',
    emptyOutDir: true,
    rollupOptions: {
      input: {
        mediconnect: fileURLToPath(new URL('index.html', import.meta.url)),
        lumiaq: fileURLToPath(new URL('lumiaq/index.html', import.meta.url)),
      },
    },
  },
})
