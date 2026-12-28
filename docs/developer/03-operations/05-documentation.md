# Documentation authoring

Change a documentation template under `.docsdoc/templates`. The pages under `docs/` and the
repository skills are generated from the templates. Edit only the templates: generated pages,
skills and `AGENTS.md` are outputs.

```text
.docsdoc/templates/**/*.mdx
          │  docsdoc dispatch (a maintainer)
          ├──▶ docs/**          Markdown pages
          ├──▶ .agents/skills   repository skills
          ├──▶ AGENTS.md
          └──▶ Website docs     MDX, from a clean main only
```

## Change a page

1. Edit the template of the subject.
2. Check the family of the page:

```sh
.venv/bin/python tools/check_docs_topology.py --family contributor  # your family
```

A passing topology check prints:

```text
Stackemic documentation topology is valid.
```

3. Describe the template change in the pull request. Say that `docs/` is generated and that a
   maintainer generates it again.

The families are `start`, `tutorials`, `guides`, `core`, `composition`, `dynamic`, `vectors`,
`integrations`, `extension-concepts`, `plugins`, `adapters`, `architecture`, `schema`, `reference`,
`production`, `extensions` and `contributor`.

## Own one subject in each template



| Frontmatter or block | Rule |
| --- | --- |
| `paths` | The first entry is the code that the page owns. Add more only for real dependencies |
| `paths` | Never `docs`, `docs/user` or `docs/developer` |
| `skills` | Declare each skill once, with a `description`, in its one owner template |
| `Skill` block | Only in the owner. Parts: `overview`, `workflow`, `checks`, `examples`, `body`. The first four are required |
| `CodeBase` and `Skill` blocks | Their text renders in place in the docs. Write each fact once |



A generated skill has at most 1500 words. The `stackemic` skill has at most 2000.

## Link to another page or skill



| Target | Write | Where |
| --- | --- | --- |
| A published page | `<templates.<lane>.<path />` | Page text |
| A section of pages | `<templates.<lane>.<folder>.toc />` | Section navigation only |
| A skill | `<skills.<skill-id />` | Inside paired `Skill` content |



Do not put a reference in frontmatter, in a `Skill` block of another owner, or in a hand-written
dependency list. Docsdoc resolves the targets and routes.

## Add a plugin or adapter page

Each package in `packages/plugins` and `packages/adapters` has exactly one page. Docsdoc finds the
packages, and strict doctor reports a missing, duplicate or malformed page before dispatch.



| Package | Page folder | Frontmatter |
| --- | --- | --- |
| Under `packages/plugins` | `user/07-plugins` | `blueprint: extension-package`, first `paths` entry is the package |
| Under `packages/adapters` | `user/08-adapters` | The same |



The blueprint `.docsdoc/blueprints/extension-package.mdx` requires five anchored sections in order:
purpose, install, configure, verify, limits. The anchors do not appear in published headings.

A general feature belongs in `user/06-capabilities`. A companion guide for a package owns a narrower
directory as its first path, not the package root.

## Fix a failed check



| You see | Why | Do this |
| --- | --- | --- |
| `implementation ownership must not include a docs directory` | A `paths` entry is under `docs` | Own the source folder |
| `words exceeds 1500-word budget` | A skill is too long | Shorten its `Skill` text |



Do not weaken strict native reference diagnostics.

## Next step

[Stackemic Contributor Documentation](../00-overview/01-index.md) routes you to other contributor subjects.
