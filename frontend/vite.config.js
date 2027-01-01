import react from '@vitejs/plugin-react'
import { viteStaticCopy } from 'vite-plugin-static-copy'
import { defineConfig } from 'vitest/config'

// Extra files the PDF viewer needs for some fonts, languages and images.
const pdfFiles = ['cmaps', 'standard_fonts', 'wasm'].map((folder) => ({
  src: `node_modules/pdfjs-dist/${folder}/*`,
  dest: `pdfjs/${folder}`,
  rename: { stripBase: true },
}))

export default defineConfig({
  plugins: [react(), viteStaticCopy({ targets: pdfFiles })],
  server: {
    // The page calls /api on its own address, and this passes it on to Flask.
    proxy: { '/api': process.env.API_URL || 'http://127.0.0.1:5051' },
  },
  test: {
    environment: 'jsdom',
    include: ['tests/**/*.test.jsx'],
    setupFiles: 'tests/setup.js',
  },
})
