# Work with Git

The `Git` Orbit gives your endpoints the Git repository of a workspace: read files and history,
commit, branch, merge, and use worktrees. `stackemic` installs it. It works when you pass it.

```text
orbits=[Git]  ─▶  self.ctx.orbits.git  ─▶  git, in the project_root of the application
```

## Commit and read the history

```python title="app.py"
from pathlib import Path

from stackemic import GET, POST, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.orbits.git import Git

class Notes(Stack(BaseModel)):
    """Text files that Git keeps."""

    __route__ = "notes"

    @POST("save")
    async def save(self, name: str, text: str, message: str) -> str:
        """Write a note and commit it."""
        git = self.ctx.orbits.git
        file = Path(name).name  # Without folders, a note cannot leave the repository.
        (await git.root() / file).write_text(text, encoding="utf-8")
        commit = await git.commit(message, paths=[file])
        return commit.id

    @GET("history")
    async def history(self, name: str) -> list[str]:
        """List the commits of a note, newest first."""
        return [commit.subject for commit in await self.ctx.orbits.git.log(name)]

    @GET("before")
    async def before(self, name: str) -> str | None:
        """Return the text of a note before its last commit."""
        text = await self.ctx.orbits.git.read_file(name, "HEAD~1")
        return text.decode() if text is not None else None

api = Stackemic("notes", stacks=[Notes], orbits=[Git], database=SQLite)
```

Save the note `todo.txt` two times, with the messages `Add milk` and `Add bread`. The other two
endpoints then return:

```text
history: ['Add bread', 'Add milk']
before:  'Buy milk\n'
```

`examples/git_orbit.py` runs this application without user accounts. By default, an endpoint needs a signed-in user.

## Choose the operation



| You want | Call |
| --- | --- |
| The repository | `is_repository()`, `repository()`, `root()`, `current_branch()`, `resolve_commit(revision)`, `init(branch)` |
| The files | `tracked_files()`, `untracked_files()`, `ignored_files()`, `is_tracked(path)`, `ignored(paths, include_tracked=)`, `index_fingerprint()` |
| A file in a commit | `files_at(revision, folder)`, `read_file(path, revision)`, `read_files(paths, revision)` |
| What changed | `status()`, `changes(base, compare, path=, direct=, renames=, lines=)`, `diff(base, compare, path=, direct=, renames=, context=)` |
| The history | `log(path, revision=, limit=, exclude=, first_parent=, merges=, changes=, follow=)`, `last_commit(path)`, `patches(commits)`, `merge_base(a, b)`, `is_ancestor(commit, of)` |
| Branches and tags | `branches()`, `create_branch(name, start=)`, `checkout(name, detach=)`, `delete_branch(name, force=)`, `tags()` |
| A remote | `remotes()`, `remote_refs(remote, names)`, `fetch(remote, refs, depth=)`, `push(branch, remote, set_upstream=)` |
| A merge | `merge(branch)`, `abort_merge()` |
| Worktrees | `worktrees()`, `create_worktree(branch, path, start=)`, `remove_worktree(path, force=)`, `prune_worktrees()` |
| A commit or a patch | `commit(message, paths=, all_changes=)`, `create_patch(paths)`, `apply_patch(patch, three_way=)` |
| Another repository or limit | `at(folder)`, `within(scope)`, `with_limits(timeout=, output_limit=)` |
| Any other command | `run("stash", "list")`, which checks no path |



Each path that goes in or comes out is relative to the workspace. `log` gives each commit with
`limit=None`. `changes` and `diff` compare two revisions from the commit where their histories split;
`direct=True` compares the two revisions themselves.

## Work in several repositories

```text
self.ctx.orbits.git             ─▶  workspace/        branch of the request
self.ctx.orbits.git.at("app")   ─▶  workspace/app/    its own repository
self.ctx.orbits.git.at("docs")  ─▶  workspace/docs/   its own repository
```

`at(folder)` returns the same client for another folder, in the same request. Here the workspace holds
the repositories `app` and `docs`:

