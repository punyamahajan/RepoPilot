"""Clone and refresh live remote repositories (GitHub, GitLab, Bitbucket) for analysis.

Clones are shallow, kept under the CodeImpact state directory, and never execute
repository code. An optional access token is passed to Git through environment
configuration for that one command, so it is never written into .git/config.
"""

import base64
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from urllib.parse import urlsplit


HOSTS = {h.strip().lower() for h in os.getenv('CODEIMPACT_GIT_HOSTS', 'github.com,gitlab.com,bitbucket.org').split(',') if h.strip()}
DEPTH = int(os.getenv('CODEIMPACT_CLONE_DEPTH', '50'))
# Bounds so a huge repository or many clones cannot fill the disk.
MAX_CLONE_MB = int(os.getenv('CODEIMPACT_MAX_CLONE_MB', '500'))
MAX_CLONES = int(os.getenv('CODEIMPACT_MAX_CLONES', '10'))
NAME = re.compile(r'[A-Za-z0-9_.-]{1,100}')
BRANCH = re.compile(r'[A-Za-z0-9_./-]{1,160}')


def parse_url(value):
    """Return (clone_url, owner, name, branch) for a repository web or clone URL."""
    value = (value or '').strip()
    if value.startswith('git@'):
        raise ValueError('Use the HTTPS address of the repository (https://github.com/owner/repo).')
    if not re.match(r'^https?://', value):
        value = 'https://' + value
    parts = urlsplit(value)
    host = (parts.hostname or '').lower()
    if parts.scheme != 'https' or host not in HOSTS or parts.username or parts.password or parts.port:
        raise ValueError(f"Only HTTPS repository URLs on {', '.join(sorted(HOSTS))} are supported.")
    segments = [s for s in parts.path.split('/') if s]
    if len(segments) < 2:
        raise ValueError('The URL must include the owner and repository, e.g. https://github.com/owner/repo.')
    owner, name = segments[0], segments[1].removesuffix('.git')
    if not NAME.fullmatch(owner) or not NAME.fullmatch(name) or name in {'.', '..'} or owner in {'.', '..'}:
        raise ValueError('That repository owner or name is not valid.')
    branch = None
    # https://github.com/owner/repo/tree/<branch> (GitLab uses /-/tree/<branch>).
    rest = segments[2:]
    if rest[:1] == ['-']:
        rest = rest[1:]
    if len(rest) >= 2 and rest[0] == 'tree':
        branch = '/'.join(rest[1:])
        if not BRANCH.fullmatch(branch) or '..' in branch or branch.startswith('-'):
            raise ValueError('That branch name is not valid.')
    return f'https://{host}/{owner}/{name}.git', owner, name, branch


