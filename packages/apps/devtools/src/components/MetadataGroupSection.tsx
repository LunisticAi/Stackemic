import { Button, Disclosure, DisclosurePanel } from 'react-aria-components'

function renderPillList(values: string[], emptyLabel = 'None') {
  if (values.length === 0) {
    return <span className="soft-pill">{emptyLabel}</span>
  }
  return (
    <div className="mt-2 flex flex-wrap gap-2">
      {values.map((value) => (
        <span key={value} className="soft-pill font-mono text-[11px]">
          {value}
        </span>
      ))}
    </div>
  )
}

type MetadataGroup = {
  label: string
  values: string[]
  emptyLabel?: string
}

function renderGroups(groups: MetadataGroup[]) {
  return (
    <div className="mt-4 grid gap-3 md:grid-cols-2">
      {groups.map((group) => (
        <div
          key={group.label}
          className="rounded-2xl border border-line bg-surface/80 px-4 py-3 shadow-sm dark:bg-canvas/50"
        >
          <div className="text-xs font-medium uppercase tracking-[0.18em] text-muted">
            {group.label}
          </div>
          {renderPillList(group.values, group.emptyLabel)}
        </div>
      ))}
    </div>
  )
}

export function MetadataGroupSection(props: {
  sectionLabel: string
  title: string
  groups: MetadataGroup[]
  collapsible?: boolean
}) {
  if (props.collapsible) {
    return (
      <section className="section-card">
        <Disclosure>
          {({ isExpanded }) => (
            <>
              <Button
                slot="trigger"
                data-group-labels={props.groups.map((group) => group.label).join(' | ')}
                className="flex w-full items-center justify-between gap-3 text-left"
              >
                <div>
                  <div className="panel-heading">{props.sectionLabel}</div>
                  <h3 className="mt-1 text-lg font-semibold tracking-tight text-content">
                    {props.title}
                  </h3>
                </div>
                <div className="flex items-center gap-2">
                  <span className="stat-chip">{props.groups.length} groups</span>
                  <span className="soft-pill">{isExpanded ? 'Hide' : 'Show'}</span>
                </div>
              </Button>
              {isExpanded ? (
                <DisclosurePanel className="pt-4">
                  {renderGroups(props.groups)}
                </DisclosurePanel>
              ) : null}
            </>
          )}
        </Disclosure>
      </section>
    )
  }

  return (
    <section className="section-card">
      <div className="flex items-center justify-between gap-3">
        <div>
          <div className="panel-heading">{props.sectionLabel}</div>
          <h3 className="mt-1 text-lg font-semibold tracking-tight text-content">
            {props.title}
          </h3>
        </div>
        <span className="stat-chip">{props.groups.length} groups</span>
      </div>
      {renderGroups(props.groups)}
    </section>
  )
}
