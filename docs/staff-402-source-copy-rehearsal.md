# Staff #402 source-copy rehearsal

Run `python3 -B tests/rehearse_tracked_stage.py` from a local repository containing commit
`8641084af8eb662aba3eb4259e31833e39686ba0` (tree `3d273c32d0e7e117e29bd912dcc31cf89e924851`).
Use Python 3.12, Git and GNU tar. This is a manual test because a shallow CI checkout may lack the pinned object.
The test uses only temporary destinations, never starts the application and has no deploy mode.

## What failed in the fixture

The checkout in `scripts/deploy_production.sh` passes `git status --porcelain` with six ignored synthetic files.
The script later stages the working directory, excluding only Git metadata, the API virtual environment,
data, web dependencies and the Next build. All six extras enter that archive.
The test compares its tar arguments and generated-file predicate to the pinned script and v4 workflow.
All six satisfy neither tracked membership nor the generated predicate, triggering the
`STAGE_UNKNOWN_EXTRA_FILE` condition. This demonstrates a possible mechanism for run 52146169464.
It does not identify any files in that failed stage or establish their origin.

## Separate protected change required

1. Preserve the failed stage and all evidence. Do not retry its cleanup, reuse an existing release directory
   or alter the classification list. The current deploy script skips building an existing release directory.
2. After separate approval, bind the new release to its approved full commit and tree. Require a new,
   empty staging location. Use the equivalent of `git archive --format=tar <approved-commit>` and compare
   with `git ls-tree -rz <approved-commit>`. Reject path escapes, unexpected entries and unsupported types.
   The fixture requires all 851 regular blobs. Omit only the zero-byte tracked `data/.gitkeep`, create empty
   `data/` and verify every other blob. A missing lockfile or changed tracked build file fails closed.
3. Keep the canonical isolated validation, disk, backup and restore gates. Rebuild the API environment
   from the staged requirements and web dependencies from the staged lockfile in a clean environment.
   Never copy prebuilt dependencies or runtime data from the checkout. Verify all tracked bytes again
   after building, including tracked `apps/web/next-env.d.ts` even though its path also matches a generated name.
4. Retain the existing post-build classification, sensitive-file, symlink, owner/device and runtime-reference
   safeguards. Verify service traversal, read access, interpreter execution and standalone assets before
   separately authorized activation through the canonical activator. Keep rollback and health checks intact.

The rehearsal covers source selection only. It does not run the historical cleanup workflow, build dependencies,
inspect the host, validate service access, handle records or authorize a cutover. The historic workflow has
different exact release pins and cannot serve as an authorization for #402.
