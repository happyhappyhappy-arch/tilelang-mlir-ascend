import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const PACKAGE_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

export const DEFAULT_TARGET = 'cpu';

export const CORE_SKILL_NAMES = Object.freeze([
  'tilelang-optimize',
  'tilelang-distill',
]);

export const AUTOPILOT_SKILL_NAMES = Object.freeze([
  'harness-new-project',
  'harness-onboard',
  'harness-resume',
  'harness-prepare-environment',
  'harness-establish-baseline',
  'harness-port-baseline',
  'harness-analysis',
  'harness-develop',
  'harness-status',
  'harness-next',
  'harness-automatic',
  'harness-archive-project',
  'harness-restore-project',
]);

export const TARGET_SKILL_MAP = Object.freeze({
  cpu: Object.freeze([]),
  ascend: Object.freeze([
    'ascend-roofline',
    'ascend950-simulation',
    'ascend950-device-profiling',
    'tilelang-ascend-generation',
    'tilelang-ascend-knowledge',
  ]),
});

export const ALL_SKILL_NAMES = Object.freeze([
  ...CORE_SKILL_NAMES,
  ...TARGET_SKILL_MAP.ascend,
  ...AUTOPILOT_SKILL_NAMES,
]);

function hasBundledSkills(assetsRoot, names) {
  if (!assetsRoot || !names || names.length === 0) {
    return false;
  }
  const skillsRoot = path.join(assetsRoot, 'skills');
  return names.some((name) => fs.existsSync(path.join(skillsRoot, name, 'SKILL.md')));
}

export function discoverTargets({
  packageRoot = PACKAGE_ROOT,
  assetsRoot = path.join(packageRoot, 'assets'),
} = {}) {
  const byName = new Map();
  const targetsDir = path.join(packageRoot, 'targets');

  if (fs.existsSync(targetsDir) && fs.statSync(targetsDir).isDirectory()) {
    const entries = fs.readdirSync(targetsDir, { withFileTypes: true })
      .filter((entry) => entry.isDirectory() && !entry.name.startsWith('_'))
      .sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));

    for (const entry of entries) {
      const manifestPath = path.join(targetsDir, entry.name, 'target.json');
      if (!fs.existsSync(manifestPath)) {
        continue;
      }
      const raw = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
      if (!raw || typeof raw.name !== 'string' || !raw.name.trim()) {
        continue;
      }
      const name = raw.name.trim().toLowerCase();
      const status = raw.status === 'active' ? 'active' : 'placeholder';
      byName.set(name, {
        name,
        display_name: typeof raw.display_name === 'string' && raw.display_name.trim()
          ? raw.display_name.trim()
          : name,
        status,
        capabilities: Array.isArray(raw.capabilities) ? [...raw.capabilities] : [],
        description: typeof raw.description === 'string' ? raw.description : '',
        skills: [...(TARGET_SKILL_MAP[name] || [])],
      });
    }
  }

  // Graceful fallback when Ascend target pack manifest is not yet present alongside legacy Ascend skills.
  if (!byName.has('ascend') && hasBundledSkills(assetsRoot, TARGET_SKILL_MAP.ascend)) {
    byName.set('ascend', {
      name: 'ascend',
      display_name: 'Ascend NPU',
      status: 'active',
      capabilities: ['measure', 'profile', 'roofline', 'verify', 'knowledge'],
      description: 'Huawei Ascend NPU backend (bundled Ascend skill pack)',
      skills: [...TARGET_SKILL_MAP.ascend],
    });
  }

  // Ensure cpu reference target is always known even in minimal fixture layouts.
  if (!byName.has('cpu')) {
    byName.set('cpu', {
      name: 'cpu',
      display_name: 'CPU Reference Target',
      status: 'active',
      capabilities: ['measure', 'profile', 'roofline', 'verify'],
      description: 'Reference CPU target with zero vendor dependencies',
      skills: [],
    });
  }

  return [...byName.values()].sort((a, b) => {
    if (a.status !== b.status) {
      return a.status === 'active' ? -1 : 1;
    }
    if (a.name === 'cpu' && b.name !== 'cpu') return -1;
    if (b.name === 'cpu' && a.name !== 'cpu') return 1;
    return a.name < b.name ? -1 : a.name > b.name ? 1 : 0;
  });
}

export function parseTargetList(
  values,
  { packageRoot = PACKAGE_ROOT, assetsRoot = path.join(packageRoot, 'assets') } = {},
) {
  const discovered = discoverTargets({ packageRoot, assetsRoot });
  const byName = new Map(discovered.map((t) => [t.name, t]));
  const activeNames = discovered.filter((t) => t.status === 'active').map((t) => t.name);
  const placeholderNames = discovered.filter((t) => t.status === 'placeholder').map((t) => t.name);

  const tokens = [];
  const rawValues = Array.isArray(values) ? values : (values ? [values] : []);
  for (const value of rawValues) {
    for (const part of String(value).split(',')) {
      const trimmed = part.trim().toLowerCase();
      if (trimmed) tokens.push(trimmed);
    }
  }
  const requested = tokens.length === 0 ? [DEFAULT_TARGET] : [...new Set(tokens)];

  for (const name of requested) {
    const info = byName.get(name);
    if (!info) {
      const placeholderHint = placeholderNames.length > 0
        ? `; placeholders: ${placeholderNames.join(', ')}`
        : '';
      throw new Error(
        `unknown target "${name}" (active targets: ${activeNames.join(', ')}${placeholderHint})`,
      );
    }
    if (info.status === 'placeholder') {
      throw new Error(
        `target "${info.name}" (${info.display_name}) is a placeholder with no active adapter yet. `
        + `Active targets: ${activeNames.join(', ')}. `
        + 'See docs/adding-a-target.md to contribute a target pack.',
      );
    }
  }

  return requested;
}

export function resolveSkillNames({
  targets = [DEFAULT_TARGET],
  withAutopilot = false,
  packageRoot = PACKAGE_ROOT,
  assetsRoot = path.join(packageRoot, 'assets'),
} = {}) {
  const resolvedTargets = parseTargetList(targets, { packageRoot, assetsRoot });
  const skillsRoot = path.join(assetsRoot, 'skills');
  const selected = [];
  const seen = new Set();
  const add = (name) => {
    if (!seen.has(name)) {
      seen.add(name);
      selected.push(name);
    }
  };

  for (const name of CORE_SKILL_NAMES) {
    add(name);
  }
  for (const target of resolvedTargets) {
    for (const name of TARGET_SKILL_MAP[target] || []) {
      if (fs.existsSync(path.join(skillsRoot, name, 'SKILL.md'))) {
        add(name);
      }
    }
  }
  if (withAutopilot) {
    for (const name of AUTOPILOT_SKILL_NAMES) {
      add(name);
    }
  }

  return {
    targets: resolvedTargets,
    withAutopilot: Boolean(withAutopilot),
    skillNames: selected,
  };
}

export function inferSelectionFromManifest(manifestData) {
  if (manifestData && Array.isArray(manifestData.targets) && manifestData.targets.length > 0) {
    return {
      targets: manifestData.targets,
      withAutopilot: Boolean(manifestData.with_autopilot),
    };
  }
  const filePaths = manifestData && manifestData.files ? Object.keys(manifestData.files) : [];
  const hasAutopilot = filePaths.some((p) => p.includes('/harness-'));
  const hasAscend = filePaths.some(
    (p) => p.includes('/ascend') || p.includes('/tilelang-ascend-'),
  );
  return {
    targets: hasAscend ? ['ascend'] : [DEFAULT_TARGET],
    withAutopilot: hasAutopilot,
  };
}
