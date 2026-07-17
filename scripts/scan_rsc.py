"""Scan homepage RSC for pagination and data patterns."""
import re, json
from urllib.request import urlopen, Request

try:
    req = Request("https://www.skills.sh", headers={"User-Agent": "Mozilla/5.0"})
    resp = urlopen(req, timeout=15)
    html = resp.read().decode("utf-8")
except Exception as e:
    print(f"Fetch error: {e}")
    exit()

# Extract all RSC payload blocks
push_marker = 'self.__next_f.push([1,'
search_start = 0
blocks = []

while True:
    start = html.find(push_marker, search_start)
    if start == -1:
        break
    content_start = start + len(push_marker) + 1
    i = content_start
    while i < len(html):
        if html[i] == "\\":
            i += 2
            continue
        if html[i] == '"' and i + 1 < len(html) and html[i + 1] == "]":
            raw_payload = html[content_start:i]
            break
        i += 1
    else:
        break
    search_start = i + 2
    try:
        decoded = raw_payload.encode().decode("unicode_escape")
        blocks.append(decoded)
    except Exception:
        continue

print(f"Total RSC blocks: {len(blocks)}")
print(f"Total HTML size: {len(html):,} bytes")

# Search for pagination key terms
terms = ["cursor", "page", "offset", "limit", "take", "skip",
         "total", "hasMore", "nextCursor", "endCursor", "first",
         "rows", "infiniteScroll", "loadMore", "onScroll"]

for term in terms:
    for idx, d in enumerate(blocks):
        pos = d.find(term)
        if pos >= 0:
            snippet = d[max(0, pos-40):pos+100]
            print(f"\n['{term}' in block {idx}]: {snippet[:200]}")
            break

# Count unique skills across all blocks
all_skill_ids = set()
for idx, d in enumerate(blocks):
    for m in re.finditer(r'"skillId":"([^"]+)"', d):
        all_skill_ids.add(m.group(1))

print(f"\nTotal unique skillIds across all blocks: {len(all_skill_ids)}")

# Look for any JSON array or object patterns with size info
for term in ["initialSkills", "trendingSkills", "hotSkills", "allSkills"]:
    for idx, d in enumerate(blocks):
        if term in d:
            count = d.count('"skillId"')
            print(f"\nBlock {idx} has '{term}', contains {count} skill references")
