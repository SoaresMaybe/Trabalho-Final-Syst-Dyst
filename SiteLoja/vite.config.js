import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

const pedidos = process.env.PEDIDOS_URL || 'http://127.0.0.1:8082'
const catalogo = process.env.CATALOGO_URL || 'http://127.0.0.1:8081'

export default defineConfig({
  plugins: [vue()],
  server: { proxy: {
    '/produtos': catalogo,
    '/auth': pedidos,
    '/pedidos': pedidos,
  } },
})
