"""Sanitization and structured error-log parsing helpers for HGE admin."""
import json
import re

SECRET_HEADERS = {
    'authorization', 'proxy-authorization', 'cookie', 'set-cookie',
    'x-api-key', 'api-key', 'anthropic-api-key', 'x-goog-api-key',
    'openai-api-key', 'x-auth-token',
}

_RE_BEARER = re.compile(r'(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{6,}')
_RE_URL_USERINFO = re.compile(r'(?i)(https?://)([^/\s:@]+):([^/\s@]+)@')
_RE_EMAIL = re.compile(r'(?i)\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b')
_RE_QUERY_SECRET = re.compile(r'(?i)([?&](?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|secret|token|key)=)([^&#\s"\']+)')
_RE_HEADER_LINE = re.compile(
    r'(?im)\b(authorization|proxy-authorization|cookie|set-cookie|x-api-key|api-key|anthropic-api-key|x-goog-api-key|openai-api-key)\s*([:=])\s*([^\r\n",}]+)'
)
_RE_JSON_SECRET = re.compile(
    r'(?i)"(access_token|refresh_token|id_token|api_key|api-key|secret|secret_key|secret-key|authorization|cookie|client_secret)"\s*:\s*"[^"]*"'
)
_RE_TOKEN = re.compile(
    r'\b(?:'
    r'sk-[A-Za-z0-9_*-]{8,}|'
    r'AIza[A-Za-z0-9_-]{10,}|'
    r'xai-[A-Za-z0-9_-]{8,}|'
    r'hg-[A-Za-z0-9_-]{12,}|'
    r'eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]*'
    r')'
)


def mask_secret(value):
    s = str(value or '').strip()
    if not s:
        return ''
    if len(s) <= 8:
        return '••••••••'
    if len(s) <= 14:
        return s[:2] + '••••' + s[-2:]
    prefix_len = 5 if s.startswith(('hg-', 'sk-')) else 4
    return s[:prefix_len] + '••••' + s[-4:]


def sanitize_text(text, max_len=None, single_line=False):
    if text is None:
        return ''
    s = str(text)
    if not s:
        return ''
    s = _RE_URL_USERINFO.sub(r'\1[REDACTED]@', s)
    s = _RE_EMAIL.sub('[redacted-email]', s)
    s = _RE_QUERY_SECRET.sub(r'\1[REDACTED]', s)
    s = _RE_JSON_SECRET.sub(r'"\1": "[REDACTED]"', s)
    s = _RE_BEARER.sub(r'\1 [REDACTED]', s)
    s = _RE_HEADER_LINE.sub(r'\1\2 [REDACTED]', s)
    s = _RE_TOKEN.sub('[REDACTED]', s)
    if single_line:
        s = re.sub(r'\s+', ' ', s).strip()
    if max_len is not None and max_len > 0:
        if len(s) > max_len:
            s = s[:max_len - 1].rstrip() + '…'
        while len(s.encode('utf-8')) > max_len and len(s) > 1:
            s = s[:-2].rstrip() + '…'
    return s


def _extract_error_obj(obj):
    if isinstance(obj, str):
        stripped = obj.strip()
        if stripped.startswith('{'):
            try:
                return _extract_error_obj(json.loads(stripped))
            except ValueError:
                pass
        return '', stripped
    if isinstance(obj, list):
        for item in obj:
            code, msg = _extract_error_obj(item)
            if msg or code:
                return code, msg
        return '', ''
    if not isinstance(obj, dict):
        return '', ''
    for nested_key in ('last_upstream_error', 'upstream_error', 'error'):
        nested = obj.get(nested_key)
        if isinstance(nested, (dict, list)):
            code, msg = _extract_error_obj(nested)
            if msg or code:
                return code, msg
        elif isinstance(nested, str) and nested.strip():
            if nested.strip().startswith('{'):
                code, msg = _extract_error_obj(nested)
                if msg or code:
                    return code, msg
            code = str(obj.get('code') or obj.get('type') or obj.get('error_code') or '').strip()
            return code, nested.strip()
    code = str(obj.get('code') or obj.get('type') or obj.get('status') or obj.get('error_code') or '').strip()
    msg = str(obj.get('message') or obj.get('detail') or obj.get('error_description') or '').strip()
    return code, msg


def extract_fail_summary(fail_summary=None, fail_body=None, fail_status_code=None):
    if isinstance(fail_summary, str) and fail_summary.strip():
        return sanitize_text(fail_summary.strip(), max_len=500, single_line=True)
    if not isinstance(fail_body, str) or not fail_body.strip():
        return ''
    raw = fail_body.strip()
    parsed = None
    try:
        parsed = json.loads(raw)
    except ValueError:
        idx = raw.find('{')
        if idx >= 0:
            try:
                parsed = json.loads(raw[idx:])
            except ValueError:
                parsed = None
    if parsed is not None:
        code, msg = _extract_error_obj(parsed)
        if code and msg:
            summary = f'[{code}] {msg}'
        elif msg:
            summary = msg
        elif code:
            summary = f'[{code}]'
        else:
            summary = raw
    else:
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        summary = lines[0] if lines else raw
    if fail_status_code and summary and not summary.startswith('[') and f'{fail_status_code}' not in summary[:12]:
        summary = f'HTTP {fail_status_code}: {summary}'
    return sanitize_text(summary, max_len=500, single_line=True)