def _git(args, cwd=None, token='', host='github.com', timeout=600):
    env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'GIT_ASKPASS': 'echo'}
    if token:
        user = 'x-access-token' if host == 'github.com' else 'oauth2'
        credentials = base64.b64encode(f'{user}:{token}'.encode()).decode()
        env.update({'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'http.extraHeader',
                    'GIT_CONFIG_VALUE_0': f'Authorization: Basic {credentials}'})
    try:
        # Clones live on a bind mount in Docker, so ownership differs from the container user.
        result = subprocess.run(['git', '-c', 'safe.directory=*', *args], cwd=cwd, env=env, capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError:
        raise ValueError('Git is not installed on the CodeImpact server.') from None
    except subprocess.TimeoutExpired:
        raise ValueError('Git timed out while downloading the repository.') from None
    if result.returncode:
        message = result.stderr.decode('utf-8', errors='replace').strip()
        if token:
            message = message.replace(token, '••••')
        if 'could not read Username' in message or 'Authentication failed' in message or 'not found' in message.lower():
            message = 'Repository not found or not accessible. For a private repository, add an access token.'
        raise ValueError(message[-800:] or 'Git command failed.')
    return result.stdout.decode('utf-8', errors='replace').strip()


def sync(url, base_dir, allowed_root, branch=None, token=''):
    """Clone the repository, or fetch the latest commit if it was cloned before."""
    clone_url, owner, name, url_branch = parse_url(url)
    branch = (branch or url_branch or '').strip() or None
    if branch and (not BRANCH.fullmatch(branch) or '..' in branch or branch.startswith('-')):
        raise ValueError('That branch name is not valid.')
    host = urlsplit(clone_url).hostname
    base_dir = Path(base_dir).resolve()
    target = (base_dir / f'{host.split(".")[0]}__{owner}__{name}').resolve()
    if not target.is_relative_to(base_dir):
        raise ValueError('Invalid repository location.')
    if (target / '.git').is_dir():
        ref = branch or _git(['rev-parse', '--abbrev-ref', 'HEAD'], cwd=target)
        _git(['fetch', '--depth', str(DEPTH), '--no-tags', 'origin', f'+{ref}:refs/remotes/origin/{ref}'],
             cwd=target, token=token, host=host)
        _git(['checkout', '-q', '-B', ref, f'refs/remotes/origin/{ref}'], cwd=target)
        _git(['reset', '-q', '--hard', f'refs/remotes/origin/{ref}'], cwd=target)
        action = 'updated'
    else:
        if target.exists():
            _force_remove(target)
        base_dir.mkdir(parents=True, exist_ok=True)
        if len([p for p in base_dir.iterdir() if (p / '.git').is_dir()]) >= MAX_CLONES:
            raise ValueError(f'{MAX_CLONES} repositories are already cloned. Remove one from the list first.')
        args = ['clone', '--depth', str(DEPTH), '--no-tags', '--single-branch']
        if branch:
            args += ['--branch', branch]
        try:
            _git([*args, '--', clone_url, str(target)], token=token, host=host)
        except ValueError:
            if target.exists():
                _force_remove(target)
            raise
        action = 'cloned'
    size_mb = _size(target) / 1_000_000
    if size_mb > MAX_CLONE_MB:
        _force_remove(target)
        raise ValueError(f'The repository is {size_mb:.0f} MB, above the {MAX_CLONE_MB} MB limit '
                         '(set CODEIMPACT_MAX_CLONE_MB to raise it). It was not kept.')
    head = _git(['rev-parse', 'HEAD'], cwd=target)
    current = _git(['rev-parse', '--abbrev-ref', 'HEAD'], cwd=target)
    subject = _git(['log', '-1', '--format=%s'], cwd=target)
    return {'repository': target.relative_to(Path(allowed_root).resolve()).as_posix(),
            'url': f'https://{host}/{owner}/{name}', 'branch': current, 'head': head, 'commit_subject': subject,
            'action': action}


def _size(path):
    total = 0
    for directory, _, names in os.walk(path):
        for name in names:
            try:
                total += os.lstat(os.path.join(directory, name)).st_size
            except OSError:
                pass
    return total


def _force_remove(path):
    # Git marks pack files read-only, which stops a plain rmtree on Windows.
    def retry(function, target, _):
        os.chmod(target, stat.S_IWRITE)
        function(target)
    shutil.rmtree(path, onerror=retry)


def remove(repository, base_dir, allowed_root):
    """Delete one cloned repository. Only direct children of the clone folder can be removed."""
    base_dir = Path(base_dir).resolve()
    target = (Path(allowed_root).resolve() / str(repository or '')).resolve()
    if target.parent != base_dir or not (target / '.git').is_dir():
        raise ValueError('That is not a cloned repository.')
    _force_remove(target)
    return {'removed': target.relative_to(Path(allowed_root).resolve()).as_posix()}


def cloned(base_dir, allowed_root):
    """List repositories already cloned into the state directory."""
    base_dir = Path(base_dir)
    result = []
    if not base_dir.is_dir():
        return result
    for path in sorted(base_dir.iterdir()):
        if not (path / '.git').is_dir():
            continue
        try:
            url = _git(['remote', 'get-url', 'origin'], cwd=path).removesuffix('.git')
            branch = _git(['rev-parse', '--abbrev-ref', 'HEAD'], cwd=path)
            head = _git(['rev-parse', '--short', 'HEAD'], cwd=path)
        except ValueError:
            continue
        result.append({'repository': path.resolve().relative_to(Path(allowed_root).resolve()).as_posix(),
                       'url': url, 'branch': branch, 'head': head})
    return result


def branches(url, token=''):
    """List a remote repository's branches (default branch first) without cloning it."""
    clone_url, _, _, url_branch = parse_url(url)
    host = urlsplit(clone_url).hostname
    output = _git(['ls-remote', '--symref', '--', clone_url, 'HEAD', 'refs/heads/*'],
                  token=token, host=host, timeout=60)
    default, names = None, []
    for line in output.splitlines():
        if line.startswith('ref: refs/heads/') and line.endswith('\tHEAD'):
            default = line[len('ref: refs/heads/'):-len('\tHEAD')]
        elif '\trefs/heads/' in line:
            name = line.split('\trefs/heads/', 1)[1]
            if BRANCH.fullmatch(name):
                names.append(name)
    names = sorted(set(names), key=lambda n: (n != default, n.lower()))
    return {'default': default, 'branches': names, 'selected': url_branch or default}
