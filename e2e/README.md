# Browser fights

These tests start this backend and the website, open a real browser and play fights against a few
monsters. GitHub runs them on every pull request and on every change to `main`.

They use their own throwaway database (`e2e/.fights.sqlite3`), never `db.sqlite3` or the live one.
The heroes are easy to hit but have 5,000 hit points, so they survive until a monster has done what
the test is waiting for.

To run them on your computer, with `dnd-frontend` next to this repository and nothing else running
on ports 3000 and 8000:

```bash
cd e2e
npm ci
npx playwright install chromium
npx playwright test
```

Set `FRONTEND_DIR` if the website is somewhere else. To add a fight, copy one in `fights.spec.ts`.
