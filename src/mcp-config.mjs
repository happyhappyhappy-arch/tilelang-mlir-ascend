import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { normalizeEol, normalizeScope, resolveHost } from './hosts.mjs';

function resolveRootDir(dirPath, label) {
  if (!dirPath || typeof dirPath !== 'string') throw new Error(`${label} is required`);
  const expanded = dirPath.startsWith('~/') || dirPath === '~'
    ? path.join(os.homedir(), dirPath.slice(1))
    : dirPath;
  const resolved = path.resolve(expanded);
  if (!fs.existsSync(resolved)) throw new Error(`${label} does not exist: ${resolved}`);
  const real = fs.realpathSync(resolved);
  if (!fs.statSync(real).isDirectory()) throw new Error(`${label} must be an existing directory: ${real}`);
  return real;
}

function resolveBaseRoot({ scope = 'local', workspace = '.', homeDir = os.homedir() }) {
  return normalizeScope(scope) === 'global'
    ? resolveRootDir(homeDir, 'home directory')
    : resolveRootDir(workspace, 'target directory');
}

function defaultAtomicWrite(filePath, data) {
  const buf = Buffer.isBuffer(data) ? data : Buffer.from(data, 'utf8');
  const dir = path.dirname(filePath);
  fs.mkdirSync(dir, { recursive: true });
  const tempPath = path.join(dir, `.pending-${process.pid}-${crypto.randomBytes(6).toString('hex')}`);
  let fd = null;
  try {
    fd = fs.openSync(tempPath, 'wx');
    let offset = 0;
    while (offset < buf.length) {
      offset += fs.writeSync(fd, buf, offset, buf.length - offset);
    }
    fs.fsyncSync(fd);
    fs.closeSync(fd);
    fd = null;
    fs.renameSync(tempPath, filePath);
  } finally {
    if (fd !== null) {
      try { fs.closeSync(fd); } catch { /* ignore */ }
    }
    if (fs.existsSync(tempPath)) {
      try { fs.unlinkSync(tempPath); } catch { /* ignore */ }
    }
  }
}

export const MCP_SERVER_NAME = 'tilelang-harness';
export const MCP_START_MARKER = '# tilelang-harness-mcp:start';
export const MCP_END_MARKER = '# tilelang-harness-mcp:end';

export function buildMcpServerEntry() {
  return { command: 'tilelang-harness', args: ['mcp'] };
}

