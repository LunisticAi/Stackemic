export type StackemicServerSettings = {
  extraArgs: string[];
  metadataModule: string;
  metadataImportPaths: string[];
  metadataSymbol: string;
  metadataTimeoutMs: number;
  metadataArtifactsPath: string;
  metadataPython: string;
};

const DEFAULT_METADATA_TIMEOUT_MS = 10_000;

export function buildRuntimeArgs(projectRoot: string, settings: StackemicServerSettings): string[] {
  const importArgs = settings.metadataImportPaths
    .map((entry) => entry.trim())
    .filter(Boolean)
    .flatMap((entry) => ["--metadata.importPath", entry]);
  return [
    ...settings.extraArgs,
    "--stdio",
    "--project-root",
    projectRoot,
    ...(settings.metadataModule ? ["--metadata.module", settings.metadataModule] : []),
    ...importArgs,
    "--metadata.symbol",
    settings.metadataSymbol || "app",
    "--metadata.timeoutMs",
    String(settings.metadataTimeoutMs || DEFAULT_METADATA_TIMEOUT_MS),
    ...(settings.metadataArtifactsPath
      ? ["--metadata.artifactsPath", settings.metadataArtifactsPath]
      : []),
    ...(settings.metadataPython.trim() ? ["--metadata.python", settings.metadataPython.trim()] : []),
  ];
}
