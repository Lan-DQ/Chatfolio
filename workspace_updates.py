"""Version information shared by the desktop app and release tooling."""
import json
import re
from urllib.parse import urlsplit

APP_VERSION = '4.1.11'
REPOSITORY = 'Lan-DQ/Chatfolio'
RELEASES_URL = f'https://github.com/{REPOSITORY}/releases'
LATEST_RELEASE_API = f'https://api.github.com/repos/{REPOSITORY}/releases/latest'
UPDATE_MIRROR_BASE = 'https://lovewutul.cn/chatfolio/releases'
MIRROR_RELEASE_API = UPDATE_MIRROR_BASE + '/latest.json'
_VERSION = re.compile(r'v?(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})')


def version_number(tag):
    match = _VERSION.fullmatch(tag) if isinstance(tag, str) else None
    if match is None:
        raise ValueError('发布标签须采用 v主版本.次版本.补丁版本 格式。')
    return tuple(int(part) for part in match.groups())


def release_update(payload, current=APP_VERSION):
    """Return the newer stable release tag, or None for the same/earlier release."""
    release = json.loads(payload)
    if not isinstance(release, dict):
        raise ValueError('GitHub 返回的版本信息无效。')
    if release.get('draft') or release.get('prerelease'):
        return None
    return newer_release(release.get('tag_name'), current)


def newer_release(tag, current=APP_VERSION):
    return tag if version_number(tag) > version_number(current) else None


def mirror_manifest(payload):
    release = json.loads(payload)
    if (not isinstance(release, dict) or release.get('repository') != REPOSITORY
            or release.get('draft') or release.get('prerelease')):
        raise ValueError('备用服务器没有当前发布仓库的正式版本。')
    version_number(release.get('tag_name'))
    return release


def release_tag_from_redirect(address):
    target = urlsplit(address)
    prefix = f'/{REPOSITORY}/releases/tag/'
    if target.scheme != 'https' or target.netloc != 'github.com' or not target.path.startswith(prefix):
        raise ValueError('GitHub 返回的发布地址无效。')
    tag = target.path.removeprefix(prefix)
    version_number(tag)
    return tag