export function resolveMcpConfigTarget(hostOrId = 'agent', scope = 'local') {
  const resolvedScope = normalizeScope(scope);
  const host = typeof hostOrId === 'string' ? resolveHost(hostOrId) : hostOrId;
  const entry = buildMcpServerEntry();

  if (host.id === 'codex') {
    const relativePath = '.codex/config.toml';
    const displayPath = resolvedScope === 'global' ? `~/${relativePath}` : relativePath;
    return {
      host: host.id,
      label: host.label,
      scope: resolvedScope,
      format: 'toml',
      relative_path: relativePath,
      config_path: displayPath,
      server_name: MCP_SERVER_NAME,
      entry,
      delete_if_empty: resolvedScope === 'local',
      snippet: `${MCP_START_MARKER}\n[mcp_servers.${MCP_SERVER_NAME}]\ncommand = ${JSON.stringify(entry.command)}\nargs = ${JSON.stringify(entry.args)}\n${MCP_END_MARKER}\n`,
    };
  }

  if (host.id === 'claude-code') {
    const relativePath = resolvedScope === 'global' ? '.claude.json' : '.mcp.json';
    const displayPath = resolvedScope === 'global' ? `~/${relativePath}` : relativePath;
    return {
      host: host.id,
      label: host.label,
      scope: resolvedScope,
      format: 'json',
      relative_path: relativePath,
      config_path: displayPath,
      cli_command: 'claude mcp add tilelang-harness -- tilelang-harness mcp',
      server_name: MCP_SERVER_NAME,
      entry,
      delete_if_empty: resolvedScope === 'local',
      snippet: `${JSON.stringify({ mcpServers: { [MCP_SERVER_NAME]: entry } }, null, 2)}\n`,
    };
  }

  if (host.id === 'antigravity') {
    const relativePath = resolvedScope === 'global'
      ? '.gemini/config/mcp_config.json'
      : '.mcp.json';
    const displayPath = resolvedScope === 'global' ? `~/${relativePath}` : relativePath;
    return {
      host: host.id,
      label: host.label,
      scope: resolvedScope,
      format: 'json',
      relative_path: relativePath,
      config_path: displayPath,
      server_name: MCP_SERVER_NAME,
      entry,
      delete_if_empty: resolvedScope === 'local',
      snippet: `${JSON.stringify({ mcpServers: { [MCP_SERVER_NAME]: entry } }, null, 2)}\n`,
    };
  }

  if (host.id === 'deepseek-harness') {
    const relativePath = '.dsh/cordis.patch.yml';
    const displayPath = resolvedScope === 'global' ? `~/${relativePath}` : relativePath;
    const argsYaml = entry.args.map((arg) => `          - ${arg}`).join('\n');
    return {
      host: host.id,
      label: host.label,
      scope: resolvedScope,
      format: 'yaml',
      relative_path: relativePath,
      config_path: displayPath,
      server_name: MCP_SERVER_NAME,
      entry,
      delete_if_empty: resolvedScope === 'local',
      snippet: [
        MCP_START_MARKER,
        '- insert:',
        `    - id: ${MCP_SERVER_NAME}-mcp`,
        '      name: "@deepseek-ai/dsh-mcp-client"',
        '      config:',
        `        serverName: ${MCP_SERVER_NAME}`,
        '        transport: stdio',
        `        command: ${entry.command}`,
        '        args:',
        argsYaml,
        '        toolLoading: eager',
        MCP_END_MARKER,
        '',
      ].join('\n'),
    };
  }

  const relativePath = resolvedScope === 'global' ? '.agents/mcp_config.json' : '.mcp.json';
  const displayPath = resolvedScope === 'global' ? `~/${relativePath}` : relativePath;
  return {
    host: host.id,
    label: host.label,
    scope: resolvedScope,
    format: 'json',
    relative_path: relativePath,
    config_path: displayPath,
    server_name: MCP_SERVER_NAME,
    entry,
    delete_if_empty: resolvedScope === 'local',
    snippet: `${JSON.stringify({ mcpServers: { [MCP_SERVER_NAME]: entry } }, null, 2)}\n`,
  };
}

function lstatIfExists(targetPath) {
  try {
    return fs.lstatSync(targetPath);
  } catch (err) {
    if (err && err.code === 'ENOENT') return null;
    throw err;
  }
}

function assertNoSymlinkPath(baseRoot, relativePosix) {
  let current = baseRoot;
  for (const part of relativePosix.split('/').filter(Boolean)) {
    current = path.join(current, part);
    const stat = lstatIfExists(current);
    if (stat && stat.isSymbolicLink()) {
      throw new Error(`refusing to modify symlinked MCP config path: ${current}`);
    }
  }
}

function sameEntry(actual, expected) {
  if (!actual || typeof actual !== 'object' || Array.isArray(actual)) return false;
  if (actual.command !== expected.command) return false;
  if (!Array.isArray(actual.args) || actual.args.length !== expected.args.length) return false;
  return actual.args.every((val, idx) => val === expected.args[idx]);
}

function countOccurrences(haystack, needle) {
  let count = 0;
  let pos = 0;
  while (true) {
    const idx = haystack.indexOf(needle, pos);
    if (idx === -1) break;
    count += 1;
    pos = idx + needle.length;
  }
  return count;
}

function extractManagedBlock(text, formatLabel) {
  const starts = countOccurrences(text, MCP_START_MARKER);
  const ends = countOccurrences(text, MCP_END_MARKER);
  if (starts === 0 && ends === 0) return null;
  if (starts !== 1 || ends !== 1) {
    throw new Error(`ambiguous tilelang-harness MCP block in ${formatLabel} config; file preserved`);
  }
  const startIdx = text.indexOf(MCP_START_MARKER);
  const endIdx = text.indexOf(MCP_END_MARKER);
  if (startIdx > endIdx) {
    throw new Error(`malformed tilelang-harness MCP block in ${formatLabel} config; file preserved`);
  }
  return {
    startIdx,
    endIdx: endIdx + MCP_END_MARKER.length,
    normalized: `${normalizeEol(text.slice(startIdx, endIdx + MCP_END_MARKER.length)).trim()}\n`,
  };
}

