# RAE + Ultrafarma — isolated test

This repository is a disposable, public test harness. It does not modify the upstream
Reverse API Engineer repository or any existing project.

## Safety boundaries

- Uses a GitHub-hosted Windows runner and its preinstalled Google Chrome.
- Installs Reverse API Engineer from the upstream repository at pinned commit
  `dca472c9d3ac82ec568c71670dd68b83a2abfd19`.
- Uses only the explicitly free `opencode/big-pickle` model after checking the model
  catalog at runtime. If it is unavailable or not marked free, the run stops.
- Does not configure secrets, API keys, personal tokens, logins, or cookies.
- Opens only public Ultrafarma pages and performs read-only product search.
- Stores generated files, HAR and logs as a GitHub Actions artifact, not in the
  upstream repository.
- The workflow has read-only repository permissions.

## Run

Open **Actions → RAE Ultrafarma isolated test → Run workflow**.
The workflow also runs on pushes to `main`.

The first test searches for **Myrafer 400**. A successful result requires a real browser
capture, a generated Python client, and a successful client execution. A setup-only
pass is not counted as a successful RAE test.

No credentials or secrets should ever be added to this repository.
