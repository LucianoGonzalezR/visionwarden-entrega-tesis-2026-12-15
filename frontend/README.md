# Frontend de VisionWarden

React + Vite. Desde esta carpeta: `npm ci`, `npm test`, `npm run build`.
No se entrega `node_modules` ni el build; se regeneran desde package-lock.json.
La interfaz compilada se usa desde el lanzador Python de la raíz con
`--frontend-dir frontend/dist`. Para desarrollar, `npm run dev` y configurar el
backend/origen según src/services/api.js y el contrato de seguridad local.