```python
@GET("branches")
async def branches(self) -> dict[str, str | None]:
    git = self.ctx.orbits.git
    return {name: await git.at(name).current_branch() for name in ("app", "docs")}
```

```text
{'app': 'main', 'docs': 'draft'}
```

A relative folder starts at the workspace. An absolute folder is used as it is, and then `workspace` is
not resolved. A folder that does not exist raises `NotFoundError` with the code `workspace_not_found`.
`at` accepts any folder, so choose it in your code and never pass it a path from a caller.

## Fetch and push

A fetch can take longer than a read. `with_limits` returns a client with another timeout or output
limit, and keeps what you do not give:

```python
from stackemic.orbits.git import GitTimeoutError, GitUnavailableError

@POST("publish")
async def publish(self) -> str:
    git = self.ctx.orbits.git.at("app").with_limits(timeout=180)
    try:
        await git.fetch("origin", ["main"])
        await git.push(set_upstream=True)
    except (GitTimeoutError, GitUnavailableError):
        return "try again"
    return "published"
```

```text
published
```

`push()` sends the checked-out branch to the same name on `origin`. After `fetch`,
`resolve_commit("FETCH_HEAD")` gives the fetched commit. `remote_refs` asks the remote what it holds,
and `remotes()` gives each address. An address can hold a password, so do not show it to a caller.

To get one commit of an address into a new folder, call `init()`, then
`fetch(address, [commit], depth=1)`, then `checkout("FETCH_HEAD", detach=True)`. The server must allow a
fetch of a commit id.

## Read a range of commits

`exclude` leaves out the history of a revision, and `changes=True` adds the changed files.
`patches` returns the text of each commit:

```python
@GET("since")
async def since(self, tag: str) -> list[dict[str, object]]:
    git = self.ctx.orbits.git.at("app")
    commits = await git.log(exclude=[tag], changes=True, limit=None)
    patches = await git.patches([commit.id for commit in commits], context=0)
    return [
        {
            "subject": commit.subject,
            "files": [change.path for change in commit.changes or ()],
            "lines": sum(
                line.startswith("+") and not line.startswith("+++")
                for line in patches[commit.id].splitlines()
            ),
        }
        for commit in commits
    ]
```

With two commits after the tag `v1`, a rename and then a new line, `since(tag="v1")` returns:

```text
[{'subject': 'Add a line', 'files': ['guide.md'], 'lines': 1},
 {'subject': 'Rename the notes', 'files': ['guide.md'], 'lines': 0}]
```

An excluded commit that the repository no longer has excludes nothing. A merge has no changes and an
empty patch. With `first_parent=True`, `log` gives a merge the changes that it brought.

## Follow a file through renames

```python
@GET("story")
async def story(self, path: str) -> list[list[str]]:
    commits = await self.ctx.orbits.git.at("app").log(path, follow=True, limit=None)
    return [
        [change.status, change.previous_path or "", change.path]
        for commit in commits
        for change in commit.changes or ()
    ]
```

```text
story(path="guide.md")
[['M', '', 'guide.md'], ['R', 'notes.md', 'guide.md'], ['A', '', 'notes.md']]
```

`follow` needs a file path, and its case must match. The history ends before the first commit in which
the file is outside the scope.

## Apply a patch that no longer fits

With `three_way=True`, Git merges a patch over newer changes. Conflicts are a result:

```python
@POST("patch")
async def patch(self, patch: str) -> list[str]:
    git = self.ctx.orbits.git.at("app")
    result = await git.apply_patch(patch.encode(), three_way=True)
    return list(result.conflicts)
```

For a patch that changes a line of `guide.md` that a later commit also changed, it returns:

```text
['guide.md']
```

The file then holds conflict markers. `apply_patch` returns `GitPatch(paths, conflicts)`. A three-way
patch is also added to the index, and it is refused while the index has conflicts. Without
`three_way`, a patch that does not fit raises `GitError` and changes nothing.

## Handle a merge with conflicts

A conflict is a result, not an error:

