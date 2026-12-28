import { type CSSProperties, useEffect, useMemo, useRef, useState } from 'react'
import { Button, Label, Menu, MenuItem, MenuTrigger, Popover, Tab, TabList, TabPanel, Tabs, ToggleButton, ToggleButtonGroup } from 'react-aria-components'

import { RequestPanel } from './components/RequestPanel'
import { ApplicationsSection } from './components/ApplicationsSection'
import { PluginsPanel } from './components/PluginsPanel'
import { NavigationTree } from './components/NavigationTree'
import { StackPanel } from './components/StackPanel'
import { ModelPanel } from './components/ModelPanel'
import { AppGraphPanel } from './components/AppGraphPanel'
import { AdaptersPanel } from './components/AdaptersPanel'
import { selectInitialNodeId } from './endpointSelection'
import { getDemoArtifact, listDemoArtifacts, type DemoArtifactId } from './mockArtifacts'
import { buildNavigationTree, findNavigationNode } from './navigationTree'
import { countPluginWarnings } from './pluginStates'
import { SIDEBAR_WIDTH_MAX, SIDEBAR_WIDTH_MIN } from './sidebarLayout'
import {
  DEMO_SOURCE_PREFIX,
  formatProjectLabel,
  PROJECT_SOURCE_PREFIX,
  resolveAutomaticProjectSelection,
  resolveSourceSelection,
} from './sourceSelection'
import { useArtifacts } from './useArtifacts'
import { useProjects } from './useProjects'
import { useSidebarWidth } from './useSidebarWidth'
import { useThemeMode } from './useThemeMode'

function LoadingPanel(props: { title: string; detail: string; compact?: boolean }) {
  return (
    <div
      data-testid={props.compact ? 'sidebar-loading-state' : 'main-loading-state'}
      className={`flex h-full items-center justify-center rounded-2xl border border-info-bg bg-info-bg px-6 text-center shadow-inner ${
        props.compact ? 'py-10' : 'min-h-[24rem] py-16'
      }`}
    >
      <div className="mx-auto max-w-sm">
        <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl border border-info/30 bg-surface shadow-sm dark:bg-canvas">
          <div className="h-5 w-5 animate-spin rounded-full border-2 border-info/30 border-t-info" />
        </div>
        <div className="mt-4 panel-heading text-info">{props.title}</div>
        <p className="mt-2 text-sm leading-6 text-muted">{props.detail}</p>
      </div>
    </div>
  )
}

type MainTab = 'explorer' | 'adapters' | 'plugins' | 'app-graph'

const MAIN_TABS: Array<{ id: MainTab; label: string }> = [
  { id: 'explorer', label: 'Explorer' },
  { id: 'adapters', label: 'Adapters' },
  { id: 'plugins', label: 'Plugins' },
  { id: 'app-graph', label: 'Graph' },
]

