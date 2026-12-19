import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The UI is built into dist/, which the Tauri app carries. It never loads anything remote.
export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  server: { host: "127.0.0.1", port: 1420, strictPort: true },
  build: { outDir: "dist", emptyOutDir: true },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
    // This laptop runs other heavy work beside the tests (docs/TEST_PLAN.md, section 3). One
    // worker thread, and time enough per test, so that a busy processor slows the run down
    // instead of failing it.
    pool: "threads",
    maxWorkers: 1,
    testTimeout: 30_000,
    hookTimeout: 30_000,
  },
});
