import { resolve } from 'node:path';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// Two entry points from one code base: the web app and the embeddable widget.
export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      input: {
        app: resolve(__dirname, 'index.html'),
        widget: resolve(__dirname, 'widget.html'),
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api/v1/chat': 'http://localhost:8090',
      '/api': 'http://localhost:8080',
    },
  },
});