def _summarize_structure(value, depth=0):
    if depth > 4:
        return '<nested>'
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        clean = sanitize_text(value, max_len=120, single_line=True)
        return clean if len(value) <= 80 else f'<str:{len(value)}>'
    if isinstance(value, list):
        if not value:
            return []
        sample = [_summarize_structure(v, depth + 1) for v in value[:5]]
        if len(value) > 5:
            sample.append(f'...(+{len(value) - 5} items)')
        return sample
    if isinstance(value, dict):
        out = {}
        content_keys = {'messages', 'input', 'contents', 'prompt', 'system', 'instructions'}
        scalar_keep = {
            'model', 'stream', 'max_tokens', 'max_completion_tokens', 'max_output_tokens',
            'temperature', 'top_p', 'top_k', 'reasoning', 'reasoning_effort', 'thinking',
            'service_tier', 'size', 'quality', 'n', 'response_format', 'tool_choice',
            'parallel_tool_calls', 'modalities', 'role', 'type', 'name',
        }
        for k, v in list(value.items())[:40]:
            kl = str(k).lower()
            if kl in SECRET_HEADERS or 'token' in kl and kl not in ('max_tokens', 'max_completion_tokens', 'max_output_tokens'):
                out[k] = '[REDACTED]'
            elif kl in ('b64_json', 'data', 'image_url') and isinstance(v, str) and len(v) > 64:
                out[k] = f'<blob:{len(v)}>'
            elif kl in content_keys:
                if isinstance(v, list):
                    items = []
                    for msg in v[:8]:
                        if isinstance(msg, dict):
                            role = msg.get('role') or msg.get('type') or 'item'
                            c = msg.get('content')
                            c_desc = f'<list:{len(c)}>' if isinstance(c, list) else f'<str:{len(c)}>' if isinstance(c, str) else type(c).__name__
                            items.append({'role': str(role), 'content': c_desc})
                        else:
                            items.append(f'<{type(msg).__name__}>')
                    if len(v) > 8:
                        items.append(f'...(+{len(v) - 8} messages)')
                    out[k] = items
                elif isinstance(v, str):
                    out[k] = f'<str:{len(v)}>'
                else:
                    out[k] = _summarize_structure(v, depth + 1)
            elif kl == 'tools' and isinstance(v, list):
                names = [t.get('name') or (t.get('function') or {}).get('name') or 'tool' for t in v[:10] if isinstance(t, dict)]
                out[k] = {'count': len(v), 'names': names}
            elif kl in scalar_keep and isinstance(v, str) and len(v) <= 160:
                out[k] = sanitize_text(v, max_len=160, single_line=True)
            else:
                out[k] = _summarize_structure(v, depth + 1)
        return out
    return str(type(value).__name__)


def _sanitize_header_block(lines):
    headers = {}
    out_lines = []
    for line in lines:
        if ':' in line:
            k, v = line.split(':', 1)
            key = k.strip()
            val = v.strip()
            if key.lower() in SECRET_HEADERS or any(s in key.lower() for s in ('secret', 'token', 'apikey', 'api-key', 'cookie', 'auth')):
                masked = '[REDACTED]'
            else:
                masked = sanitize_text(val, max_len=500)
            headers[key] = masked
            out_lines.append(f'{key}: {masked}')
        elif line.strip():
            out_lines.append(sanitize_text(line, max_len=500))
    return headers, out_lines


def _extract_json_or_text(raw_section):
    cleaned = sanitize_text(raw_section.strip())
    if not cleaned:
        return None
    try:
        return json.loads(cleaned)
    except ValueError:
        pass
    # Try finding a JSON object/array after HTTP status/header lines.
    lines = cleaned.splitlines()
    for i, ln in enumerate(lines):
        s = ln.lstrip()
        if s.startswith(('{', '[')):
            candidate = '\n'.join(lines[i:]).strip()
            try:
                return json.loads(candidate)
            except ValueError:
                pass
    return cleaned


