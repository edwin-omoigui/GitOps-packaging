# Packaging and promotion sample

This repository takes an application from a commit to production. Every release is built once,
checked, and published as packages that never change afterwards. What moves from dev to production
is a file that lists their digests, so every stage runs the same bytes with its own settings.

It needs only Python: no registry, no cluster and no account. The GitHub Actions workflow in
`.github/` runs the same code.

Follow [the packaging and promotion walkthrough](packaging-overview.md) to see what changes at each stage.

## Try it

You need Python 3.11 or newer. Only the `pip` step needs the internet.

```
python -m venv .venv
.venv\Scripts\Activate.ps1                   # macOS and Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pipeline demo
python -m pytest
```

The demo walks through a pull request, two releases and three stages in a throwaway copy
(`demo-run/`). It also breaks some rules on purpose, so you can see what stops them.

## How it works

```
commit --> build --> seal --> publish --> registry
                                              |
                      what dev asks for --> solve --> lock --> compile --> deploy dev
                                                       |
                                                       +--> promote to staging, then production
```

1. **Build.** Each image, chart and package has its own job, and none of those jobs has a key.
   People write names and placeholders. The build fills in versions and digests.
2. **Seal.** A separate job, which ran none of that code, signs what the build announced.
3. **Publish.** One job checks every archive and signature before it writes anything. For a pull
   request it stops there: everything is checked and nothing is published.
4. **Solve.** `environments/dev/cluster.yaml` says what the cluster should run. The solver picks a
   version, adds whatever that needs, and writes exact digests to `package.lock.json`.
5. **Compile.** The lock and the settings of a stage become the Flux files in `generated/`.
6. **Deploy and promote.** Dev runs the lock first. Staging then gets that same lock, and
   production gets it from staging once a person approves.

A package is a small artifact. It says which manifests to apply, what it needs (`requires`), what it
offers (`provides`) and what can be configured (`configuration`). Each layer points to the next one
by digest, so one digest in the lock fixes everything below it:

```
lock --> package --> manifests --> chart and images
```

There are two channels. Release branches (`main`, `master`, `release/*`) publish to `edge` with the
version unchanged. Everything else goes to `scratch`, with a version that says where it came from,
such as `1.0.0-scratch.pr61.g7d3d239`.

## The rules

| Rule | Where | Demo step |
|---|---|---|
| A pull request publishes nothing | `publish.py` | 1 |
| The branch decides the channel | `versions.py` | 1, 2 |
| The same content can be published again. Other content under the same version is refused | `publish.py` | 3, 9 |
| Nothing is written until everything is checked | `publish.py`, `seal.py` | 4 |
| A package asks for what it needs, such as a database, and the solver finds a package that offers it | `solve.py` | 5 |
| Promotion copies the lock that the earlier stage runs. Nothing is solved or built again | `stages.py` | 6 |
| A new release moves a stage only when someone asks | `stages.py` | 7 |
| Generated files are never edited by hand | `stages.py` | 8 |
| Scratch builds stay on dev, and nothing in `edge` can use one | `stages.py`, `build.py`, `solve.py` | tests |
| One required check fails when any job failed, was skipped or was forgotten | `github.py` | tests |

## The folders

| Folder | What is in it |
|---|---|
| `images/`, `charts/`, `packages/` | What gets built |
| `environments/` | What each stage runs: what it asks for, its lock, its settings and its generated files |
| `contract/` | JSON Schemas for packages, cluster definitions and locks |
| `pipeline/` | The code behind every step, on your machine and on GitHub |
| `.github/` | `ci.yml` puts the jobs in order, and `build.yml` builds and seals one artifact |
| `tests/` | The rules above, tested |
| `out/` | The stand-in registry and clusters. Git ignores it |

`VERSION` is the version of everything in this repository.

## Release and promote

```
python -m pipeline release --as main         # what a push to main does
python -m pipeline refresh dev               # solve again, and keep locked versions that still fit
python -m pipeline deploy dev
python -m pipeline promote staging
python -m pipeline deploy staging
python -m pipeline promote production --approve
python -m pipeline deploy production
```