export default function App() {
  const [selectedInstanceId, setSelectedInstanceId] = useState<string | null>(null)
  const [sourceUrl, setSourceUrl] = useState<string | null>(null)
  const [demoId, setDemoId] = useState<DemoArtifactId | ''>('')
  const shellRef = useRef<HTMLDivElement | null>(null)
  const sidebarRef = useRef<HTMLElement | null>(null)
  const {
    sidebarWidth,
    isResizingSidebar,
    handleSidebarResizeStart,
    handleSidebarResizeKeyDown,
  } = useSidebarWidth(shellRef)
  const { projects, loading: projectsLoading } = useProjects(true)
  const selectedProject = useMemo(
    () => projects.find((project) => project.instance_id === selectedInstanceId) || null,
    [projects, selectedInstanceId],
  )
  const [artifacts, setArtifacts, watch] = useArtifacts(sourceUrl, selectedProject?.artifacts_etag ?? null)
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const [selectedTab, setSelectedTab] = useState<MainTab>('explorer')
  const [selectedAdapterOutput, setSelectedAdapterOutput] = useState<string | null>(null)
  const [selectedAdapterEntity, setSelectedAdapterEntity] = useState<string | null>(null)
  const [theme, setTheme] = useThemeMode()

  const demoCatalog = useMemo(() => listDemoArtifacts(), [])
  const selectedSourceLabel = useMemo(
    () => demoCatalog.find((demo) => demo.id === demoId)?.label || formatProjectLabel(selectedProject),
    [demoCatalog, demoId, selectedProject],
  )
  const nodes = useMemo(() => (artifacts ? buildNavigationTree(artifacts) : []), [artifacts])
  const pluginWarningCount = artifacts ? countPluginWarnings(artifacts.plugin_states) : 0
  const runtimeOrigin = demoId ? null : watch?.runtimeOrigin ?? null
  const sourceIdentity = demoId ? `demo:${demoId}` : selectedProject
    ? `${selectedProject.source}:${selectedProject.instance_id}:${selectedProject.project_key}`
    : ''
  const isCachedSource = !demoId && selectedProject?.source === 'cache'
  const isInitializingArtifacts = Boolean(!demoId && selectedInstanceId && !artifacts && !watch?.error)
  const isLoadingRuntimeData = projectsLoading || isInitializingArtifacts || Boolean(watch?.loading && !artifacts)
  const loadingTitle = projectsLoading ? 'Discovering projects' : 'Loading project data'
  const loadingDetail = projectsLoading
    ? 'Reading the local Stackemic project catalog.'
    : 'Compiling the selected project artifacts for the explorer.'

  useEffect(() => {
    setSelectedAdapterOutput(null)
    setSelectedAdapterEntity(null)
    setSelectedTab('explorer')
    if (sidebarRef.current) sidebarRef.current.scrollTop = 0
  }, [sourceIdentity])

  useEffect(() => {
    const documents = artifacts?.adapter_documents || {}
    const outputNames = Object.keys(documents).sort((left, right) => left.localeCompare(right))
    setSelectedAdapterOutput((current) => outputNames.includes(current || '') ? current : outputNames[0] || null)
    const document = documents[selectedAdapterOutput || '']
    const entityIds = new Set(document?.entities.map((entity) => entity.id) || [])
    setSelectedAdapterEntity((current) => current && entityIds.has(current) ? current : document?.entities[0]?.id || null)
  }, [artifacts, selectedAdapterOutput])

  useEffect(() => {
    if (demoId) {
      setSourceUrl(null)
      return
    }
    if (!selectedInstanceId) {
      setSourceUrl(null)
      return
    }
    const params = new URLSearchParams({ instance_id: selectedInstanceId })
    if (selectedProject?.project_key) {
      params.set('project_key', selectedProject.project_key)
    }
    setSourceUrl(`/stackemic/view?${params.toString()}`)
  }, [demoId, selectedInstanceId])

  useEffect(() => {
    const nextInstanceId = resolveAutomaticProjectSelection(
      projects,
      selectedInstanceId,
      demoId,
    )
    if (nextInstanceId !== selectedInstanceId) setSelectedInstanceId(nextInstanceId)
  }, [demoId, projects, selectedInstanceId])

  useEffect(() => {
    if (!demoId || sourceUrl !== null) return

    const demo = getDemoArtifact(demoId)
    setArtifacts(demo)
  }, [demoId, sourceUrl, setArtifacts])

  useEffect(() => {
    if (!nodes.length) {
      setSelectedNodeId(null)
      return
    }
    if (findNavigationNode(nodes, selectedNodeId)) {
      return
    }
    setSelectedNodeId(selectInitialNodeId(nodes))
  }, [nodes, selectedNodeId])

  const selectedNode = useMemo(() => findNavigationNode(nodes, selectedNodeId), [nodes, selectedNodeId])
  const shellStyle = {
    '--devtools-sidebar-width': `${sidebarWidth}px`,
  } as CSSProperties

  return (
    <div className="app-shell px-4 py-4 lg:px-6 lg:py-6">
      <div
        ref={shellRef}
        style={shellStyle}
        className="mx-auto grid h-[calc(100vh-2rem)] min-h-0 max-w-[1800px] gap-4 lg:h-[calc(100vh-3rem)] lg:[grid-template-columns:var(--devtools-sidebar-width)_minmax(0,1fr)]"
      >
        <div className="relative h-full min-h-0">
          <aside
            ref={sidebarRef}
            data-testid="left-sidebar"
            className="glass-panel flex h-full min-h-0 flex-col gap-4 overflow-y-auto overscroll-contain p-4"
          >
            <div className="shrink-0 rounded-3xl bg-gradient-to-br from-surface via-surface-muted to-canvas border border-primary/25 p-4 shadow-panel">
              <div className="flex items-start gap-3">
                <div className="min-w-0 flex-1">
                  <div className="panel-heading text-primary/80">Runtime Explorer</div>
                  <h1 className="mt-1 text-lg font-semibold tracking-tight">Stackemic DevTools</h1>
                </div>
                <div className="flex shrink-0 items-center gap-2">
                  <ToggleButtonGroup
                    data-testid="theme-toggle-group"
                    aria-label="Theme mode"
                    selectionMode="single"
                    selectedKeys={[theme]}
                    onSelectionChange={(keys) => {
                      const next = Array.from(keys as Iterable<unknown>)[0]
                      if (next === 'auto' || next === 'light' || next === 'dark') setTheme(next)
                    }}
                    className="inline-flex items-center rounded-pill border border-primary/20 bg-primary/10 p-1 text-muted"
                  >
                    <ToggleButton
                      id="auto"
                      data-testid="theme-mode-auto"
                      className={({ isSelected, isFocusVisible }) =>
                        `rounded-pill px-2.5 py-1 text-[10px] font-semibold uppercase tracking-[0.16em] transition ${
                          isSelected ? 'bg-primary text-on-primary shadow-sm' : 'text-muted hover:bg-surface'
                        } ${isFocusVisible ? 'outline-none ring-2 ring-focus ring-offset-2 ring-offset-surface' : ''}`
                      }
                    >
                      Auto
                    </ToggleButton>
                    <ToggleButton
                      id="light"
                      data-testid="theme-mode-light"
                      className={({ isSelected, isFocusVisible }) =>
                        `rounded-pill px-2.5 py-1 text-[10px] font-semibold uppercase tracking-[0.16em] transition ${
                          isSelected ? 'bg-primary text-on-primary shadow-sm' : 'text-muted hover:bg-surface'
                        } ${isFocusVisible ? 'outline-none ring-2 ring-focus ring-offset-2 ring-offset-surface' : ''}`
                      }
                    >
                      Light
                    </ToggleButton>
                    <ToggleButton
                      id="dark"
                      data-testid="theme-mode-dark"
                      className={({ isSelected, isFocusVisible }) =>
                        `rounded-pill px-2.5 py-1 text-[10px] font-semibold uppercase tracking-[0.16em] transition ${
                          isSelected ? 'bg-primary text-on-primary shadow-sm' : 'text-muted hover:bg-surface'
                        } ${isFocusVisible ? 'outline-none ring-2 ring-focus ring-offset-2 ring-offset-surface' : ''}`
                      }
                    >
                      Dark
                    </ToggleButton>
                  </ToggleButtonGroup>
                  <div className="shrink-0 rounded-pill border border-primary/20 bg-primary/10 px-2.5 py-1 text-[10px] font-medium uppercase tracking-[0.16em] text-muted">
                    {demoId ? 'Demo' : isCachedSource ? 'Cached' : 'Live'}
                  </div>
                </div>
              </div>

              <div className="mt-2">
                <Label htmlFor="source-picker" className="sr-only">
                  Source
                </Label>
                <MenuTrigger>
                  <Button
                    id="source-picker"
                    aria-label="Source"
                    data-testid="source-picker-button"
                    className="surface-input flex h-10 min-w-0 flex-1 items-center justify-between gap-3 text-left text-sm font-medium text-content"
                  >
                    <span className="min-w-0 flex-1 truncate">{selectedSourceLabel}</span>
                    <svg
                      aria-hidden="true"
                      viewBox="0 0 16 16"
                      className="h-3.5 w-3.5 shrink-0 text-muted"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="1.75"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    >
                      <path d="M4 6l4 4 4-4" />
                    </svg>
                  </Button>
                  <Popover placement="bottom start">
                    <Menu
                      aria-label="Source"
                      onAction={(key) => {
                        const next = resolveSourceSelection(String(key))
                        setSelectedInstanceId(next.selectedInstanceId)
                        setDemoId(next.demoId)
                      }}
                      className="z-50 min-w-[16rem] rounded-2xl border border-line bg-popover p-1.5 text-content shadow-lg outline-none"
                    >
                      {projects.map((project) => (
                        <MenuItem
                          key={project.instance_id}
                          id={`${PROJECT_SOURCE_PREFIX}${project.instance_id}`}
                          textValue={formatProjectLabel(project)}
                          className={({ isFocused }) =>
                            `cursor-default rounded-xl px-3 py-2 text-sm outline-none transition ${
                              isFocused
                                ? 'bg-info-bg text-info'
                                : 'text-content'
                            }`
                          }
                        >
                          {formatProjectLabel(project)}
                        </MenuItem>
                      ))}
                      {demoCatalog.map((demo) => (
                        <MenuItem
                          key={demo.id}
                          id={`${DEMO_SOURCE_PREFIX}${demo.id}`}
                          textValue={demo.label}
                          className={({ isFocused }) =>
                            `cursor-default rounded-xl px-3 py-2 text-sm outline-none transition ${
                              isFocused
                                ? 'bg-info-bg text-info'
                                : 'text-content'
                            }`
                          }
                        >
                          {demo.label}
                        </MenuItem>
                      ))}
                    </Menu>
                  </Popover>
                </MenuTrigger>
              </div>
            </div>

            {isCachedSource && selectedProject ? (
              <div
                data-testid="cached-source-notice"
                className="rounded-2xl border border-info-bg bg-info-bg px-4 py-3 text-sm text-info shadow-sm"
              >
                <div className="font-semibold">Cached view</div>
                <div className="mt-1 text-xs leading-6">
                  Read from artifacts generated {selectedProject.last_seen_at}. Start the app to refresh and to send requests.
                </div>
              </div>
            ) : null}

            {watch?.error ? (
              <div className="rounded-2xl border border-danger bg-danger-bg px-4 py-3 text-sm text-danger shadow-sm">
                <div className="font-semibold">Refresh error</div>
                <div className="mt-1 text-xs leading-6">{watch.error}</div>
              </div>
            ) : null}

            {artifacts ? (
              <ApplicationsSection applications={artifacts.applications || {}} />
            ) : null}

            {pluginWarningCount ? (
              <button
                type="button"
                data-testid="plugin-warnings-chip"
                onClick={() => setSelectedTab('plugins')}
                className="stat-chip shrink-0 self-start border-warning/30 bg-warning-bg text-warning transition hover:border-warning"
              >
                {pluginWarningCount === 1 ? '1 plugin warning' : `${pluginWarningCount} plugin warnings`}
              </button>
            ) : null}

            <div className="panel-card shrink-0 flex flex-col bg-gradient-to-b from-surface/95 to-surface-muted/80 dark:from-canvas/95 dark:to-surface/75">
              {artifacts ? (
                <NavigationTree key={sourceIdentity} artifacts={artifacts} nodes={nodes} selectedNodeId={selectedNodeId} isSelectionActive={selectedTab === 'explorer'} onSelect={(nodeId) => {
                  setSelectedNodeId(nodeId)
                  setSelectedTab('explorer')
                }} />
              ) : isLoadingRuntimeData ? (
                <LoadingPanel title={loadingTitle} detail={loadingDetail} compact />
              ) : selectedProject && watch?.error ? (
                <div
                  data-testid="sidebar-unavailable-state"
                  className="flex h-full items-center justify-center rounded-2xl border border-dashed border-line bg-surface-muted px-6 py-10 text-center text-sm text-muted"
                >
                  Project data unavailable. DevTools retries the selected project.
                </div>
              ) : (
                <div className="flex h-full items-center justify-center rounded-2xl border border-dashed border-line bg-surface-muted px-6 py-10 text-center text-sm text-muted">
                  Waiting for a project to be selected.
                </div>
              )}
            </div>
          </aside>

          <div className="absolute inset-y-0 -right-4 z-20 hidden w-4 items-center justify-center lg:flex">
            <div
              role="separator"
              tabIndex={0}
              aria-label="Resize sidebar"
              aria-orientation="vertical"
              aria-valuemin={SIDEBAR_WIDTH_MIN}
              aria-valuemax={SIDEBAR_WIDTH_MAX}
              aria-valuenow={sidebarWidth}
              data-testid="sidebar-resize-handle"
              onPointerDown={handleSidebarResizeStart}
              onKeyDown={handleSidebarResizeKeyDown}
              className={`flex h-20 w-3 cursor-col-resize items-center justify-center rounded-pill border border-line bg-surface/90 shadow-sm transition hover:border-primary/50 hover:bg-info-bg focus:outline-none focus:ring-2 focus:ring-focus ${
                isResizingSidebar ? 'border-primary/60 bg-info-bg' : ''
              }`}
            >
              <span className="h-8 w-1 rounded-pill bg-line-strong" />
            </div>
          </div>
        </div>

        <main className="glass-panel h-full min-h-0 overflow-hidden">
          <Tabs selectedKey={selectedTab} onSelectionChange={(key) => setSelectedTab(key as MainTab)} className="flex h-full min-h-0 flex-col">
            <TabList aria-label="Runtime views" className="flex shrink-0 gap-2 border-b border-line px-4 pt-4 lg:px-6">
              {MAIN_TABS.map(({ id, label }) => (
                <Tab key={id} id={id} className={({ isSelected, isFocusVisible }) =>
                  `cursor-pointer rounded-t-xl border-b-2 px-4 py-3 text-sm font-medium ${isSelected ? 'border-primary text-primary' : 'border-transparent text-muted hover:bg-surface-muted'} ${isFocusVisible ? 'outline-none ring-2 ring-focus' : ''}`
                }>
                  {label}
                </Tab>
              ))}
            </TabList>
            <TabPanel id="explorer" className="min-h-0 flex-1 overflow-auto p-4 outline-none lg:p-6">
              {artifacts && selectedNode ? (
                selectedNode.type === 'stack' ? (
                  <StackPanel
                    artifacts={artifacts}
                    stackId={selectedNode.stackId}
                    stackNode={selectedNode}
                    onOpenEndpoint={(endpointId) => setSelectedNodeId(`endpoint:${endpointId}`)}
                    onOpenAdapters={(outputName) => {
                      setSelectedAdapterOutput(outputName)
                      setSelectedAdapterEntity(null)
                      setSelectedTab('adapters')
                    }}
                  />
                ) : selectedNode.type === 'model' && selectedNode.modelId ? (
                  <ModelPanel artifacts={artifacts} modelId={selectedNode.modelId} />
                ) : selectedNode.type === 'endpoint' && selectedNode.endpointId ? (
                  <RequestPanel
                    artifacts={artifacts}
                    endpointId={selectedNode.endpointId}
                    onOpenAdapter={(outputName, entityId) => {
                      setSelectedAdapterOutput(outputName)
                      setSelectedAdapterEntity(entityId)
                      setSelectedTab('adapters')
                    }}
                  />
                ) : (
                  <div className="panel-card text-sm text-muted">Select a node to begin.</div>
                )
              ) : isLoadingRuntimeData ? (
                <LoadingPanel title={loadingTitle} detail={loadingDetail} />
              ) : (
                <div className="flex h-full min-h-[24rem] items-center justify-center">
                  <div className="panel-card max-w-xl text-center">
                    <div className="panel-heading">No selection</div>
                    <h2 className="mt-2 panel-title">Choose a stack, model, or endpoint</h2>
                    <p className="mt-3 panel-subtitle">
                      The left navigation is the canonical DevTools tree. Pick a stack to inspect ownership, a model to inspect structure, or an endpoint to inspect its runtime contract.
                    </p>
                  </div>
                </div>
              )}
            </TabPanel>
            <TabPanel id="adapters" className="min-h-0 flex-1 overflow-auto p-4 outline-none lg:p-6">
              {artifacts ? (
                <AdaptersPanel
                  documents={artifacts.adapter_documents}
                  selectedOutputName={selectedAdapterOutput}
                  selectedEntityId={selectedAdapterEntity}
                  runtimeOrigin={runtimeOrigin}
                  onSelectOutput={(outputName) => {
                    setSelectedAdapterOutput(outputName)
                    const document = artifacts.adapter_documents[outputName]
                    setSelectedAdapterEntity(document?.entities[0]?.id || null)
                  }}
                  onSelectEntity={setSelectedAdapterEntity}
                />
              ) : isLoadingRuntimeData ? (
                <LoadingPanel title={loadingTitle} detail={loadingDetail} />
              ) : (
                <div className="panel-card text-sm text-muted">No adapter documents available.</div>
              )}
            </TabPanel>
            <TabPanel id="plugins" className="min-h-0 flex-1 overflow-auto p-4 outline-none lg:p-6">
              {artifacts ? (
                <PluginsPanel key={sourceIdentity} artifacts={artifacts} />
              ) : isLoadingRuntimeData ? (
                <LoadingPanel title={loadingTitle} detail={loadingDetail} />
              ) : (
                <div className="panel-card text-sm text-muted">No plugin states available.</div>
              )}
            </TabPanel>
            <TabPanel id="app-graph" className="min-h-0 flex-1 overflow-auto p-4 outline-none lg:p-6">
              {isLoadingRuntimeData ? (
                <LoadingPanel title={loadingTitle} detail={loadingDetail} />
              ) : (
                <AppGraphPanel graph={artifacts?.app_graph} />
              )}
            </TabPanel>
          </Tabs>
        </main>
      </div>
    </div>
  )
}
