"""CPA plugin update patrol and safe one-click upgrade with sha256 verification and auto-rollback."""
from __future__ import annotations

import fcntl
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import backend

KNOWN_PLUGIN_REPOS = {
    'aistudio2api': 'jianli9158/cpa-plugin-aistudio2api',
    'cpa-quota-estimator': 'Autsunset/cpa-quota-estimator',
    'cpa-workbuddy': 'ygq-future/cpa-workbuddy',
}
KNOWN_PLUGIN_NAMES = {
    'aistudio2api': 'AI Studio 2 API',
    'cpa-quota-estimator': 'CPA Quota Estimator',
    'cpa-workbuddy': 'CPA WorkBuddy',
}
SEMVER_RE = re.compile(r'^v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$')
FILE_VER_RE = re.compile(r'-v?(\d+\.\d+\.\d+)\.(?:dylib|so|dll)$')
LOG_REG_RE = re.compile(r'plugin registered\s+plugin_id=([A-Za-z0-9_.-]+).*?\bversion=v?([0-9]+\.[0-9]+\.[0-9]+)')
LOG_TS_RE = re.compile(r'^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]')
DEMOAPP_DEFAULT_SERVER = 'https://alife.example.org'
DEMOAPP_KEY_FILES = ()
MACHO_MAGICS = (
    b'\xcf\xfa\xed\xfe', b'\xfe\xed\xfa\xcf', b'\xce\xfa\xed\xfe', b'\xfe\xed\xfa\xce',
    b'\xca\xfe\xba\xbe', b'\xbe\xba\xfe\xca', b'\x7fELF',
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _status_path() -> Path:
    return backend.DATA / 'plugin-update-status.json'


def _lock_path() -> Path:
    return backend.DATA / 'plugin-update.lock'


def _config_path() -> Path:
    return Path(os.getenv('HG_CPA_CONFIG', '/opt/homebrew/etc/cliproxyapi.conf')).expanduser()


def _log_paths() -> tuple[Path, Path]:
    base = Path(os.getenv('HG_CORE_LOG_DIR', '~/cpa-manager-plus/logs')).expanduser()
    return base / 'hg.stderr.log', base / 'hg.stdout.log'


def _parse_semver(ver: str | None) -> tuple[int, int, int] | None:
    if not ver:
        return None
    m = SEMVER_RE.match(str(ver).strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def _norm_ver(ver: str | None) -> str:
    s = str(ver or '').strip()
    return s[1:] if s.startswith('v') and _parse_semver(s) else s


def _platform_tag() -> tuple[str, str, str]:
    sys_name = platform.system().lower()
    mach = platform.machine().lower()
    arch = 'arm64' if mach in ('arm64', 'aarch64') else 'amd64'
    ext = 'dylib' if sys_name == 'darwin' else ('dll' if sys_name == 'windows' else 'so')
    return sys_name, arch, ext


def _read_status_raw() -> dict:
    try:
        return json.loads(_status_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def _write_status(payload: dict) -> None:
    p = _status_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix('.tmp')
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    tmp.replace(p)


def _notify_demoapp(kind: str, title: str, payload: dict, external_id: str, urgency: str = 'quiet') -> bool:
    if os.getenv('HG_DISABLE_NOTIFY') == '1':
        return False
    key = None
    for raw in DEMOAPP_KEY_FILES:
        kp = Path(raw).expanduser()
        if kp.is_file():
            val = kp.read_text(encoding='utf-8', errors='ignore').strip()
            if val:
                key = val
                break
    if not key:
        return False
    server = os.getenv('DEMOAPP_SERVER', DEMOAPP_DEFAULT_SERVER).rstrip('/')
    body = json.dumps(
        {
            'source': 'hg',
            'kind': kind,
            'external_id': external_id,
            'title': title,
            'urgency': urgency,
            'payload': payload,
        },
        ensure_ascii=False,
    ).encode('utf-8')
    req = urllib.request.Request(
        f'{server}/api/ingest',
        data=body,
        headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json', 'User-Agent': 'hachimi-gateway-plugins'},
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def parse_plugins_config(config_path: Path | None = None) -> tuple[Path, dict[str, dict]]:
    """Lightweight parser for plugins.dir and plugins.configs.<id> without third-party YAML deps."""
    cfg_path = config_path or _config_path()
    plugins_dir = Path.home() / '.cli-proxy-api' / 'plugins'
    configs: dict[str, dict] = {}
    if not cfg_path.is_file():
        return plugins_dir, configs
    lines = cfg_path.read_text(encoding='utf-8', errors='ignore').splitlines()
    in_plugins = False
    in_configs = False
    cur_plugin: str | None = None
    in_store = False
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith('#'):
            continue
        indent = len(raw) - len(raw.lstrip(' '))
        if indent == 0:
            in_plugins = stripped == 'plugins:'
            in_configs = False
            cur_plugin = None
            in_store = False
            continue
        if not in_plugins:
            continue
        if indent == 2:
            in_configs = stripped == 'configs:'
            cur_plugin = None
            in_store = False
            if stripped.startswith('dir:'):
                val = stripped.split(':', 1)[1].strip().strip('"\'')
                if val:
                    plugins_dir = Path(val).expanduser()
            continue
        if not in_configs:
            continue
        if indent == 4 and stripped.endswith(':'):
            cur_plugin = stripped[:-1].strip().strip('"\'')
            in_store = False
            configs.setdefault(cur_plugin, {'id': cur_plugin, 'enabled': True})
            continue
        if cur_plugin is None:
            continue
        if indent == 6:
            in_store = stripped == 'store:'
            if stripped.startswith('enabled:'):
                configs[cur_plugin]['enabled'] = stripped.split(':', 1)[1].strip().lower() != 'false'
            continue
        if indent == 8 and in_store and ':' in stripped:
            k, v = stripped.split(':', 1)
            k = k.strip()
            v = v.strip().strip('"\'')
            if k in ('name', 'version', 'release-tag', 'repository', 'homepage'):
                configs[cur_plugin][k] = v
    return plugins_dir, configs


def _detect_log_versions() -> dict[str, str]:
    best: dict[str, tuple[str, str]] = {}
    for lp in _log_paths():
        if not lp.is_file():
            continue
        try:
            with lp.open('rb') as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - 512 * 1024))
                text = f.read().decode('utf-8', errors='ignore')
        except OSError:
            continue
        for line in text.splitlines():
            m = LOG_REG_RE.search(line)
            if not m:
                continue
            tm = LOG_TS_RE.match(line)
            ts = tm.group(1) if tm else ''
            pid = m.group(1)
            ver = _norm_ver(m.group(2))
            prev = best.get(pid)
            if prev is None or ts >= prev[0]:
                best[pid] = (ts, ver)
    return {pid: ver for pid, (_, ver) in best.items()}


def _repo_slug(url_or_slug: str | None) -> str | None:
    if not url_or_slug:
        return None
    s = str(url_or_slug).strip().rstrip('/')
    m = re.search(r'github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?$', s)
    if m:
        return m.group(1)
    return s if '/' in s and ' ' not in s else None


def discover_installed_plugins(config_path: Path | None = None) -> list[dict]:
    plugins_dir, cfg_map = parse_plugins_config(config_path)
    sys_name, arch, ext = _platform_tag()
    plat_dir = plugins_dir / sys_name / arch
    log_vers = _detect_log_versions()

    ids = list(cfg_map.keys())
    if plat_dir.is_dir():
        for p in sorted(plat_dir.iterdir()):
            if p.name.startswith('.') or '.bak' in p.name or not p.name.endswith(f'.{ext}'):
                continue
            stem = p.name[: -(len(ext) + 1)]
            base_id = re.sub(r'-v?\d+\.\d+\.\d+$', '', stem)
            if base_id and base_id not in ids:
                ids.append(base_id)

    results: list[dict] = []
    for pid in ids:
        meta = cfg_map.get(pid, {})
        primary = plat_dir / f'{pid}.{ext}'
        resolved = primary.resolve() if primary.exists() else None
        ver = log_vers.get(pid) or _norm_ver(meta.get('version')) or _norm_ver(meta.get('release-tag'))
        if not ver and resolved:
            fm = FILE_VER_RE.search(resolved.name)
            if fm:
                ver = fm.group(1)
        repo = _repo_slug(meta.get('repository')) or KNOWN_PLUGIN_REPOS.get(pid)
        results.append({
            'id': pid,
            'name': meta.get('name') or KNOWN_PLUGIN_NAMES.get(pid) or pid,
            'enabled': bool(meta.get('enabled', True)),
            'current_version': ver or '',
            'repo': repo or '',
            'plugins_dir': str(plugins_dir),
            'binary_path': str(primary),
            'resolved_path': str(resolved) if resolved else '',
            'is_symlink': primary.is_symlink(),
        })
    return results


def _http_get_bytes(url: str, timeout: int = 20, headers: dict | None = None) -> bytes:
    hdrs = {'User-Agent': 'hachimi-gateway-plugins'}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _parse_checksums(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and re.fullmatch(r'[0-9a-fA-F]{64}', parts[0]):
            out[parts[-1].lstrip('*')] = parts[0].lower()
    return out


def fetch_latest_release(repo: str) -> dict:
    sys_name, arch, _ = _platform_tag()
    url = f'https://api.github.com/repos/{repo}/releases/latest'
    raw = _http_get_bytes(url, timeout=15, headers={'Accept': 'application/vnd.github+json'})
    data = json.loads(raw.decode('utf-8', errors='replace'))
    tag = str(data.get('tag_name') or '').strip()
    latest_ver = _norm_ver(tag)
    assets = data.get('assets') or []
    needle = f'_{sys_name}_{arch}.zip'
    alt_needle = f'-{sys_name}-{arch}.zip'
    chosen = None
    checksums_asset = None
    for a in assets:
        name = str(a.get('name') or '')
        if name.endswith(needle) or name.endswith(alt_needle):
            chosen = a
        elif 'checksum' in name.lower() and name.endswith('.txt'):
            checksums_asset = a

    sha256 = ''
    asset_name = ''
    download_url = ''
    if chosen:
        asset_name = str(chosen.get('name') or '')
        download_url = str(chosen.get('browser_download_url') or '')
        digest = str(chosen.get('digest') or '').strip()
        if digest.lower().startswith('sha256:'):
            sha256 = digest.split(':', 1)[1].strip().lower()
        elif checksums_asset and checksums_asset.get('browser_download_url'):
            try:
                cs_text = _http_get_bytes(str(checksums_asset['browser_download_url']), timeout=15).decode('utf-8', errors='ignore')
                sha256 = _parse_checksums(cs_text).get(asset_name, '')
            except Exception:
                sha256 = ''

    return {
        'latest_tag': tag,
        'latest_version': latest_ver,
        'published_at': str(data.get('published_at') or ''),
        'release_url': str(data.get('html_url') or f'https://github.com/{repo}/releases'),
        'asset_name': asset_name,
        'download_url': download_url,
        'sha256': sha256,
    }


def _has_update(current_ver: str, latest_ver: str) -> bool:
    cur = _parse_semver(current_ver)
    lat = _parse_semver(latest_ver)
    if cur and lat:
        return lat > cur
    return bool(latest_ver and current_ver and latest_ver != current_ver)


def status() -> dict:
    saved = _read_status_raw()
    installed = discover_installed_plugins()
    by_id = {p['id']: p for p in (saved.get('plugins') or []) if isinstance(p, dict) and p.get('id')}
    merged = []
    updates_count = 0
    for item in installed:
        prev = by_id.get(item['id'], {})
        cur = item['current_version'] or prev.get('current_version') or ''
        lat = prev.get('latest_version') or ''
        has_upd = _has_update(cur, lat)
        if has_upd:
            updates_count += 1
        merged.append({
            **item,
            'current_version': cur,
            'latest_tag': prev.get('latest_tag') or '',
            'latest_version': lat,
            'published_at': prev.get('published_at') or '',
            'release_url': prev.get('release_url') or '',
            'asset_name': prev.get('asset_name') or '',
            'download_url': prev.get('download_url') or '',
            'sha256': prev.get('sha256') or '',
            'has_update': has_upd,
            'state': prev.get('state') if prev.get('state') in ('upgrading', 'rolled_back', 'error') else ('update_available' if has_upd else ('up_to_date' if lat else 'unknown')),
            'message': prev.get('message') or '',
            'last_upgraded_at': prev.get('last_upgraded_at'),
        })
    return {
        'checked_at': saved.get('checked_at'),
        'updates_count': updates_count,
        'plugins': merged,
        'message': saved.get('message') or (f'{updates_count} 个插件可升级' if updates_count else '插件均为最新'),
    }


def check_plugins(force: bool = False) -> dict:
    installed = discover_installed_plugins()
    prev_raw = _read_status_raw()
    prev_by_id = {p['id']: p for p in (prev_raw.get('plugins') or []) if isinstance(p, dict) and p.get('id')}
    out_plugins = []
    updates_count = 0
    errors = 0
    for item in installed:
        pid = item['id']
        prev = prev_by_id.get(pid, {})
        cur = item['current_version'] or prev.get('current_version') or ''
        entry = {
            **item,
            'current_version': cur,
            'last_upgraded_at': prev.get('last_upgraded_at'),
        }
        if not item['repo']:
            entry.update({'state': 'unknown', 'has_update': False, 'message': '未配置上游仓库'})
            out_plugins.append(entry)
            continue
        try:
            rel = fetch_latest_release(item['repo'])
            has_upd = _has_update(cur, rel['latest_version'])
            if has_upd:
                updates_count += 1
            entry.update(rel)
            entry['has_update'] = has_upd
            entry['state'] = 'update_available' if has_upd else 'up_to_date'
            entry['message'] = (
                f"发现新版本 {rel['latest_tag']}（当前 v{cur}）" if has_upd and cur
                else (f"发现新版本 {rel['latest_tag']}" if has_upd else f"已是最新 {rel['latest_tag']}")
            )
            if has_upd and rel['latest_tag']:
                _notify_demoapp(
                    kind='plugin-update',
                    title=f"HG 插件 {item['name']} 有新版本 {rel['latest_tag']}",
                    payload={
                        'plugin_id': pid,
                        'current_version': cur,
                        'latest_tag': rel['latest_tag'],
                        'release_url': rel['release_url'],
                        'url': 'https://gateway.example.org/#system',
                    },
                    external_id=f"hg-plugin-{pid}-{rel['latest_tag']}",
                    urgency='quiet',
                )
        except Exception as exc:
            errors += 1
            entry.update({
                'latest_tag': prev.get('latest_tag') or '',
                'latest_version': prev.get('latest_version') or '',
                'has_update': _has_update(cur, prev.get('latest_version') or ''),
                'state': 'error',
                'message': f'检查失败：{str(exc)[:180]}',
            })
        out_plugins.append(entry)

    payload = {
        'checked_at': _now_ms(),
        'updates_count': updates_count,
        'plugins': out_plugins,
        'message': (
            f'发现 {updates_count} 个插件可升级' if updates_count
            else (f'{errors} 个插件检查失败' if errors else f'已检查 {len(out_plugins)} 个插件，均为最新')
        ),
    }
    _write_status(payload)
    return payload


def auto_check_if_due(interval_seconds: int = 43200) -> dict | None:
    saved = _read_status_raw()
    last_ms = saved.get('checked_at') or 0
    if last_ms and (_now_ms() - int(last_ms)) < interval_seconds * 1000:
        return None
    return check_plugins(force=False)


def _extract_first_api_key(config_path: Path) -> str | None:
    try:
        text = config_path.read_text(encoding='utf-8', errors='ignore')
    except OSError:
        return None
    in_keys = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith('api-keys:'):
            in_keys = True
            inline = s.split(':', 1)[1].strip()
            m = re.search(r'["\']([^"\']+)["\']', inline)
            if m:
                return m.group(1)
            continue
        if in_keys:
            if s.startswith('- '):
                val = s[2:].strip().strip('\'"')
                if val:
                    return val
            elif s and not s.startswith('#'):
                in_keys = False
    return None


def _update_store_version_in_config(config_path: Path, plugin_id: str, new_ver: str, new_tag: str) -> bytes | None:
    if not config_path.is_file():
        return None
    old_bytes = config_path.read_bytes()
    lines = old_bytes.decode('utf-8', errors='replace').splitlines(keepends=True)
    in_plugins = in_configs = in_target = in_store = False
    changed = False
    out = []
    for raw in lines:
        stripped = raw.strip()
        indent = len(raw) - len(raw.lstrip(' ')) if stripped and not stripped.startswith('#') else -1
        if indent == 0:
            in_plugins = stripped == 'plugins:'
            in_configs = in_target = in_store = False
        elif in_plugins and indent == 2:
            in_configs = stripped == 'configs:'
            in_target = in_store = False
        elif in_configs and indent == 4 and stripped.endswith(':'):
            in_target = stripped[:-1].strip().strip('"\'') == plugin_id
            in_store = False
        elif in_target and indent == 6:
            in_store = stripped == 'store:'
        elif in_store and indent == 8:
            nl = '\r\n' if raw.endswith('\r\n') else ('\n' if raw.endswith('\n') else '')
            if stripped.startswith('version:'):
                raw = f'        version: {new_ver}{nl}'
                changed = True
            elif stripped.startswith('release-tag:'):
                raw = f'        release-tag: {new_tag}{nl}'
                changed = True
        out.append(raw)
    if not changed:
        return None
    tmp = config_path.with_suffix('.conf.tmp')
    tmp.write_bytes(''.join(out).encode('utf-8'))
    try:
        os.chmod(tmp, config_path.stat().st_mode & 0o777)
    except OSError:
        pass
    tmp.replace(config_path)
    return old_bytes


def _restart_core_service(label: str = 'com.hachimi.hg') -> None:
    uid = os.getuid()
    proc = subprocess.run(
        ['launchctl', 'kickstart', '-k', f'gui/{uid}/{label}'],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode != 0:
        raise RuntimeError(f'重启网关失败：{proc.stderr.strip() or proc.stdout.strip()}')


def _verify_plugin_after_restart(plugin_id: str, expected_ver: str, config_path: Path, since_epoch: float, deadline_sec: int = 20) -> tuple[bool, str]:
    port = int(os.getenv('HG_CORE_PORT', '8317'))
    key = _extract_first_api_key(config_path)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + deadline_sec
    last_err = '网关尚未就绪'
    api_ok = False
    model_count = 0
    while time.monotonic() < deadline:
        try:
            with opener.open(urllib.request.Request(f'http://127.0.0.1:{port}/'), timeout=2) as r:
                if r.status != 200:
                    last_err = f'root HTTP {r.status}'
                    time.sleep(0.5)
                    continue
            if key:
                mreq = urllib.request.Request(
                    f'http://127.0.0.1:{port}/v1/models',
                    headers={'Authorization': f'Bearer {key}'},
                )
                with opener.open(mreq, timeout=4) as mr:
                    body = json.loads(mr.read().decode('utf-8', errors='replace'))
                    models = body.get('data')
                    if mr.status == 200 and isinstance(models, list) and len(models) > 0:
                        api_ok = True
                        model_count = len(models)
                    else:
                        last_err = '/v1/models 返回异常'
            else:
                api_ok = True
        except Exception as exc:
            last_err = str(exc)
        if api_ok:
            reg_ver = _check_recent_plugin_log(plugin_id, since_epoch)
            if reg_ver:
                if expected_ver and reg_ver != expected_ver:
                    return False, f'日志注册版本不符（期望 {expected_ver}，实际 {reg_ver}）'
                return True, f'HTTP 200（{model_count} 模型），插件 v{reg_ver} 已注册'
            last_err = f'网关已启动但尚未观察到插件 {plugin_id} 注册日志'
        time.sleep(0.6)
    return False, last_err


def _check_recent_plugin_log(plugin_id: str, since_epoch: float) -> str | None:
    cutoff = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(max(0.0, since_epoch - 2.0)))
    for lp in _log_paths():
        if not lp.is_file():
            continue
        try:
            with lp.open('rb') as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - 131072))
                text = f.read().decode('utf-8', errors='ignore')
        except OSError:
            continue
        for line in reversed(text.splitlines()):
            tm = LOG_TS_RE.match(line)
            if tm and tm.group(1) < cutoff:
                break
            m = LOG_REG_RE.search(line)
            if m and m.group(1) == plugin_id:
                return _norm_ver(m.group(2))
    return None


def _extract_plugin_binary(zip_bytes: bytes, plugin_id: str, ext: str) -> bytes:
    target_name = f'{plugin_id}.{ext}'
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        candidates = [info for info in zf.infolist() if not info.is_dir() and Path(info.filename).name == target_name]
        if not candidates:
            candidates = [info for info in zf.infolist() if not info.is_dir() and info.filename.endswith(f'.{ext}')]
        if len(candidates) != 1:
            raise ValueError(f'压缩包内未找到唯一插件文件 {target_name}')
        data = zf.read(candidates[0])
    if len(data) < 4096 or not data.startswith(MACHO_MAGICS):
        raise ValueError('插件二进制格式校验失败')
    return data


def _prune_backups(directory: Path, pattern_prefix: str, keep: int = 3, keep_paths: set[Path] | None = None) -> None:
    keep_resolved = {p.resolve() for p in (keep_paths or set()) if p.exists()}
    files = sorted(
        [p for p in directory.iterdir() if p.is_file() and not p.is_symlink() and p.name.startswith(pattern_prefix)],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in files[keep:]:
        if old.resolve() in keep_resolved:
            continue
        try:
            old.unlink()
        except OSError:
            pass


def _swap_symlink(link_path: Path, target_str: str) -> None:
    tmp = link_path.parent / f'.{link_path.name}.tmp-{os.getpid()}'
    try:
        if tmp.is_symlink() or tmp.exists():
            tmp.unlink()
        os.symlink(target_str, tmp)
        os.replace(tmp, link_path)
    finally:
        if tmp.is_symlink() or tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def upgrade_plugin(plugin_id: str) -> dict:
    if not isinstance(plugin_id, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', plugin_id):
        raise backend.Rejected('插件 ID 无效', 400)

    lp = _lock_path()
    lp.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = open(lp, 'w')
    try:
        try:
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise backend.Rejected('另一个插件升级任务正在执行，请稍后再试', 409)

        installed = {p['id']: p for p in discover_installed_plugins()}
        item = installed.get(plugin_id)
        if not item:
            raise backend.Rejected(f'未找到已安装的插件：{plugin_id}', 404)
        if not item['repo']:
            raise backend.Rejected(f'插件 {plugin_id} 未关联 GitHub 仓库，无法自动升级', 400)

        rel = fetch_latest_release(item['repo'])
        if not rel['download_url'] or not rel['sha256']:
            raise backend.Rejected(f"未找到 {plugin_id} 适配当前平台的发布包或 sha256 校验值", 502)

        zip_bytes = _http_get_bytes(rel['download_url'], timeout=90)
        actual_sha = hashlib.sha256(zip_bytes).hexdigest().lower()
        if actual_sha != rel['sha256'].lower():
            raise backend.Rejected(f'插件压缩包 sha256 校验失败，已中止安装', 502)

        sys_name, arch, ext = _platform_tag()
        dylib_bytes = _extract_plugin_binary(zip_bytes, plugin_id, ext)
        plugins_dir = Path(item['plugins_dir'])
        plat_dir = plugins_dir / sys_name / arch
        plat_dir.mkdir(parents=True, exist_ok=True)
        primary = plat_dir / f'{plugin_id}.{ext}'
        top_link = plugins_dir / f'{plugin_id}.{ext}'
        cfg_path = _config_path()

        was_symlink = primary.is_symlink()
        old_primary_target = os.readlink(primary) if was_symlink else None
        old_top_target = os.readlink(top_link) if top_link.is_symlink() else None
        backup_file: Path | None = None
        new_versioned_file: Path | None = None
        old_cfg_bytes: bytes | None = None
        ts = time.strftime('%Y%m%d-%H%M%S', time.localtime())

        try:
            if was_symlink:
                ver_filename = f'{plugin_id}-v{rel["latest_version"]}.{ext}'
                new_versioned_file = plat_dir / ver_filename
                tmp_bin = plat_dir / f'.{ver_filename}.tmp-{os.getpid()}'
                tmp_bin.write_bytes(dylib_bytes)
                os.chmod(tmp_bin, 0o755)
                os.replace(tmp_bin, new_versioned_file)
                _swap_symlink(primary, ver_filename)
                if old_top_target is not None:
                    _swap_symlink(top_link, f'{sys_name}/{arch}/{ver_filename}')
            else:
                if primary.exists():
                    backup_file = plat_dir / f'{plugin_id}.{ext}.bak-{ts}'
                    shutil.copy2(primary, backup_file)
                tmp_bin = plat_dir / f'.{plugin_id}.{ext}.tmp-{os.getpid()}'
                tmp_bin.write_bytes(dylib_bytes)
                os.chmod(tmp_bin, 0o755)
                os.replace(tmp_bin, primary)

            old_cfg_bytes = _update_store_version_in_config(cfg_path, plugin_id, rel['latest_version'], rel['latest_tag'])

            restart_ts = time.time()
            _restart_core_service(os.getenv('HG_CORE_SERVICE_LABEL', 'com.hachimi.hg'))
            ok, detail = _verify_plugin_after_restart(plugin_id, rel['latest_version'], cfg_path, restart_ts, deadline_sec=20)
            if not ok:
                # Roll back binary / symlinks + config and restart
                if was_symlink and old_primary_target:
                    _swap_symlink(primary, old_primary_target)
                    if old_top_target is not None:
                        _swap_symlink(top_link, old_top_target)
                elif backup_file and backup_file.is_file():
                    shutil.copy2(backup_file, primary)
                if old_cfg_bytes is not None:
                    cfg_path.write_bytes(old_cfg_bytes)
                try:
                    _restart_core_service(os.getenv('HG_CORE_SERVICE_LABEL', 'com.hachimi.hg'))
                except Exception:
                    pass
                _notify_demoapp(
                    kind='plugin-update',
                    title=f'HG 插件 {item["name"]} 升级验活失败已回滚（{rel["latest_tag"]}）',
                    payload={'plugin_id': plugin_id, 'target_tag': rel['latest_tag'], 'detail': detail, 'url': 'https://gateway.example.org/#system'},
                    external_id=f'hg-plugin-rollback-{plugin_id}-{rel["latest_tag"]}',
                    urgency='normal',
                )
                raise backend.Rejected(f'插件 {plugin_id} 升级验活失败（{detail}），已自动回滚旧版', 502)

            if was_symlink and new_versioned_file:
                _prune_backups(plat_dir, f'{plugin_id}-v', keep=3, keep_paths={new_versioned_file})
            elif backup_file:
                _prune_backups(plat_dir, f'{plugin_id}.{ext}.bak-', keep=3)
        except backend.Rejected:
            raise
        except Exception as exc:
            raise backend.Rejected(f'插件升级失败：{str(exc)[:220]}', 502)

        # Refresh saved status after successful upgrade
        fresh = check_plugins(force=True)
        for p in fresh.get('plugins') or []:
            if p.get('id') == plugin_id:
                p['last_upgraded_at'] = _now_ms()
                p['message'] = f"已升级至 {rel['latest_tag']}（{detail}）"
        _write_status(fresh)
        return {'status': 'ok', 'plugin_id': plugin_id, 'version': rel['latest_version'], 'tag': rel['latest_tag'], 'detail': detail, 'plugins': fresh}
    finally:
        try:
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lock_fd.close()
