# RAE + Ultrafarma — isolated test

This is a disposable, public test harness. It does not modify the upstream
Reverse API Engineer repository or any other project.

## Safety boundaries

- Runs only when manually started from the **Actions** tab.
- Uses a GitHub-hosted Windows runner and its preinstalled Google Chrome.
- Checks out Reverse API Engineer at the pinned commit
  `dca472c9d3ac82ec568c71670dd68b83a2abfd19`, without writing to upstream.
- Uses `opencode/big-pickle` only if the runtime catalog explicitly marks it free.
  If it is unavailable or not marked free, the test stops without fallback.
- No API keys, passwords, personal tokens, account logins, or personal cookies are
  configured or required by this test.
- Visits only the public Ultrafarma website and searches for **Myrafer 400**.
- Does not add products to a cart, buy, submit account forms, use private APIs,
  bypass bot protections, or use stealth.
- Saves the generated client, browser HAR and logs as a short-lived Actions artifact.
  Nothing is uploaded to the upstream RAE repository.
- The workflow requests read-only repository permissions.

## Run

1. Open the **Actions** tab.
2. Select **RAE Ultrafarma isolated test**.
3. Click **Run workflow** and confirm.

A successful result requires a real browser capture, a generated Python client,
and successful execution of that generated client against fresh public search data.
A setup-only pass does not count as success.

Do not add secrets, tokens, passwords, or credentials to this repository.
