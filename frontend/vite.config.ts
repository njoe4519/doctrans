// @lovable.dev/vite-tanstack-config already includes the following — do NOT add them manually
// or the app will break with duplicate plugins:
//   - tanstackStart, viteReact, tailwindcss, tsConfigPaths, nitro (build-only using cloudflare as a default target),
//     componentTagger (dev-only), VITE_* env injection, @ path alias, React/TanStack dedupe,
//     error logger plugins, and sandbox detection (port/host/strictPort).
// You can pass additional config via defineConfig({ vite: { ... }, etc... }) if needed.
import { defineConfig } from "@lovable.dev/vite-tanstack-config";

export default defineConfig({
  tanstackStart: {
    // Redirect TanStack Start's bundled server entry to src/server.ts (our SSR error wrapper).
    // nitro/vite builds from this
    server: { entry: "server" },
  },
  vite: {
    server: {
      // The app calls the backend via relative /api/* paths (same-origin in
      // production, where doctranslate's FastAPI process serves both). In
      // `vite dev` there's no backend on this port, so proxy /api to the
      // Python server -- run it on a different port than this dev server's
      // default 8080, e.g. `doctranslate web --port 8000`.
      proxy: {
        "/api": "http://localhost:8000",
      },
      // Vite blocks requests with an unrecognized Host header by default --
      // needed so tunnels (ngrok, etc.) pointed at this dev server aren't
      // rejected with "Blocked request. This host is not allowed."
      allowedHosts: true,
    },
  },
});