function hasUnmanagedCodexSection(text) {
  return /^\s*\[mcp_servers\.(?:"tilelang-harness"|'tilelang-harness'|tilelang-harness)\s*\]\s*(?:#.*)?$/m.test(text);
}

function hasUnmanagedDshEntry(text) {
  return /^\s*serverName:\s*(?:"tilelang-harness"|'tilelang-harness'|tilelang-harness)\s*(?:#.*)?$/m.test(text)
    || /^\s*-?\s*id:\s*(?:"tilelang-harness-mcp"|'tilelang-harness-mcp'|tilelang-harness-mcp)\s*(?:#.*)?$/m.test(text);
}

function isBlockFormat(format) {
  return format === 'toml' || format === 'yaml';
}

function hasUnmanagedBlockEntry(format, text) {
  return format === 'yaml' ? hasUnmanagedDshEntry(text) : hasUnmanagedCodexSection(text);
}

function stripManagedBlock(text, block) {
  const before = text.slice(0, block.startIdx).replace(/[ \t]*(\r?\n){1,2}$/, '');
  const after = text.slice(block.endIdx).replace(/^(\r?\n){1,2}/, '');
  if (!before.trim() && !after.trim()) return null;
  const eol = text.includes('\r\n') ? '\r\n' : '\n';
  if (!before.trim()) return after.replace(/^(\r?\n)+/, '');
  if (!after.trim()) return `${before}${eol}`;
  return `${before}${eol}${eol}${after}`;
}

function matchEol(blockText, referenceText) {
  return referenceText.includes('\r\n')
    ? normalizeEol(blockText).replace(/\n/g, '\r\n')
    : normalizeEol(blockText);
}

function parseJsonObject(filePath) {
  const raw = fs.readFileSync(filePath, 'utf8');
  if (!raw.trim()) return {};
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch (err) {
    throw new Error(`invalid JSON in MCP config ${filePath}: ${err.message}`);
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error(`MCP config root must be a JSON object: ${filePath}`);
  }
  return parsed;
}

export function inspectMcpConfig({
  workspace = '.',
  scope = 'local',
  homeDir = os.homedir(),
  host = 'agent',
}) {
  const spec = resolveMcpConfigTarget(host, scope);
  const root = resolveBaseRoot({ scope: spec.scope, workspace, homeDir });
  const filePath = path.join(root, ...spec.relative_path.split('/'));

  if (!fs.existsSync(filePath)) {
    return {
      host: spec.host,
      scope: spec.scope,
      format: spec.format,
      config_file: filePath,
      server_name: spec.server_name,
      status: 'missing',
      ok: false,
    };
  }

  try {
    if (isBlockFormat(spec.format)) {
      const text = fs.readFileSync(filePath, 'utf8');
      const block = extractManagedBlock(text, spec.format.toUpperCase());
      if (block) {
        const matches = block.normalized === spec.snippet;
        return {
          host: spec.host,
          scope: spec.scope,
          format: spec.format,
          config_file: filePath,
          server_name: spec.server_name,
          status: matches ? 'configured' : 'conflict',
          ok: matches,
        };
      }
      const unmanaged = hasUnmanagedBlockEntry(spec.format, text);
      return {
        host: spec.host,
        scope: spec.scope,
        format: spec.format,
        config_file: filePath,
        server_name: spec.server_name,
        status: unmanaged ? 'unmanaged' : 'missing',
        ok: unmanaged,
      };
    }

    const parsed = parseJsonObject(filePath);
    const servers = parsed.mcpServers;
    if (!servers || typeof servers !== 'object' || Array.isArray(servers) || !(spec.server_name in servers)) {
      return {
        host: spec.host,
        scope: spec.scope,
        format: spec.format,
        config_file: filePath,
        server_name: spec.server_name,
        status: 'missing',
        ok: false,
      };
    }
    const matches = sameEntry(servers[spec.server_name], spec.entry);
    return {
      host: spec.host,
      scope: spec.scope,
      format: spec.format,
      config_file: filePath,
      server_name: spec.server_name,
      status: matches ? 'configured' : 'conflict',
      ok: matches,
    };
  } catch (err) {
    return {
      host: spec.host,
      scope: spec.scope,
      format: spec.format,
      config_file: filePath,
      server_name: spec.server_name,
      status: 'corrupted',
      ok: false,
      error: err.message,
    };
  }
}

export function installMcpConfig({
  workspace = '.',
  scope = 'local',
  homeDir = os.homedir(),
  host = 'agent',
  checkOnly = false,
  force = false,
  atomicWriter = defaultAtomicWrite,
}) {
  const spec = resolveMcpConfigTarget(host, scope);
  const root = resolveBaseRoot({ scope: spec.scope, workspace, homeDir });
  assertNoSymlinkPath(root, spec.relative_path);
  const filePath = path.join(root, ...spec.relative_path.split('/'));
  const exists = fs.existsSync(filePath);

  if (isBlockFormat(spec.format)) {
    const existingText = exists ? fs.readFileSync(filePath, 'utf8') : '';
    const block = extractManagedBlock(existingText, spec.format.toUpperCase());
    let nextText;
    let status;

    if (block) {
      if (block.normalized === spec.snippet) {
        status = 'already_configured';
        nextText = null;
      } else if (!force) {
        throw new Error(
          `existing tilelang-harness MCP block differs in ${filePath}; pass --force to replace`,
        );
      } else {
        const rendered = matchEol(spec.snippet.trimEnd(), existingText);
        nextText = existingText.slice(0, block.startIdx) + rendered + existingText.slice(block.endIdx);
        status = checkOnly ? 'ready' : 'updated';
      }
    } else {
      if (hasUnmanagedBlockEntry(spec.format, existingText)) {
        throw new Error(
          `unmanaged "${spec.server_name}" MCP entry already exists in ${filePath}; edit manually to avoid clobbering user config`,
        );
      }
      const eol = existingText.includes('\r\n') ? '\r\n' : '\n';
      const rendered = matchEol(spec.snippet.trimEnd(), existingText);
      const separator = existingText
        ? (existingText.endsWith('\n') ? eol : `${eol}${eol}`)
        : '';
      nextText = `${existingText}${separator}${rendered}${eol}`;
      status = checkOnly ? 'ready' : 'configured';
    }

    if (!checkOnly && nextText !== null) {
      atomicWriter(filePath, Buffer.from(nextText, 'utf8'));
    }
    return {
      status,
      host: spec.host,
      label: spec.label,
      scope: spec.scope,
      format: spec.format,
      config_file: filePath,
      server_name: spec.server_name,
      entry: spec.entry,
    };
  }

  // JSON config merge (preserves all other top-level keys and other mcpServers entries).
  const parsed = exists ? parseJsonObject(filePath) : {};
  if (parsed.mcpServers !== undefined && (typeof parsed.mcpServers !== 'object' || parsed.mcpServers === null || Array.isArray(parsed.mcpServers))) {
    throw new Error(`expected "mcpServers" to be a JSON object in ${filePath}`);
  }
  const servers = parsed.mcpServers ? { ...parsed.mcpServers } : {};
  const existingEntry = servers[spec.server_name];
  let status;
  let shouldWrite = false;

  if (existingEntry !== undefined) {
    if (sameEntry(existingEntry, spec.entry)) {
      status = 'already_configured';
    } else if (!force) {
      throw new Error(
        `existing MCP server "${spec.server_name}" differs in ${filePath}; pass --force to replace`,
      );
    } else {
      servers[spec.server_name] = spec.entry;
      shouldWrite = true;
      status = checkOnly ? 'ready' : 'updated';
    }
  } else {
    servers[spec.server_name] = spec.entry;
    shouldWrite = true;
    status = checkOnly ? 'ready' : 'configured';
  }

  if (!checkOnly && shouldWrite) {
    const nextObj = { ...parsed, mcpServers: servers };
    atomicWriter(filePath, Buffer.from(`${JSON.stringify(nextObj, null, 2)}\n`, 'utf8'));
  }

  return {
    status,
    host: spec.host,
    label: spec.label,
    scope: spec.scope,
    format: spec.format,
    config_file: filePath,
    server_name: spec.server_name,
    entry: spec.entry,
  };
}

export function uninstallMcpConfig({
  workspace = '.',
  scope = 'local',
  homeDir = os.homedir(),
  host = 'agent',
  dryRun = false,
  force = false,
  atomicWriter = defaultAtomicWrite,
}) {
  const spec = resolveMcpConfigTarget(host, scope);
  const root = resolveBaseRoot({ scope: spec.scope, workspace, homeDir });
  assertNoSymlinkPath(root, spec.relative_path);
  const filePath = path.join(root, ...spec.relative_path.split('/'));

  if (!fs.existsSync(filePath)) {
    return {
      status: dryRun ? 'dry_run' : 'unchanged',
      action: 'unchanged',
      host: spec.host,
      scope: spec.scope,
      config_file: filePath,
      server_name: spec.server_name,
    };
  }

  if (isBlockFormat(spec.format)) {
    const existingText = fs.readFileSync(filePath, 'utf8');
    const block = extractManagedBlock(existingText, spec.format.toUpperCase());
    if (!block) {
      return {
        status: dryRun ? 'dry_run' : 'unchanged',
        action: 'unchanged',
        host: spec.host,
        scope: spec.scope,
        config_file: filePath,
        server_name: spec.server_name,
      };
    }
    if (block.normalized !== spec.snippet && !force) {
      throw new Error(
        `user-modified tilelang-harness MCP block in ${filePath} refuses uninstall (pass --force to override)`,
      );
    }
    const nextText = stripManagedBlock(existingText, block);
    const action = nextText === null && spec.delete_if_empty ? 'delete' : 'remove_entry';
    if (!dryRun) {
      if (action === 'delete') {
        fs.unlinkSync(filePath);
      } else {
        atomicWriter(filePath, Buffer.from(nextText ?? '', 'utf8'));
      }
    }
    return {
      status: dryRun ? 'dry_run' : 'uninstalled',
      action,
      host: spec.host,
      scope: spec.scope,
      config_file: filePath,
      server_name: spec.server_name,
    };
  }

  const parsed = parseJsonObject(filePath);
  const servers = parsed.mcpServers;
  if (!servers || typeof servers !== 'object' || Array.isArray(servers) || !(spec.server_name in servers)) {
    return {
      status: dryRun ? 'dry_run' : 'unchanged',
      action: 'unchanged',
      host: spec.host,
      scope: spec.scope,
      config_file: filePath,
      server_name: spec.server_name,
    };
  }
  if (!sameEntry(servers[spec.server_name], spec.entry) && !force) {
    throw new Error(
      `user-modified MCP server "${spec.server_name}" in ${filePath} refuses uninstall (pass --force to override)`,
    );
  }
  const nextServers = { ...servers };
  delete nextServers[spec.server_name];
  const nextObj = { ...parsed };
  if (Object.keys(nextServers).length === 0) {
    delete nextObj.mcpServers;
  } else {
    nextObj.mcpServers = nextServers;
  }
  const isEmpty = Object.keys(nextObj).length === 0;
  const action = isEmpty && spec.delete_if_empty ? 'delete' : 'remove_entry';
  if (!dryRun) {
    if (action === 'delete') {
      fs.unlinkSync(filePath);
    } else {
      atomicWriter(filePath, Buffer.from(`${JSON.stringify(nextObj, null, 2)}\n`, 'utf8'));
    }
  }
  return {
    status: dryRun ? 'dry_run' : 'uninstalled',
    action,
    host: spec.host,
    scope: spec.scope,
    config_file: filePath,
    server_name: spec.server_name,
  };
}
