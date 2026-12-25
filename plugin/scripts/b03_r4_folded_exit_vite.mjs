import {createServer} from 'file:///E:/PycharmProjects/RequirementSpace-Workbench/frontend/node_modules/vite/dist/node/index.js'
const server = await createServer({
  cacheDir: 'E:/PycharmProjects/RequirementSpace-Workbench/plugin/verification/b03_r4/folded_exit_cache',
  server: {
    host: '127.0.0.1',
    port: 13548,
    strictPort: true,
    proxy: {'/api': {target: 'http://127.0.0.1:18548', changeOrigin: true}},
  },
})
await server.listen()
