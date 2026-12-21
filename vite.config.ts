import path from "path";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const CROSS_ORIGIN_ISOLATION = {
  "Cross-Origin-Opener-Policy": "same-origin",
  "Cross-Origin-Embedder-Policy": "credentialless",
};

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      "@": path.resolve(import.meta.dirname, "./src"),
    },
  },
  // Cross-origin isolation unlocks SharedArrayBuffer, so the in-browser ONNX
  // model can run multi-threaded. Mirrors the production headers in vercel.json.
  server: {
    port: 5173,
    open: false,
    headers: CROSS_ORIGIN_ISOLATION,
    // The Python backend (incl. its virtualenv) and the multi-GB ML workspace
    // live in this repo; watching them blocks the dev server on startup.
    watch: {
      ignored: ["**/backend/**", "**/ml/**", "**/docs/**", "**/test-results/**", "**/playwright-report/**"],
    },
  },
  preview: {
    headers: CROSS_ORIGIN_ISOLATION,
  },
  // onnxruntime-web ships prebuilt ESM + wasm; pre-bundling it stalls the dev server.
  // Only scan the real entry: by default Vite crawls every .html under the
  // root, which here includes backend/.venv and the multi-GB ml/ workspace.
  optimizeDeps: {
    entries: ["index.html"],
    exclude: ["onnxruntime-web"],
  },
  build: {
    outDir: "dist",
    sourcemap: false,
    rolldownOptions: {
      output: {
        // Vendor chunks hold only the packages they name. Pulling each package's dependencies in as well would put
        // code the landing page shares with recharts into vendor-charts, and the landing page would then preload
        // all of recharts.
        codeSplitting: {
          includeDependenciesRecursively: false,
          groups: [
            { name: "vendor-ui", test: /node_modules[\\/](clsx|tailwind-merge|class-variance-authority)[\\/]/, priority: 5 },
            {
              // recharts and its runtime dependencies (several are CommonJS; splitting them across page chunks makes
              // vendor-charts import from those pages, a cycle that breaks module initialisation).
              name: "vendor-charts",
              test: /node_modules[\\/](recharts|recharts-scale|react-smooth|d3-[^\\/]+|victory-vendor|internmap|lodash|decimal\.js-light|eventemitter3|fast-equals|tiny-invariant|prop-types|react-is)[\\/]/,
              priority: 4,
            },
            {
              name: "vendor-react",
              test: /node_modules[\\/](react|react-dom|react-router|react-router-dom|scheduler|@remix-run)[\\/]/,
              priority: 3,
            },
            { name: "vendor-motion", test: /node_modules[\\/](framer-motion|motion-dom|motion-utils)[\\/]/, priority: 2 },
            { name: "vendor-query", test: /node_modules[\\/]@tanstack[\\/]/, priority: 1 },
          ],
        },
      },
    },
  },
});
