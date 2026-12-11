// Smoke leg 16zzn (scripts/internal/vscode-leg.sh): what a person's Copilot Chat does with Council's MCP
// server, without a sign-in — VS Code's own MCP client starts every configured server, and the tool
// Council registers is invoked through the language-model tool API. Each step is a line in DRIVER_LOG;
// the window quits at the end so `code --wait` returns.
const vscode = require('vscode');
const fs = require('fs');

const LOG = process.env.DRIVER_LOG;
const TOOL = process.env.DRIVER_TOOL || 'list_projects';
const log = (line) => fs.appendFileSync(LOG, `${line}\n`);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function call(name) {
  const cancel = new vscode.CancellationTokenSource();
  const timer = setTimeout(() => cancel.cancel(), 60000);
  try {
    const result = await vscode.lm.invokeTool(name, { input: {}, toolInvocationToken: undefined }, cancel.token);
    log(`result ${JSON.stringify(result.content.map((part) => part.value))}`);
  } catch (error) {
    log(`call failed ${error}`);
  } finally {
    clearTimeout(timer);
  }
}

// The servers of mcp.json are discovered after activation: until then `startServer('*')` starts nothing,
// so it is asked again until Council's tool is listed, for at most 30 s.
async function councilTools() {
  for (let attempt = 0; attempt < 30; attempt += 1) {
    await vscode.commands.executeCommand('workbench.mcp.startServer', '*', { autoTrustChanges: true, waitForLiveTools: true });
    const tools = vscode.lm.tools.filter((tool) => tool.name.endsWith(`_${TOOL}`)).map((tool) => tool.name);
    if (tools.length) {
      return tools;
    }
    await sleep(1000);
  }
  return [];
}

exports.activate = async () => {
  try {
    log(`folders ${JSON.stringify((vscode.workspace.workspaceFolders || []).map((f) => f.uri.fsPath))}`);
    const tools = await councilTools();
    log(`tools ${JSON.stringify(tools)}`);
    if (tools.length) {
      await call(tools[0]);
    }
  } catch (error) {
    log(`driver failed ${error && error.stack}`);
  }
  await sleep(500);
  log('quit');
  await vscode.commands.executeCommand('workbench.action.quit');
};
