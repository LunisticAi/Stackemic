// Runs inside the code-server extension host next to the Stackemic extension. It opens
// STACKEMIC_E2E_DOCUMENT, waits until the language server's answers are stable, and writes
// what the editor receives to STACKEMIC_E2E_RESULT.
//
// STACKEMIC_E2E_HOVERS: JSON list of [line text, word] pairs to hover.
// STACKEMIC_E2E_FIX_CODES: comma-separated diagnostic codes whose first quick fix to apply.
const fs = require("node:fs");
const vscode = require("vscode");

const TIMEOUT_MS = Number(process.env.STACKEMIC_E2E_TIMEOUT_MS || 180000);

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function poll(read, done) {
  const deadline = Date.now() + TIMEOUT_MS;
  let value = await read();
  while (!done(value) && Date.now() < deadline) {
    await sleep(500);
    value = await read();
  }
  return value;
}

/** Wait until `read` returns the same JSON three times in a row. */
async function stable(read) {
  let previous;
  let same = 0;
  return poll(
    async () => {
      const value = JSON.stringify(await read());
      same = value === previous ? same + 1 : 0;
      previous = value;
      return JSON.parse(value);
    },
    () => same >= 3,
  );
}

function hoverText(hovers) {
  return (hovers || [])
    .flatMap((hover) => hover.contents)
    .map((content) => (typeof content === "string" ? content : content.value))
    .join("\n");
}

function decodeTokens(document, legend, tokens) {
  const decoded = [];
  if (!tokens || !legend) {
    return decoded;
  }
  let line = 0;
  let character = 0;
  for (let index = 0; index < tokens.data.length; index += 5) {
    const [deltaLine, deltaStart, length, type] = tokens.data.slice(index, index + 5);
    line += deltaLine;
    character = deltaLine === 0 ? character + deltaStart : deltaStart;
    const range = new vscode.Range(line, character, line, character + length);
    decoded.push({ line, character, type: legend.tokenTypes[type], text: document.getText(range) });
  }
  return decoded;
}

function rangeJson(range) {
  return [range.start.line, range.start.character, range.end.line, range.end.character];
}

function diagnosticsJson(document, uri) {
  return vscode.languages
    .getDiagnostics(uri)
    .filter((diagnostic) => diagnostic.source === "stackemic")
    .map((diagnostic) => ({
      code: typeof diagnostic.code === "object" ? diagnostic.code.value : diagnostic.code,
      docs: typeof diagnostic.code === "object" ? String(diagnostic.code.target) : null,
      message: diagnostic.message,
      severity: diagnostic.severity,
      range: rangeJson(diagnostic.range),
      text: document.getText(diagnostic.range),
      related: (diagnostic.relatedInformation || []).map((item) => ({
        file: item.location.uri.path.split("/").pop(),
        range: rangeJson(item.location.range),
        message: item.message,
      })),
    }))
    .sort((left, right) => left.range[0] - right.range[0] || left.range[1] - right.range[1]);
}

async function hints(document, uri) {
  const fullRange = new vscode.Range(0, 0, document.lineCount, 0);
  const result = await vscode.commands.executeCommand("vscode.executeInlayHintProvider", uri, fullRange);
  return (result || []).map((hint) => ({
    line: hint.position.line,
    character: hint.position.character,
    label: typeof hint.label === "string" ? hint.label : hint.label.map((part) => part.value).join(""),
    paddingLeft: Boolean(hint.paddingLeft),
    paddingRight: Boolean(hint.paddingRight),
  }));
}

async function hoverAt(document, uri, lineText, word) {
  for (let line = 0; line < document.lineCount; line += 1) {
    const text = document.lineAt(line).text;
    if (!text.includes(lineText)) {
      continue;
    }
    const position = new vscode.Position(line, text.indexOf(word) + 1);
    return hoverText(await vscode.commands.executeCommand("vscode.executeHoverProvider", uri, position));
  }
  return null;
}

async function applyFix(document, uri, code) {
  const diagnostic = vscode.languages
    .getDiagnostics(uri)
    .find((item) => (typeof item.code === "object" ? item.code.value : item.code) === code);
  if (!diagnostic) {
    return { code, title: null, applied: false, removed: false };
  }
  const actions =
    (await vscode.commands.executeCommand(
      "vscode.executeCodeActionProvider",
      uri,
      diagnostic.range,
      vscode.CodeActionKind.QuickFix.value,
    )) || [];
  const action = actions.find((item) => item.edit && (item.diagnostics || []).some((d) => d.code && (typeof d.code === "object" ? d.code.value : d.code) === code))
    || actions.find((item) => item.edit);
  if (!action) {
    return { code, title: null, applied: false, removed: false };
  }
  const applied = await vscode.workspace.applyEdit(action.edit);
  const remaining = await poll(
    () => diagnosticsJson(document, uri).filter((item) => item.code === code).length,
    (count) => count === 0,
  );
  return { code, title: action.title, applied, removed: remaining === 0 };
}

async function probe() {
  const uri = vscode.Uri.file(process.env.STACKEMIC_E2E_DOCUMENT);
  const document = await vscode.workspace.openTextDocument(uri);
  await vscode.window.showTextDocument(document);
  const result = {};
  const stackemic = vscode.extensions.getExtension("stackemic.stackemic");
  result.stackemicActive = Boolean(stackemic && stackemic.isActive);

  const legend = await poll(
    () => vscode.commands.executeCommand("vscode.provideDocumentSemanticTokensLegend", uri),
    (value) => Boolean(value),
  );
  const tokens = await poll(
    () => vscode.commands.executeCommand("vscode.provideDocumentSemanticTokens", uri),
    (value) => Boolean(value && value.data && value.data.length),
  );
  result.semanticTokens = decodeTokens(document, legend, tokens);
  result.inlayHints = await stable(() => hints(document, uri));
  result.diagnostics = await stable(() => diagnosticsJson(document, uri));

  result.hovers = {};
  for (const [lineText, word] of JSON.parse(process.env.STACKEMIC_E2E_HOVERS || "[]")) {
    result.hovers[`${lineText}|${word}`] = await hoverAt(document, uri, lineText, word);
  }

  result.fixes = [];
  for (const code of (process.env.STACKEMIC_E2E_FIX_CODES || "").split(",").filter(Boolean)) {
    result.fixes.push(await applyFix(document, uri, code));
  }
  if (result.fixes.length) {
    result.diagnosticsAfterFixes = await stable(() => diagnosticsJson(document, uri));
    result.textAfterFixes = document.getText();
  }
  return result;
}

exports.activate = async function activate() {
  const output = process.env.STACKEMIC_E2E_RESULT;
  if (!output || !process.env.STACKEMIC_E2E_DOCUMENT) {
    return;
  }
  let result;
  try {
    result = await probe();
  } catch (error) {
    result = { error: error instanceof Error ? error.stack : String(error) };
  }
  fs.writeFileSync(output, JSON.stringify(result, null, 2));
};

exports.deactivate = function deactivate() {};
