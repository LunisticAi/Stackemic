# Partial release recovery

A release run that stops part-way can leave some files public. You can resume it, because it never overwrites published bytes. Use this page to find what is public, then resume or withdraw the version.

```bash
gh run list --workflow release.yml    # find the run
gh run cancel <run-id>                # stop it before you act
```

Before you change anything, keep the release bundle, publication receipts, registry state, and CI evidence. Record:

```text
tag:                    v<version>
commit:                 <40-character SHA>
bundle digest:          <SHA-256 from the .sha256 asset>
completed registries:   <PyPI stages, npm packages, container>
failed job:             <job name>
```

## Find what is public

Read down to the failed job. Each row adds to the rows above it. The container jobs run beside the tests, so the candidate image can be public when a test job fails.



| Failed job | Can be public |
| --- | --- |
| `materialize` | Nothing |
| `attest` | A `candidate-<commit>` image on GHCR; the draft release can hold the bundle |
| Smoke and VSIX jobs, `*-pre-publication`, `container-publish`, `release-gate` | A `candidate-<commit>` image on GHCR |
| `publish-foundation`, `verify-foundation` | `stackemic-core` on PyPI |
| `publish-core`, `verify-core` | Core plugins on PyPI |
| `publish-optional`, `verify-python` | All Python distributions |
| `publish-npm`, `verify-npm` | npm packages |
| `verify-downstream-*`, `verify-public-lock`, `*-post-publication` | All PyPI and npm files |
| `complete` | VSIX assets, the GitHub Release, image tags |



## Resume the same version

Resume when the public files are correct. First check that the tag still points to the original commit. The command fetches the tag from `origin` and prints the commit:

```bash
python tools/check_release_tag.py --tag v<version> --commit <sha> \
  --allow-detached-head
```

Then verify the reserved bundle:

```bash
ARCHIVE=stackemic-release-v<version>.tar.gz
gh release download v<version> --pattern "$ARCHIVE*" --dir dist
(cd dist && sha256sum -c "$ARCHIVE.sha256")
for predicate in https://slsa.dev/provenance/v1 https://spdx.dev/Document/v2.3; do
  gh attestation verify "dist/$ARCHIVE" --repo <owner>/Stackemic \
    --signer-workflow <owner>/Stackemic/.github/workflows/release.yml \
    --source-ref refs/tags/v<version> --source-digest <sha> \
    --predicate-type "$predicate"
done
python -m tools.release_bundle extract --archive "dist/$ARCHIVE" \
  --outdir release-bundle --expected-commit <sha>
```

If the release holds the archive without its `.sha256` file, skip the `sha256sum` line. The workflow verifies both attestations and uploads only the missing digest. Never rebuild or replace the archive.

Ask which files each registry misses. These commands publish nothing:

```bash
python -m tools.release_registry --bundle-root release-bundle \
  plan-python --stage core --outdir plan-core   # foundation, core, optional
python -m tools.release_registry --bundle-root release-bundle \
  plan-npm --outdir plan-npm
```

Each prints `stage=... missing=[...] complete=[...]`. A changed or unexpected public byte makes it fail, and it blocks the rerun.

If something is already public, add a recovery notice to the draft GitHub Release. Then rerun:

```bash
gh run rerun <run-id>
```

All jobs run again, so `materialize` reads the reservation again. The publish jobs upload only missing files. The draft is published only after every downstream check passes.

## Withdraw a bad version

A published version cannot be replaced. Fix the source, then release a new patch version with [Releasing](02-releasing.md).



| Public part | Do this | Never |
| --- | --- | --- |
| PyPI | Yank every file of the version, for each published distribution, and give the reason | Delete a valid version to reuse its number |
| npm | `npm deprecate` each published package | Republish the same version |
| Container on GHCR | Keep the digest as evidence, remove mutable promotion tags, mark the release tag as affected | Rebuild the old tag |
| GitHub Release | Keep it as a draft, with a recovery notice | Replace its assets |



```bash
for package in stackemic stackemic-webmcp stackemic-tanstack stackemic-devtools; do
  npm deprecate "@lunisticai/$package@<version>" "<reason>"
done
```

Remove from the list each package that was not published.

## Read the failure



| You see | Why | Do this |
| --- | --- | --- |
| `invalid immutable release asset state: archive=0 digest=1` | Duplicate or missing release assets | Stop and investigate |
| `live tag v<version> does not match release commit` | The tag moved | Stop and investigate |
| `partial or unexpected registry release` | The registry holds a file that the bundle does not | Withdraw the version |
| `registry digest mismatch`, `downloaded bytes digest mismatch` | Public bytes differ from the bundle | Withdraw the version |
| `provenance identity mismatch` (npm), `PyPI attestation certificate identity mismatch` | Another repository, workflow, ref, or commit built the file | Withdraw the version |
| `registry verification did not converge after 12 attempts` | The registry does not show the files yet | Run the plan command, then rerun |
| `publication directory must be missing or empty`, `release extraction directory must be missing or empty` | `--outdir` holds files | Use an empty directory |
| `release v<version> is older than current latest v<newer>` | A newer release is public | Leave `latest` as it is |



## Next steps

If users were affected, record the incident with [Postmortems](04-postmortems.md) and link the recovery record from the release notes.
