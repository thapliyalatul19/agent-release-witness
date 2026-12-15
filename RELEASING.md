# Releasing

A release is five steps. The upload to PyPI is done by `.github/workflows/release.yml`; nobody runs `twine upload` by hand and no PyPI token exists.

1. **Bump the version.** Change `__version__` in `src/agent_release_witness/__init__.py`. That is the one place the build reads, and the one the tests and the release workflow check (`tests/test_versions.py`, `tools/check_dist_version.py`). Use a normal version such as `0.1.1`. Three more files carry a version number that nothing checks, so change them by hand in the same commit: `CITATION.cff` (`version:`), `plugins/release-witness/.claude-plugin/plugin.json` (`"version"`), and the sample output in `docs/PLUGIN.md` (`Version:`). Some README and doc files also quote the tools' own output with the version in it: the first lines of `README.md` and the samples in `packages/costwitness/README.md`, `packages/aiops-pack/README.md` and `packages/grantwitness/README.md` (a test fails if the last one is stale), plus the version lines in `packages/costwitness/docs/`. Find them with `git grep -n "0\.1\.0" -- "*.md"` (put the old version in the pattern) and change the ones that quote current output. Leave the recorded sample folders (`*-demo`, `example-report`, `action-fixtures`) and `VALIDATION.md`: they say which version produced them. Commit to `main` (through a pull request).
2. **Write the changelog.** Add a `## 0.1.1` section to `CHANGELOG.md` and commit it with the bump. Wait for the `ci` workflow to be green on that commit.
3. **Tag the commit.** The tag is `v` plus the version, on a commit that is on `main`:
   `git tag -a v0.1.1 -m "Agent Release Witness 0.1.1"` then `git push origin v0.1.1`
4. **Publish a GitHub release for the tag.** Releases, Draft a new release, choose the tag, write the notes, press **Publish release**. A draft does not start the workflow; publishing does. A release marked pre-release also starts it and uploads to PyPI as a pre-release version.
5. **Watch the workflow.** Actions, `release`. The `build` job runs first. The `publish` job then waits for your approval in the `pypi` environment: open the run, press **Review deployments**, tick `pypi`, approve. When it ends green, check `https://pypi.org/project/agent-release-witness/` and run `pip install agent-release-witness==0.1.1` in a clean environment.

## What the workflow checks before it uploads

- The run is on a tag, not a branch, and the tagged commit is on `main`.
- It builds one source archive and one wheel from that commit, and `twine check --strict` passes on both.
- The version inside both files equals the tag without its `v` (`tools/check_dist_version.py`). A tag `v0.1.2` on a commit that still says `0.1.1` stops here.
- The wheel installs in an empty environment, `arw --version` runs and `arw demo` reaches `BLOCKED` with no network.
- Only the `publish` job can ask GitHub for the identity token PyPI trusts. It uploads exactly the files the `build` job checked.

## Running it by hand

Use this only to retry a release whose workflow failed. Actions, `release`, **Run workflow**. Set **Use workflow from** to the tag (for example `v0.1.1`), not to `main`, and type the same tag in the confirm box. A run started from a branch is refused, and the `pypi` environment would also refuse it. To retry a failed run you can instead press **Re-run failed jobs** on it.

## If a release is wrong

- PyPI never lets a version number be uploaded twice, even after a delete. Fix the problem and release the next version (`0.1.2`).
- To warn people off the bad version: PyPI, the project, **Manage**, **Releases**, the version, **Options**, **Yank**, with a reason. A yanked version stays installable with an exact pin (`==0.1.1`) but is skipped by a plain `pip install`. Yank is the rollback; it is reversible with **Unyank**.
- Then mark the GitHub release as a pre-release or edit its notes to point to the fixed version. Do not delete the tag; the attestation on PyPI names it.
- If the workflow failed before the `publish` job, nothing was uploaded. Fix the cause, then re-run the failed jobs, or delete the tag and the release and start again from step 3.

## One-time setup (already done once; kept here so it can be redone)

GitHub, repository **Settings, Environments, New environment**, name `pypi`:

- Required reviewers: the maintainer. Leave **Prevent self-review** off while there is only one maintainer, or nobody can approve.
- Deployment branches and tags: **Selected branches and tags**, add a rule of type **Tag** with pattern `v*`.
- No secrets and no variables.

PyPI, project `agent-release-witness`, **Manage, Publishing, GitHub Actions**, add a publisher with owner `thapliyalatul19`, repository `agent-release-witness`, workflow file `release.yml`, environment `pypi`. After the first release has published through it, delete any old PyPI API token for the project.
