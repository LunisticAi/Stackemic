import type { ReactNode } from 'react'

type ArtifactHeroStat = {
  label: string
  value: ReactNode
  mono?: boolean
}

export function ArtifactHero(props: {
  sectionLabel: string
  recordType: string
  title: string
  summary?: string | null
  description?: string | null
  stats: ArtifactHeroStat[]
  className: string
  sectionLabelClassName: string
  recordTypeClassName: string
  summaryClassName: string
  descriptionClassName: string
  statLabelClassName: string
}) {
  return (
    <section className={props.className}>
      <div className={props.sectionLabelClassName}>{props.sectionLabel}</div>
      <div className={props.recordTypeClassName}>Record type: {props.recordType}</div>
      <h2 className="mt-2 text-3xl font-semibold tracking-tight">{props.title}</h2>
      {props.summary ? <p className={props.summaryClassName}>{props.summary}</p> : null}
      {props.description ? (
        <p className={props.descriptionClassName}>{props.description}</p>
      ) : null}

      <div className="mt-5 grid gap-3 md:grid-cols-2 xl:grid-cols-4">
        {props.stats.map((stat) => (
          <div key={stat.label} className="rounded-2xl border border-primary/15 bg-primary/5 px-4 py-3">
            <div className={props.statLabelClassName}>{stat.label}</div>
            <div className={`mt-2 text-sm font-medium text-content ${stat.mono ? 'font-mono text-[11px]' : ''}`}>
              {stat.value}
            </div>
          </div>
        ))}
      </div>
    </section>
  )
}
