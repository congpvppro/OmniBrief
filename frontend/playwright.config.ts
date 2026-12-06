import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: "list",
  use: {
    baseURL: "http://127.0.0.1:5174",
    channel: "chrome",
    headless: true,
  },
  webServer: [
    {
      command: "..\\.venv\\Scripts\\python.exe -m tests.e2e_server",
      cwd: "../backend",
      url: "http://127.0.0.1:8123/api/v1/health/live",
      reuseExistingServer: false,
      timeout: 30_000,
    },
    {
      command: "npx vite --host 127.0.0.1 --port 5174 --strictPort",
      cwd: ".",
      env: {
        VITE_API_PROXY_TARGET: "http://127.0.0.1:8123",
      },
      url: "http://127.0.0.1:5174",
      reuseExistingServer: false,
      timeout: 30_000,
    },
  ],
});
