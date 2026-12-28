<!-- docsdoc:docs-policy:start -->
<!-- docsdoc:docs-policy:fingerprint sha256:8897fd1da4dd3d12 docsdoc:0.2.0 -->
## DocsDoc Documentation Policy

This root agent file is a configured DocsDoc code output.

Managed root codebase outputs: `AGENTS.md`
Manual codebase outputs: none configured
Removed codebase outputs: none configured
Codebase mode: `links` (differential, guidance in `.docsdoc/codebase/**`)
Template sources: `.docsdoc/templates/**/*.mdx`
Active template: `user/00-overview/01-index`
Docs outputs: `docs/** (format=md, mdx_components=false)`, `../Website/sites/stackemic/content/pages/en/docs/v{docs_version}/** (format=mdx, mdx_components=true)`, `../Website/sites/stackemic/content/pages/en/changelog/** (format=mdx, mdx_components=true)`
Skill adapters: `codex`

Documentation and codebase guidance for this repository are managed through DocsDoc templates. Templates must be authored around coherent repository subjects, not output destinations.

Template methodology:

- Use root frontmatter `paths[0]` as the explicit code ownership and dispatch root for the subject. Add extra `paths` and `symbols` only for real dependency coverage.
- Keep the root markdown body as the docs narrative for that subject.
- HARD BOUNDARY: `<CodeBase>` and `<Skill>` blocks wrap docs text in place: their text renders in the docs and in agent outputs. Write each fact once. Use `<CodeBase private>` or `<Skill ... private>` only for text that agents need and readers do not; never in the user_facing lane.
- Declare each skill once under the template frontmatter key `skills` with its `description`.
- Use `<CodeBase>` for agent/codebase guidance derived from the subject, and `<Skill>` for skill-specific guidance derived from the same evidence.
- Split templates when subjects, ownership roots, or maintenance responsibilities diverge.

Current-state docs rule:

- Always write DocsDoc templates and generated docs for the current state of the codebase.
- Use git diffs, workflow diff metadata, and previous generated output only to locate files and subjects that need inspection.
- Do not cite, summarize, or compare against past functionality, removed behavior, legacy implementations, regressions, or before/after states unless that history is explicit user-facing behavior in the current codebase.

Repository versioning:

- Version source: `version.txt`
- `docsdoc maintain` writes change items and leaves the version alone. Before the merge, `docsdoc bump` sets the version and writes the release notes.
- A release tag closes the version.
- Breaking change: bump the minor on `0.x`, otherwise the major. Notable change: bump the patch on `0.x`, otherwise the minor. Any other change: bump the patch.
- `docsdoc maintain` records a `breaking` decision on each change item. `docsdoc bump --to <version>` sets another version.

Do not edit generated documentation, `AGENTS.md`, or dispatched agent/skill guidance directly when the change is meant to reflect repository behavior. Update the relevant `.docsdoc/templates/**/*.mdx` source instead, then run the DocsDoc workflow or dispatch command.

When agent skills are available, use the DocsDoc maintenance/setup skills before changing templates or generated outputs. Prefer `docsdoc-maintainer` for existing DocsDoc repositories, `docsdoc-update-docs-after-changes` after source changes, `docsdoc-migrate-repo-docs` for documentation migrations, and `docsdoc-setup-new-repo` for first-time setup.

DocsDoc workflows:

- After source changes: commit them in logical steps, then run `docsdoc maintain` until it returns `DONE`. Send each answer with `--workflow-input-json`, exactly as the returned item's `input_contract` asks. Maintain groups the commits since the last described commit, asks for change items written for readers, and updates the templates those items name. It writes change items only: `docsdoc bump` sets the version and writes the release notes before the merge.
- Move existing documentation into DocsDoc templates: `docsdoc migrate`
- Inspect repository state: `docsdoc status --full-details`
- Validate config and templates: `docsdoc doctor --strict`
- Regenerate the docs, codebase guidance, and skills of this checkout: `docsdoc dispatch --target all --output-scope project`
- Also write the docs outputs outside the project, such as a website checkout, on a machine where their paths exist: `docsdoc dispatch --target all`
- Regenerate only root agent files: `docsdoc dispatch --target codebase`
- Settle a dispatch that stopped with `generation_reconciliation_required`: `docsdoc generation settle`, or `docsdoc generation settle --keep-files` to keep the files as they are now
<!-- docsdoc:docs-policy:end -->
