// Used by action.yml on pull requests. Saves the Spectra policy and approver
// list of the base branch outside the checkout, because the pull request can
// edit its own copies. Any API error fails the step: no policy, no gate.
'use strict';

const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const FILES = { policy: '.spectra-policy.yml', approvers: '.spectra-approvers.yml' };

function originOf(root) {
  try {
    const all = ['-c', 'safe.directory=*', '-c', 'safe.bareRepository=explicit', '-C', root];
    const args = [...all, 'config', '--get', 'remote.origin.url'];
    return execFileSync('git', args, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
  } catch {
    return '';
  }
}

// The nearest folder that holds a `.git` folder. Git refuses to commit that
// name, so a pull request cannot plant one. It can plant a bare repository, or
// a submodule, whose `.git` is a file, so neither counts.
function repositoryRoot(target, workspace) {
  for (let folder = target; ; folder = path.dirname(folder)) {
    if (fs.lstatSync(path.join(folder, '.git'), { throwIfNoEntry: false })?.isDirectory()) return folder;
    if (folder === workspace || folder === path.dirname(folder)) return workspace;
  }
}

// A pull request can replace a folder with a link to one that has other rules.
function refuseLinks(target, workspace) {
  const inside = path.relative(workspace, target);
  if (inside.startsWith('..') || path.isAbsolute(inside)) return;
  let folder = workspace;
  for (const part of inside.split(path.sep).filter(Boolean)) {
    folder = path.join(folder, part);
    if (fs.lstatSync(folder).isSymbolicLink()) throw new Error(`the path to scan goes through a link: ${folder}`);
  }
}

function isOtherRepository(root, names) {
  const match = /[:/]([^/:]+\/[^/]+?)(?:\.git)?\/?$/.exec(originOf(root));
  return match !== null && !names.includes(match[1].toLowerCase());
}

async function readAt(github, request) {
  try {
    const { data } = await github.rest.repos.getContent({
      ...request, mediaType: { format: 'raw' },
    });
    if (typeof data !== 'string') throw new Error(`${request.path} is not a file on the base branch`);
    return data;
  } catch (error) {
    // getBranch already proved that the token can read the repository.
    if (error.status === 404) return '';
    throw error;
  }
}

function warnWhenChanged(core, target, name, trusted) {
  const local = path.join(target, name);
  // A symlink could point anywhere, so it only counts as a change.
  const isFile = fs.lstatSync(local, { throwIfNoEntry: false })?.isFile();
  const own = isFile ? fs.readFileSync(local, 'utf8') : '';
  if (own !== trusted) {
    core.warning(`This pull request changes ${name}. Spectra uses the base branch copy until it is merged.`);
  }
}

module.exports = async ({ github, context, core, env = process.env }) => {
  if (!fs.existsSync(env.TARGET)) return; // a URL: another repository
  const target = path.resolve(env.TARGET);
  const workspace = path.resolve(env.GITHUB_WORKSPACE);
  refuseLinks(target, workspace);
  const root = repositoryRoot(target, workspace);
  const { base, head } = context.payload.pull_request;
  const names = [`${context.repo.owner}/${context.repo.repo}`, head.repo?.full_name];
  if (isOtherRepository(root, names.filter(Boolean).map((name) => name.toLowerCase()))) {
    core.info('The scanned checkout is another repository, so its own Spectra policy applies');
    return;
  }
  const branch = await github.rest.repos.getBranch({ ...context.repo, branch: base.ref });
  const directory = path.relative(root, target).split(path.sep).join('/');
  const output = fs.mkdtempSync(path.join(env.RUNNER_TEMP, 'spectra-policy-'));
  for (const [key, name] of Object.entries(FILES)) {
    const file = path.posix.join(directory, name);
    const text = await readAt(github, { ...context.repo, path: file, ref: branch.data.commit.sha });
    const saved = path.join(output, name);
    fs.writeFileSync(saved, text);
    core.setOutput(key, saved);
    warnWhenChanged(core, target, name, text);
  }
};
