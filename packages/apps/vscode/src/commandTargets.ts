export interface CommandDocument {
  uri: string;
  path: string;
  text: string;
}

export interface CommandWorkspaceFolder {
  uri: string;
  name: string;
  path: string;
}

export interface CommandTargetHost {
  activePythonDocument(): CommandDocument | undefined;
  openPythonDocument(uri: string): Promise<CommandDocument | undefined>;
  folderForUri(uri: string): CommandWorkspaceFolder | undefined;
  workspaceFolders(): readonly CommandWorkspaceFolder[];
  selectWorkspaceFolder(
    folders: readonly CommandWorkspaceFolder[],
  ): Promise<CommandWorkspaceFolder | undefined>;
  openPythonDocuments(folder: CommandWorkspaceFolder): readonly CommandDocument[];
  findPythonDocumentUris(folder: CommandWorkspaceFolder): Promise<readonly string[]>;
  selectPythonDocument(
    folder: CommandWorkspaceFolder,
    uris: readonly string[],
  ): Promise<string | undefined>;
}

export async function resolveCommandDocument(
  host: CommandTargetHost,
  preferredUri?: string,
): Promise<CommandDocument | undefined> {
  if (preferredUri) {
    const preferredDocument = await host.openPythonDocument(preferredUri);
    if (preferredDocument) {
      return preferredDocument;
    }
  }

  const active = host.activePythonDocument();
  if (active && host.folderForUri(active.uri)) {
    return active;
  }

  const folders = host.workspaceFolders();
  const preferredFolder = preferredUri ? host.folderForUri(preferredUri) : undefined;
  const folder = preferredFolder
    ?? (folders.length === 1 ? folders[0] : await host.selectWorkspaceFolder(folders));
  if (!folder) {
    return undefined;
  }

  const openDocuments = host.openPythonDocuments(folder);
  const candidateUris = openDocuments.length > 0
    ? openDocuments.map((document) => document.uri)
    : await host.findPythonDocumentUris(folder);
  if (candidateUris.length === 0) {
    throw new Error(`No Python file was found in ${folder.name}`);
  }
  const selectedUri = candidateUris.length === 1
    ? candidateUris[0]
    : await host.selectPythonDocument(folder, candidateUris);
  return selectedUri ? host.openPythonDocument(selectedUri) : undefined;
}