```python
git = self.ctx.orbits.git
merge = await git.merge("feature/search")
if not merge.merged:
    await git.abort_merge()
    return {"conflicts": list(merge.conflicts)}
```

## Give a request its own workspace

`workspace` takes a folder, or a function that gets the request. Here each request names a tree:

```python
from pathlib import Path

from stackemic.errors import PermissionDeniedError
from stackemic.orbits import OrbitRequest, WorkspaceRoot

def tree(request: OrbitRequest) -> Path:
    trees = WorkspaceRoot(Path("/srv/trees"))
    folder = trees.resolve(request.payload["tree"])
    if not trees.contains(folder):
        raise PermissionDeniedError("The tree is outside /srv/trees")
    return folder

api = Stackemic("trees", stacks=[Trees], orbits=[Git(tree)], database=SQLite)
```

`request` holds `app`, `route`, `payload`, `ctx`, and `transport`. The function runs at the first Git
call of the request, over HTTP, MCP, and the CLI.

## Limit what an operation can touch

`within` returns a client for a part of the workspace:

```python title="scope.py"
from pathlib import Path

from stackemic.orbits import PathScope
from stackemic.orbits.git import SyncGitClient

git = SyncGitClient("shop")
api = git.within(PathScope(Path("shop/api")))

print([change.path for change in git.changes()])
print([change.path for change in api.changes()])
api.commit("Change web", paths=["web/app.ts"])
```

```text
['api/app.py', 'web/app.ts']
['api/app.py']
GitScopeError: The path is outside the scope: web/app.ts
```

A refused commit changes nothing. A commit is also refused when the index already holds a path outside
the scope, and a patch when it reads or writes one.

`SyncGitClient` and its async form `GitClient` need no application, so scripts and jobs can use them. In
an endpoint without `async`, call `self.ctx.orbits.git.sync`.

## Say who helped with a commit

Stackemic adds nothing to your messages. Pass `attribution` to add a line:

```python
from stackemic.orbits.git import CommitAttribution

assistant = CommitAttribution(co_author="Example <noreply@example.com>")
await git.commit("Add search", all_changes=True, attribution=assistant)
```

The message then ends with `Co-authored-by: Example <noreply@example.com>`.

## Publish endpoints

```python
Git(endpoints=True)                        # GET /git/status, /git/diff, /git/log, ...
Git(endpoints=True, write_endpoints=True)  # also POST /git/commits, /git/merge, ...
```

Both are off by default. HTTP, MCP, and the CLI select them as `GitReads.status` or `GitWrites.commit`.
Protect them as your own endpoints: a caller of `GitWrites` can change the repository.

## Know what can fail



| Error | Status | When |
| --- | --- | --- |
| `NotARepositoryError` | 404 | The workspace is not in a repository. |
| `GitArgumentError` | 422 | A branch or a revision is not valid, such as `--output=x`. |
| `GitScopeError` | 403 | A path is outside the workspace or the scope. |
| `GitError` | 409 | Git refused. The message is the one that Git wrote. |
| `GitTimeoutError` | 504 | Git ran longer than the timeout. |
| `GitOutputLimitError` | 500 | Git wrote more than the output limit. |
| `GitUnavailableError` | 503 | The `git` program does not exist or cannot start. |



Each error is a `GitError`, so one `except` clause catches them all. A command that is stopped is first
asked to end, so that Git can remove its lock files. A failed read never looks like an empty list. A value that can be absent, such as an unknown commit, is
`None`.

- The application is not ready while the `git` program is missing.
- Git runs with the policy, the timeout, and the output limit of the
  [Run commands](20-commands-orbit.md) when the application has that Orbit.
- Worktrees stay in the workspace. `Git(worktrees="../trees")` puts them in another folder, and
  `create_worktree(branch, path, anywhere=True)` accepts any path that your code chose. The result tells
  whether it made the branch (`new_branch`). `worktrees()` marks the `main` and the `bare` entry.
- Git writes its messages in English, also when its translations are installed.
- In a merged application, the default workspace is the `project_root` of the host.
