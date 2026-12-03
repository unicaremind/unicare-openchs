import { defineConfig } from "@playwright/test";
import path from "node:path";

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  use: { baseURL: "http://127.0.0.1:13000", screenshot: "only-on-failure" },
  webServer: [
    {
      command: `${process.env.OPENCHS_TEST_PYTHON || "python3"} tests/frontend_fixture_server.py`,
      cwd: path.resolve(__dirname, ".."),
      env: { PYTHONPATH: "scripts:tests" },
      url: "http://127.0.0.1:18080/healthz", reuseExistingServer: false,
    },
    {
      command: `"${process.execPath}" node_modules/next/dist/bin/next start --hostname 127.0.0.1 --port 13000`,
      env: { OPENCHS_API_URL: "http://127.0.0.1:18080" },
      url: "http://127.0.0.1:13000", reuseExistingServer: false,
    },
  ],
});
