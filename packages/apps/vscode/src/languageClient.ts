import {
  ExecuteCommandRequest,
  LanguageClient,
  type DynamicFeature,
  type StaticFeature,
} from "vscode-languageclient/node";

function isExecuteCommandFeature(feature: StaticFeature | DynamicFeature<unknown>): boolean {
  return (
    "registrationType" in feature &&
    feature.registrationType.method === ExecuteCommandRequest.method
  );
}

/**
 * The language client for one workspace folder.
 *
 * The stock client registers every command in the server's `executeCommandProvider`
 * as a VS Code command. The extension registers those command IDs itself and sends
 * `workspace/executeCommand` to the server of the document's folder, so the stock
 * registration fails with `command '<id>' already exists`, and a second workspace
 * folder would collide with the first. This client leaves that feature out.
 */
export class StackemicLanguageClient extends LanguageClient {
  override registerFeature(feature: StaticFeature | DynamicFeature<unknown>): void {
    if (isExecuteCommandFeature(feature)) {
      return;
    }
    super.registerFeature(feature);
  }
}
