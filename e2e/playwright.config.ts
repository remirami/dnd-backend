import { defineConfig, devices } from '@playwright/test';

// Where the website's code is. On GitHub it is checked out next to these tests.
const website = process.env.FRONTEND_DIR || '../../dnd-frontend';

export default defineConfig({
  testDir: '.',
  timeout: 120_000,
  expect: { timeout: 15_000 },
  fullyParallel: true,
  workers: 2,
  // No retries: every fight already allows for unlucky dice
  retries: 0,
  forbidOnly: !!process.env.CI,
  reporter: process.env.CI ? [['github'], ['list'], ['html', { open: 'never' }]] : 'list',
  use: {
    ...devices['Desktop Chrome'],
    baseURL: 'http://localhost:3000',
    viewport: { width: 1440, height: 900 },
    screenshot: 'only-on-failure',
    actionTimeout: 15_000,
  },
  webServer: [
    {
      command: `${process.env.PYTHON || 'python'} start_backend.py`,
      url: 'http://localhost:8000/api/enemies/?search=Zombie',
      timeout: 90_000,
    },
    {
      command: process.env.CI ? 'npm run start' : 'npm run dev',
      cwd: website,
      url: 'http://localhost:3000/login',
      // 127.0.0.1 and localhost are different sites to a browser, like the live website and backend
      env: { NEXT_PUBLIC_API_URL: 'http://127.0.0.1:8000/api', NEXT_TELEMETRY_DISABLED: '1' },
      timeout: 90_000,
    },
  ],
});