def parse_error_log(name, raw_text):
    text = raw_text.decode('utf-8', errors='replace') if isinstance(raw_text, (bytes, bytearray)) else str(raw_text or '')
    section_re = re.compile(r'^===\s+([A-Z0-9 _-]+?)\s+===\s*$', re.MULTILINE)
    matches = list(section_re.finditer(text))
    sections = []
    if not matches:
        safe = sanitize_text(text, max_len=64000)
        return {
            'name': name, 'url': '', 'method': '', 'timestamp': '', 'status_code': None,
            'request_headers': {}, 'request_params': None, 'upstream_response': safe, 'content': safe,
        }
    for idx, m in enumerate(matches):
        sec_name = m.group(1).strip()
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        sections.append((sec_name, text[start:end].strip()))

    url = ''
    method = ''
    ts = ''
    status_code = None
    req_headers = {}
    req_params = None
    upstream_errors = []
    upstream_resp = None
    downstream_resp = None
    rendered = []

    for sec_name, body in sections:
        if sec_name == 'REQUEST INFO':
            info_lines = []
            for ln in body.splitlines():
                if ln.startswith('URL:'):
                    url = sanitize_text(ln.split(':', 1)[1].strip(), max_len=1000)
                elif ln.startswith('Method:'):
                    method = ln.split(':', 1)[1].strip()[:16]
                elif ln.startswith('Timestamp:'):
                    ts = ln.split(':', 1)[1].strip()[:64]
                info_lines.append(sanitize_text(ln, max_len=1000))
            rendered.append('=== REQUEST INFO ===\n' + '\n'.join(info_lines))
        elif sec_name == 'HEADERS':
            h_map, h_lines = _sanitize_header_block(body.splitlines())
            req_headers.update(h_map)
            rendered.append('=== HEADERS ===\n' + '\n'.join(h_lines))
        elif sec_name in ('REQUEST BODY', 'API REQUEST'):
            # API REQUEST may contain URL/Method/Headers before JSON body.
            lines = body.splitlines()
            json_idx = next((i for i, ln in enumerate(lines) if ln.lstrip().startswith(('{', '['))), None)
            prefix_lines = []
            if json_idx is not None and json_idx > 0:
                _, prefix_lines = _sanitize_header_block(lines[:json_idx])
                json_part = '\n'.join(lines[json_idx:])
            else:
                json_part = body
            try:
                parsed_req = json.loads(json_part)
                summarized = _summarize_structure(parsed_req)
                if req_params is None or sec_name == 'REQUEST BODY':
                    req_params = summarized
                pretty = json.dumps(summarized, ensure_ascii=False, indent=2)
                block = ('\n'.join(prefix_lines) + '\n' if prefix_lines else '') + pretty
            except ValueError:
                block = '\n'.join(prefix_lines) if prefix_lines else f'<non-json payload: {len(json_part)} chars>'
            rendered.append(f'=== {sec_name} (STRUCTURE) ===\n{block}')
        elif sec_name in ('API ERROR RESPONSE', 'API RESPONSE', 'RESPONSE'):
            lines = body.splitlines()
            clean_lines = []
            json_idx = None
            for i, ln in enumerate(lines):
                s = ln.strip()
                if s.startswith(('HTTP Status:', 'Status:')):
                    try:
                        code = int(s.split(':', 1)[1].strip().split()[0])
                        if status_code is None or sec_name != 'RESPONSE':
                            status_code = code
                    except ValueError:
                        pass
                    clean_lines.append(s)
                elif s.lstrip().startswith(('{', '[')):
                    json_idx = i
                    break
                elif ':' in ln:
                    _, masked_ln = _sanitize_header_block([ln])
                    clean_lines.extend(masked_ln)
                elif s:
                    clean_lines.append(sanitize_text(ln, max_len=2000))
            if json_idx is not None:
                raw_tail = sanitize_text('\n'.join(lines[json_idx:]), max_len=32000)
                try:
                    parsed_err = json.loads(raw_tail)
                    if sec_name == 'RESPONSE':
                        downstream_resp = parsed_err
                    else:
                        upstream_errors.append(parsed_err)
                    clean_lines.append(json.dumps(parsed_err, ensure_ascii=False, indent=2))
                except ValueError:
                    if sec_name == 'RESPONSE':
                        downstream_resp = raw_tail
                    else:
                        upstream_errors.append(raw_tail)
                    clean_lines.append(raw_tail)
            else:
                parsed_any = _extract_json_or_text(body)
                if parsed_any and sec_name != 'RESPONSE':
                    upstream_errors.append(parsed_any)
                elif parsed_any and sec_name == 'RESPONSE':
                    downstream_resp = parsed_any
            rendered.append(f'=== {sec_name} ===\n' + '\n'.join(clean_lines))
        else:
            rendered.append(f'=== {sec_name} ===\n' + sanitize_text(body, max_len=4000))

    if upstream_errors:
        upstream_resp = upstream_errors[-1] if len(upstream_errors) == 1 else upstream_errors
    else:
        upstream_resp = downstream_resp

    return {
        'name': name,
        'url': url,
        'method': method,
        'timestamp': ts,
        'status_code': status_code,
        'request_headers': req_headers,
        'request_params': req_params,
        'upstream_response': upstream_resp,
        'content': '\n\n'.join(rendered),
    }
