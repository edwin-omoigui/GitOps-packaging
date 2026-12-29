# How a package reaches production

Publishing a release makes it available. Promotion chooses which release an environment runs.
The difference is easy to see when the demo publishes version `1.1.0` of the orders service.
Dev keeps running `1.0.0` until you request an upgrade. Staging must then wait for dev to run
the new version, and production waits for approval.

Follow the [setup instructions](README.md#try-it) and run `python -m pipeline demo`.
The demo writes to `demo-run/` and simulates the registry and clusters on your machine.

## Two decisions to review

| Decision | What to review | What changes |
| --- | --- | --- |
| Is this release ready to publish? | Application code, image inputs, Helm chart, package definitions and tests | A release build publishes versioned artifacts. A pull request only verifies them. |
| Should this environment run it? | Package versions and digests, environment settings and generated manifests | The environment receives a lock file and the manifests compiled from it. |

A team can use separate pull requests for these decisions. This sample keeps the application
and environments together so you can follow both in one checkout. GitHub Actions handles the
build and publication checks. The local commands demonstrate the environment changes.

## What gets built

The [orders package](packages/orders/package.yaml) points to deployment files and requires a
database compatible with `^16.0.0`. The [Postgres package](packages/postgres/package.yaml)
provides that capability at `16.2.0`. The version of the database capability is independent
of the version of the package that supplies it.

1. **Build.** The pipeline builds the orders image and chart, then uses their digests to
   build the orders package. Postgres can build independently.
2. **Seal.** A separate job signs the build result. The build job has no signing key.
3. **Verify.** The publisher checks the job results, archives, signatures and destinations
   before writing anything. A changed archive or a conflicting version stops the release.
4. **Publish.** Images and charts are written before the packages that refer to them.
   Repeating a release with identical content leaves the existing artifacts unchanged.

The [CI workflow](.github/workflows/ci.yml) runs on pull requests and pushes to `main`,
`master` and `release/*`. A normal release goes to the `edge` channel. Pull requests
verify scratch builds without publishing. Local scratch builds can run in dev only.

## What gets promoted

The [dev definition](environments/dev/cluster.yaml) asks for orders. The solver also
selects Postgres to satisfy the database requirement. It writes the exact versions and
digests to `environments/dev/package.lock.json`. A digest identifies the content,
so you can compare two environments without relying on version labels alone.

The [stage configuration](environments/stages.yaml) sets the order of promotion.
Each stage receives the same lock and compiles its own settings. In step 6 of the demo
the orders release stays at `1.0.0` across all three stages.

| Stage | Replicas | Log level | What allows the deployment |
| --- | ---: | --- | --- |
| Dev | 1 | debug | The requested packages resolve and pass validation. |
| Staging | 1 | info | Dev has already deployed this lock. |
| Production | 3 | info | Staging has deployed this lock and a person approves promotion. |

## Try upgrading just the orders service

Step 7 publishes version `1.1.0` of both packages. Compare what each command does.

| Command | Result in the demo |
| --- | --- |
| `python -m pipeline refresh dev` | Keeps both packages at `1.0.0` because they still meet the requirements. |
| `python -m pipeline upgrade dev orders` | Moves orders to `1.1.0` and keeps Postgres at `1.0.0`. |
| `python -m pipeline promote staging` | Refuses promotion because dev has not deployed the new lock. |
| `python -m pipeline deploy dev` | Validates the files and records the new lock as running in dev. |
| `python -m pipeline promote staging` | Copies the proven lock into staging and generates its manifests. |

To follow these commands manually, start with the [release sequence](README.md#release-and-promote)
and publish a second version first. Use `python -m pipeline refresh dev --latest` when
you intend to reconsider every package. Edit the package inputs or settings and regenerate
the manifests. The `check` command detects manual edits to generated files.

## Where the simulation ends

The sample stores OCI artifacts in a local directory and records what a cluster would run.
The sample image contains application files only. The production approval flag models a
review decision. The demo does not contact a Kubernetes cluster.

For a live deployment, use a persistent registry, runnable images, trusted signing and
verification jobs, and an environment review process. A GitOps controller such as Flux
can apply reviewed manifests after merge. See [the implementation notes](README.md#replace-the-stand-ins)
for the parts to replace and [GitHub setup](README.md#use-it-on-github) for the
`SEAL_KEY` repository secret needed by the sample workflow.
