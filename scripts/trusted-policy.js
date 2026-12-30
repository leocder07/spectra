// Used by action.yml on pull requests. Saves the Spectra policy and approver
// list of the base branch outside the checkout, because the pull request can
// edit its own copies. Any API error fails the step: no policy, no gate.
'use strict';

const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const FILES = { policy: '.spectra-policy.yml', approvers: '.spectra-approvers.yml' };

function git(target, ...args) {
  try {
    const all = ['-c', 'safe.directory=*', '-C', target, ...args];
    return execFileSync('git', all, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
  } catch {
    return null;
  }
}

function isOtherRepository(target, names) {
  const url = git(target, 'config', '--get', 'remote.origin.url');
  const match = /[:/]([^/:]+\/[^/]+?)(?:\.git)?\/?$/.exec(url || '');
  return match !== null && !names.includes(match[1].toLowerCase());
}

function pathInRepository(target, workspace) {
  const prefix = git(target, 'rev-parse', '--show-prefix');
  const relative = path.relative(fs.realpathSync(workspace), fs.realpathSync(target));
  return (prefix === null ? relative : prefix).split(path.sep).filter(Boolean).join('/');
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
  const target = env.TARGET;
  if (!fs.existsSync(target)) return; // a URL: another repository
  const { base, head } = context.payload.pull_request;
  const names = [`${context.repo.owner}/${context.repo.repo}`, head.repo?.full_name];
  if (isOtherRepository(target, names.filter(Boolean).map((name) => name.toLowerCase()))) {
    core.info('The scanned checkout is another repository, so its own Spectra policy applies');
    return;
  }
  const branch = await github.rest.repos.getBranch({ ...context.repo, branch: base.ref });
  const directory = pathInRepository(target, env.GITHUB_WORKSPACE);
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
