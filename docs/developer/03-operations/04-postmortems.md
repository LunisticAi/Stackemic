# Postmortems

A postmortem records what failed, how you know, and who fixes it. Write one when a release or a running service affected users. State the impact and keep uncertainty visible.

Collect these first:

- the timeline;
- the release identity (tag, commit, bundle digest) or the runtime identity;
- the evidence, the decisions, and the recovery receipts.

## Start from this template

Copy it and fill every field. Write `unknown` when you do not know.

```markdown title="postmortem.md"
# <short title>

## Impact and detection
Who was affected, how, for how long, and what detected it.

## Timeline
| Time (UTC) | Observed event | Source |
| --- | --- | --- |

## Root cause
Evidence:
Hypothesis:
Confirmed cause:
Missing evidence:

## Containment, recovery, validation
What stopped the harm, what restored service, what proved it.

## Corrective actions
| Action | Source owner and contract | Due | Validation |
| --- | --- | --- | --- |
```

## Timeline

Record exact observed events and timestamps. Do not write what somebody probably did.



| Write | Not |
| --- | --- |
| `14:02 publish-npm failed; job log line 88` | `npm broke around 2pm` |
| `14:10 run cancelled with gh run cancel` | `we reacted quickly` |



## Root cause

Keep the confirmed cause apart from hypotheses. This example is invented to show the form:

```text
Evidence:          materialize reports "invalid immutable release asset
                   state: archive=0 digest=1"
Hypothesis:        somebody deleted the archive asset by hand
Confirmed cause:   unknown
Missing evidence:  the audit record of the asset deletion
```

## Corrective actions

Give every action an owner, a due date, and a validation. A durable action changes a source file and the check that protects it.

```text
Action:      reject a release asset change outside the workflow
Owner:       release.yml and its contract test
Due:         <date>
Validation:  the new test fails without the change and passes with it
```

## Avoid these failures



| Do not | Do this |
| --- | --- |
| Turn the postmortem into a generic checklist | Describe this incident |
| Delete failed evidence | Keep it and link it |
| Blame an unverified cause | Mark it as a hypothesis |
| Add a compatibility path to hide a past failure | Fix the owner of the contract |



## Next steps

Update the source template that owns the subject, and its focused contract check. For a stopped release, follow [Release recovery](03-release-recovery.md).
