"""Explore RSC payload for pagination info and try different query params."""
import json, re, sys, urllib.request

urls = [
    ("首页 (无参数)", "https://www.skills.sh"),
    ("首页 ?limit=5000", "https://www.skills.sh/?limit=5000"),
    ("首页 ?page=2", "https://www.skills.sh/?page=2"),
    ("首页 ?cursor=1", "https://www.skills.sh/?cursor=1"),
    ("首页 ?offset=600", "https://www.skills.sh/?offset=600"),
    ("首页 ?take=2000", "https://www.skills.sh/?take=2000"),
]

for label, url in urls:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        resp = urllib.request.urlopen(req, timeout=20)
        html = resp.read().decode("utf-8")
    except Exception as e:
        print(f"[{label}] Fetch failed: {e}")
        continue

    # Count initialSkills
    count = 0
    push_marker = 'self.__next_f.push([1,'
    search_start = 0
    has_initial = False

    while True:
        start = html.find(push_marker, search_start)
        if start == -1:
            break
        content_start = start + len(push_marker) + 1
        i = content_start
        while i < len(html):
            if html[i] == '\\':
                i += 2
                continue
            if html[i] == '"' and i + 1 < len(html) and html[i + 1] == ']':
                raw_payload = html[content_start:i]
                break
            i += 1
        else:
            break
        search_start = i + 2
        try:
            decoded = raw_payload.encode().decode("unicode_escape")
        except Exception:
            continue
        if "initialSkills" not in decoded:
            continue

        # Count skills in initialSkills
        array_marker = '"initialSkills":['
        arr_start = decoded.find(array_marker)
        if arr_start == -1:
            continue
        arr_start += len(array_marker)
        # Simple count: count objects between [ and ]
        depth = 1
        brace_depth = 0
        in_string = False
        escape = False
        obj_count = 0
        for pos in range(arr_start, len(decoded)):
            ch = decoded[pos]
            if escape:
                escape = False
                continue
            if ch == '\\':
                escape = True
                continue
            if ch == '"':
                in_string = not in_string
                continue
            if in_string:
                continue
            if ch == '{':
                brace_depth += 1
                if brace_depth == 1:
                    obj_count += 1
            elif ch == '}':
                brace_depth -= 1
            elif ch == '[':
                depth += 1
            elif ch == ']':
                depth -= 1
                if depth <= 0:
                    break
        has_initial = True
        count = obj_count
        break

    # Also check for cursor/pagination
    cursor_info = ""
    for pattern in ['cursor', 'page', 'offset', 'next', 'pagination', 'total', 'hasMore']:
        if pattern in html[:50000]:
            pass  # Will check in decoded
    if has_initial:
        for marker in ['cursor', 'hasMore', 'totalCount', 'nextCursor']:
            idx = decoded.find(marker)
            if idx > 0:
                cursor_info += f" ...{decoded[max(0,idx-20):idx+80]}"

    print(f"[{label}] initialSkills count: {count}")
    if cursor_info:
        print(f"         Pagination info:{cursor_info[:200]}")
    print()