For the next release, change something, raise `VERSION` and publish again. Then let the packages you
name move with `python -m pipeline upgrade dev orders`, deploy dev, and promote as before.

`refresh`, `upgrade` and `promote` only write files in `environments/`. In real use you commit those
files and someone reviews them in a pull request, where `python -m pipeline check dev` proves that
nobody edited the lock or the generated files.

To start over, delete `out/` and begin again at `release --as main`.

## Try your own build on dev

1. Run `python -m pipeline release`. It publishes your working copy to `scratch` and prints the
   version.
2. In `environments/dev/cluster.yaml`, add the scratch source and ask for exactly that version:

   ```yaml
   sources:
     - name: scratch
       kind: PackageRegistry
       url: oci://registry.example.com/demo/packages/scratch
     - name: edge
       kind: PackageRegistry
       url: oci://registry.example.com/demo/packages/edge
   requires:
     - name: orders
       range: "1.0.0-scratch.local.g67f6e9c"
   ```

3. Run `refresh dev` and `deploy dev`. Staging refuses this lock.

To go back, undo the edit and repeat step 3.

## Add your own component

1. Copy `images/orders-api`, `charts/orders` and `packages/orders` to folders with the new name, and
   replace `orders` inside the copies.
2. In `ci.yml`, add a job for each new folder, and add those jobs to the `needs` of `publish` and
   `ci-gate`. The tests fail if you forget one.
3. Ask for the new package in `environments/dev/cluster.yaml`. Its settings go in
   `environments/common/configuration/<name>/settings.yaml`, and a stage can override them in its own
   `configuration/` folder.

The demo and the tests use `orders` and `postgres`, so remove those last.

## Use it on GitHub

1. Add a repository secret named `SEAL_KEY` with a long random value, for example from
   `python -c "import secrets; print(secrets.token_hex(32))"`.
2. Make `ci-gate` the only required check of your main branch.

Every run starts with an empty registry, so a published version is only protected between runs once
you connect a real one. After a push, the result is kept for seven days as an artifact named
`registry`. Pull requests from forks fail, because GitHub does not give them the secret.

You can also run the workflow on your machine with Docker and [act](https://github.com/nektos/act).
Use a copy that is committed to Git, and change both artifact actions in it to `@v4`, because act
0.2.99 does not support newer ones:

```
act push -W .github/workflows/ci.yml -P ubuntu-24.04=catthehacker/ubuntu:act-24.04 -s SEAL_KEY=any-text --artifact-server-path out/act
```

## Replace the stand-ins

| Here | For real use |
|---|---|
| A folder in the standard OCI layout, `out/registry` (`oci.py`) | A registry, with its login only in the publish job |
| A signature made with a shared key (`seal.py`) | GitHub artifact attestations, which need no shared key. Private repositories need GitHub Enterprise Cloud |
| An image that holds only the application files, so it cannot run (`formats.py`) | Your normal image build |
| A record of what would start, `out/clusters` (`deploy.py`) | Flux, reading `environments/<stage>/generated` |
| `--approve` | A review of the promotion pull request |

The formats are the real ones, so other tools can read the output. After one `release --as main` and
`refresh dev`, for example, with `crane registry serve --address 127.0.0.1:5055` in a second terminal:

```
crane push out/registry/registry.example.com/demo/charts/edge/orders 127.0.0.1:5055/demo/charts/edge/orders:1.0.0
helm pull oci://127.0.0.1:5055/demo/charts/edge/orders --version 1.0.0 --plain-http
kubectl kustomize environments/dev/generated
```

Helm reports the same digest that `release` printed.

## Before you rely on it

- Move `pipeline/`, `contract/` and `build.yml` to a repository of their own, and pin it by commit.
  Here a pull request can change the very checks that judge it.
- Add what this sample leaves out: vulnerability scans, Helm and Kubernetes validation, registry
  logins for clusters, a safe way to remove packages, and the automation that opens the pull
  requests.
