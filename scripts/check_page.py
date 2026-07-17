"""Check if a skills.sh detail page contains install metrics in its RSC payload."""
import re, json, sys

with open(sys.argv[1], 'r', encoding='utf-8') as f:
    html = f.read()

# Find RSC payload
push_marker = 'self.__next_f.push([1,'
search_start = 0
found_metrics = []

while True:
    pos = html.find(push_marker, search_start)
    if pos == -1:
        break

    content_start = pos + len(push_marker) + 1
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
        decoded = raw_payload.encode().decode('unicode_escape')
    except:
        continue

    # Search for metric-related keys
    for key in ['installs', 'weeklyInstalls', 'trending', 'downloads', 'initialSkills', 'skillId', 'all_time']:
        if key in decoded:
            idx = decoded.find(key)
            snippet = decoded[max(0, idx-40):idx+120]
            found_metrics.append(f"  [{key}] {snippet}")

if found_metrics:
    print("=== Found metrics in RSC payload ===")
    for m in found_metrics:
        print(m[:200])
else:
    print("No install metrics found in any RSC payload block")

# Also check page metadata
title = re.search(r'<title>(.*?)</title>', html)
if title:
    print(f"\nPage title: {title.group(1)[:100]}")
