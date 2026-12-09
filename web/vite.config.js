// `npm run build` writes the page to web/dist, which `python run.py serve` serves.
// `npm run dev` gives a live-reloading copy that sends /api calls to that server.
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": "http://localhost:8000" } },
});
